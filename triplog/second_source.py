"""More senders for the same vehicle (Mate on the tablet beside the stick, later others).

The stick sends on tele/<device>/data as ever. Every other sender has an account and a topic of its own,
tele/<account>/data, same telegrams. Table vehicle_senders says which vehicle it belongs to and in which order they count.

One rule: **the stick wins, the others only fill gaps** - each one only what neither the stick nor a sender before it tells. Its rows go into SQLite first (table second_rows) and are
confirmed once they are stored there. A worker looks at them when they are older than SETTLE_S:

  * the stick covers the moment (covered()): the row is dropped;
  * nothing from the stick: the row is written to InfluxDB, half a second beside the full one. Sticks stamp full seconds,
    so the two never share a point and the row can be taken out again alone;
  * the stick sends the stretch later after all (radio gap): the written rows it now covers are taken out of InfluxDB.
    Only then - the stick's own rows are in by that time, so no gap opens.

Nothing before the billing cutoff (charge_guard) is written or taken out. Live on the dashboard is the second source only
while the stick is silent."""
import bisect
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import charge_guard
import config
import stick_cfg
from detector import haversine_m, valid_fix
from input_checks import flux_str

log = logging.getLogger("triplog.second")

SETTLE_S = 150              # the stick's rows are at most a minute apart and need a moment on their way
NEAR_S = 60                 # the stick has a row this close …
SAME_PLACE_M = 300          # … and the car has not moved on since
SAME_ODO_KM = 1.5           # without a position; the odometer counts whole kilometres
BETWEEN_S = 120             # or the moment lies between two rows of the stick no further apart than this
SILENT_S = 90               # live: the stick counts as silent after this
ROUND_S = 60
KEEP_DAYS = 60              # how long a written row can still be taken back
RESCAN_AGE_S = 12 * 3600    # the trip scan looks back a day by itself; older stretches are scanned on purpose
DAY_S = 86400


def senders(db):
    """{account: device} in the order of their rank, from Settings → Interfaces (blueprints/second_admin.py). An account that is
    some vehicle's own device is left out: that is a stick, not a second source."""
    return {r["account"]: r["device"] for r in db.execute(
        "SELECT s.account, v.device FROM vehicle_senders s JOIN vehicles v ON v.id = s.vehicle_id "
        "WHERE v.device IS NOT NULL AND v.device != '' "
        "AND s.account NOT IN (SELECT device FROM vehicles WHERE device IS NOT NULL) ORDER BY s.rank, s.account")}


def _moved(a, b):
    """Has the car moved on between two rows, as far as they tell?"""
    if valid_fix(a.get("la"), a.get("lo")) and valid_fix(b.get("la"), b.get("lo")):
        return haversine_m(a["la"], a["lo"], b["la"], b["lo"]) > SAME_PLACE_M
    if a.get("od") is not None and b.get("od") is not None:
        return abs(a["od"] - b["od"]) > SAME_ODO_KM
    return False


def covered(ts, row, times, rows):
    """Does the stick tell this moment already? *times* ascending, *rows* beside them: the stick's own."""
    i = bisect.bisect_right(times, ts)
    before = i - 1 if i else None
    after = i if i < len(times) else None
    if before is not None and after is not None and times[after] - times[before] <= BETWEEN_S:
        return True
    near = [j for j in (before, after) if j is not None and abs(times[j] - ts) <= NEAR_S]
    return any(abs(times[j] - ts) <= 1 or not _moved(row, rows[j]) for j in near)


class InfluxStore:
    """The measurement "v" as the worker needs it."""

    def __init__(self, client, writer, write_v):
        self._client, self._writer, self._write_v = client, writer, write_v

    def read(self, device, start, stop):
        """{unix seconds (float): {field: value}} of every row in [start, stop)."""
        query = (f'from(bucket: "{config.INFLUX_BUCKET}") |> range(start: {_z(start)}, stop: {_z(stop)})'
                 f' |> filter(fn: (r) => r._measurement == "v" and r.d == {flux_str(device)})')
        out = {}
        for table in self._client.query_api().query(query, org=config.INFLUX_ORG):
            for rec in table.records:
                out.setdefault(round(rec.get_time().timestamp(), 3), {})[rec.get_field()] = rec.get_value()
        return out

    def write(self, device, ts, fields):
        err = self._write_v(self._writer, device, dict(fields), ts)
        if err is not None:
            raise err

    def delete(self, device, ts):
        start = datetime.fromtimestamp(ts, timezone.utc)
        self._client.delete_api().delete(start, start + timedelta(microseconds=1),
                                         predicate=f'_measurement="v" AND d="{device}"',
                                         bucket=config.INFLUX_BUCKET, org=config.INFLUX_ORG)


def _z(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SecondSource:
    def __init__(self, get_db, mapping, store=None, clock=time.time, rescan=None):
        self._get_db, self._map, self._store, self._clock, self._rescan = get_db, dict(mapping), store, clock, rescan
        self._lock = threading.Lock()
        self._dirty = {}                    # device -> (from, to): stick rows that came late
        self._stick_at = {}                 # device -> when the stick last told something current
        self._started = clock()
        self._looked_back = set()           # devices whose written rows were compared once since the start
        self._status = {}
        self.assign(mapping)

    def assign(self, mapping):
        """Other senders from now on (settings page). Rows of one taken away are still compared and stay in place."""
        with self._lock:
            self._map = dict(mapping)
            for a in self._map:
                self._status.setdefault(a, {"received": 0, "last_ts": None, "last_at": None, "info": None, "dropped": 0,
                                            "written": 0, "taken_back": 0, "billed": 0})

    def reload(self):
        """The assignment as it is in the database now (also after a vehicle got another device)."""
        db = self._get_db()
        try:
            self.assign(senders(db))
        finally:
            db.close()

    def device(self, account):
        """The vehicle this account sends for, or None."""
        return self._map.get(account)

    def accounts(self):
        return dict(self._map)

    def status(self, account):
        with self._lock:
            return dict(self._status[account])

    # ── coming in ──

    def note_info(self, account, info):
        with self._lock:
            self._status[account]["info"] = {"fw": info.get("fw"), "odo": info.get("odo") or 0}

    def note_stick(self, device, ts):
        """The stick told a moment. An old one may cover what the second source had to fill."""
        now = self._clock()
        with self._lock:
            if ts >= now - SETTLE_S:
                self._stick_at[device] = now
            else:
                lo, hi = self._dirty.get(device, (ts, ts))
                self._dirty[device] = (min(lo, ts), max(hi, ts))

    def stick_silent(self, device):
        with self._lock:
            return self._clock() - self._stick_at.get(device, self._started) > SILENT_S

    def take(self, account, data):
        """Store one telegram. True once it is safe in the database (then it may be confirmed)."""
        device = self._map[account]
        ts = int(data["ts"])
        fields = {k: v for k, v in data.items() if k != "ts" and isinstance(v, (int, float))}
        if not fields:
            return False
        try:
            db = self._get_db()
            try:
                if fields.get("od") is not None:
                    fields["od"] = round(fields["od"] + self._offset(db, account, device, ts), 1)
                # the same moment again (the confirmation got lost): a row in use stays as it is
                db.execute("INSERT INTO second_rows (device, ts, data, state, account) VALUES (?, ?, ?, 'new', ?) "
                           "ON CONFLICT(device, ts) DO NOTHING", (device, ts, json.dumps(fields), account))
                db.commit()
            finally:
                db.close()
        except Exception:
            log.exception("second source: a row of %s was not stored", account)
            return False
        with self._lock:
            s = self._status[account]
            s["received"] += 1
            s["last_at"] = self._clock()
            s["last_ts"] = max(ts, s["last_ts"] or 0)
            if ts < self._clock() - SETTLE_S and any(d == device and a != account for a, d in self._map.items()):
                lo, hi = self._dirty.get(device, (ts, ts))      # may cover what a sender after this one had to fill
                self._dirty[device] = (min(lo, ts), max(hi, ts))
        data.update(fields)
        return True

    def _offset(self, db, account, device, ts):
        """Dashboard km minus what the second source sends. The stick adds the offset before it sends (firmware 1.6.10+);
        over Bluetooth it tells the bare odometer, so the same is added here."""
        since = stick_cfg.corrected_since(db, device)
        if not since or datetime.fromtimestamp(ts, config.LOCAL_TZ).strftime("%Y-%m-%dT%H:%M:%S") < since:
            return 0
        last = stick_cfg.last_sent(db, device) or {}
        km = (last.get("cfg") or {}).get("o", config.ODO_OFFSET_KM)
        with self._lock:
            added = (self._status[account]["info"] or {}).get("odo") or 0
        return km - added

    # ── the worker ──

    def round(self):
        """Look at every row that is due. Without InfluxDB nothing is decided."""
        if self._store is None:
            return
        db = self._get_db()
        try:
            devices = [r[0] for r in db.execute("SELECT DISTINCT device FROM second_rows ORDER BY device")]
        finally:
            db.close()
        with self._lock:
            for device in [d for d in self._dirty if d not in devices]:
                del self._dirty[device]                 # a vehicle with the stick alone
        for device in devices:
            try:
                self._device_round(device)
                self._looked_back.add(device)
            except Exception as e:
                log.warning("second source: %s not compared, tried again in a minute (%s)", device, type(e).__name__)

    def _device_round(self, device):
        now = self._clock()
        with self._lock:
            dirty = self._dirty.pop(device, None)
        db = self._get_db()
        try:
            floor = charge_guard.floor(db)
            due = [dict(r) for r in db.execute(
                "SELECT ts, data, state, account FROM second_rows WHERE device = ? AND state != 'used' AND ts <= ? ORDER BY ts",
                (device, now - SETTLE_S))]
            if device not in self._looked_back:
                again = db.execute("SELECT ts, data, state, account FROM second_rows WHERE device = ? AND state = 'used' ORDER BY ts",
                                   (device,)).fetchall()
            elif dirty:
                again = db.execute("SELECT ts, data, state, account FROM second_rows WHERE device = ? AND state = 'used' "
                                   "AND ts BETWEEN ? AND ? ORDER BY ts",
                                   (device, dirty[0] - BETWEEN_S, dirty[1] + BETWEEN_S)).fetchall()
            else:
                again = []
            rows = sorted(due + [dict(r) for r in again], key=lambda r: r["ts"])
            wrote = []
            for part in _stretches(rows):
                wrote += self._stretch(db, device, part, floor)
            db.execute("DELETE FROM second_rows WHERE device = ? AND state = 'used' AND ts < ?",
                       (device, now - KEEP_DAYS * DAY_S))
            db.commit()
        except Exception:
            db.rollback()
            if dirty:
                with self._lock:
                    lo, hi = self._dirty.get(device, dirty)
                    self._dirty[device] = (min(lo, dirty[0]), max(hi, dirty[1]))
            raise
        finally:
            db.close()
        old = [ts for ts in wrote if ts < now - RESCAN_AGE_S]
        if old and self._rescan:
            self._rescan(datetime.fromtimestamp(old[0] - 6 * 3600, timezone.utc),
                         datetime.fromtimestamp(old[-1] + 6 * 3600, timezone.utc))

    def _stretch(self, db, device, part, floor):
        """Decide about rows close together. Returns the times written."""
        start, stop = part[0]["ts"] - BETWEEN_S - 1, part[-1]["ts"] + BETWEEN_S + 2
        ours = {r[0] + 0.5 for r in db.execute(
            "SELECT ts FROM second_rows WHERE device = ? AND state != 'new' AND ts BETWEEN ? AND ?", (device, start, stop))}
        known = sorted((t, f) for t, f in self._store.read(device, start, stop).items() if t not in ours)
        with self._lock:
            rank = {a: n for n, a in enumerate(self._map)}
        place = lambda account: rank.get(account, len(rank))            # noqa: E731 - one no longer assigned comes last
        others = {}                                                     # rank -> its rows that are not up for a decision now
        decide = {r["ts"] for r in part}
        for r in db.execute("SELECT ts, data, account FROM second_rows WHERE device = ? AND ts BETWEEN ? AND ?", (device, start, stop)):
            if r["ts"] not in decide:
                others.setdefault(place(r["account"]), []).append((r["ts"], json.loads(r["data"])))
        wrote, count = [], {"dropped": 0, "written": 0, "taken_back": 0, "billed": 0}
        seen, stayed = None, []
        for r in sorted(part, key=lambda r: (place(r["account"]), r["ts"])):
            ts, row = r["ts"], json.loads(r["data"])
            key = (device, ts)
            if place(r["account"]) != seen:             # the stick and every sender before this one
                known += stayed + [x for n in others if (seen is None or n >= seen) and n < place(r["account"]) for x in others[n]]
                known.sort(key=lambda x: x[0])
                times, fields = [t for t, _ in known], [f for _, f in known]
                seen, stayed = place(r["account"]), []
            billed = charge_guard.before(floor, datetime.fromtimestamp(ts, config.LOCAL_TZ).isoformat())
            if r["state"] != "new" and billed:
                db.execute("UPDATE second_rows SET state = 'used' WHERE device = ? AND ts = ?", key)
            elif billed or covered(ts, row, times, fields):
                if r["state"] != "new":
                    self._store.delete(device, ts + 0.5)
                    count["taken_back"] += 1
                else:
                    count["billed" if billed else "dropped"] += 1
                db.execute("DELETE FROM second_rows WHERE device = ? AND ts = ?", key)
                db.commit()
                continue
            elif r["state"] != "used":
                # noted before the write: a server stopped in between knows the point may be there
                db.execute("UPDATE second_rows SET state = 'writing' WHERE device = ? AND ts = ?", key)
                db.commit()
                self._store.write(device, ts + 0.5, row)
                db.execute("UPDATE second_rows SET state = 'used' WHERE device = ? AND ts = ?", key)
                count["written"] += 1
                wrote.append(ts)
            stayed.append((ts, row))
            db.commit()
        if any(count.values()):
            log.info("second source: %s %s", device, ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in count.items() if n))
            with self._lock:
                for a, d in self._map.items():
                    if d == device:
                        for k, n in count.items():
                            self._status[a][k] += n
        return wrote

    def loop(self):
        while True:
            try:
                self.reload()
                self.round()
            except Exception:
                log.exception("second source: round failed")
            time.sleep(ROUND_S)


def _stretches(rows, gap=600, longest=6 * 3600):
    """Rows cut where nothing lies for a while, so each read of InfluxDB stays small."""
    part = []
    for r in rows:
        if part and (r["ts"] - part[-1]["ts"] > gap or r["ts"] - part[0]["ts"] > longest):
            yield part
            part = []
        part.append(r)
    if part:
        yield part


_current = None


def current():
    """The running instance (settings page), None without the MQTT receiver."""
    return _current


def start(get_db, client, writer, write_v, rescan):
    """Called once by the MQTT receiver."""
    global _current
    db = get_db()
    try:
        mapping = senders(db)
    finally:
        db.close()
    _current = SecondSource(get_db, mapping, InfluxStore(client, writer, write_v) if client else None, rescan=rescan)
    threading.Thread(target=_current.loop, name="second-source", daemon=True).start()
    if mapping:
        log.info("second source: %s", ", ".join(f"{a} for {d}" for a, d in mapping.items()))
    return _current
