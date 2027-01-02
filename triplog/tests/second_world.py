"""A made-up day of a car with two senders, for the tests of second_source.py.

Day drives, parks and charges second by second; what it did is the truth (trips, charges). The stick and Mate each pick
their rows from it by their own rules (IDTelemetry mod_telemetry.cpp, Mate link/send/RowCapture.kt). run() plays them into the
real receiver parts, the worker and the trip scan on a clock of its own. No figure of the truth comes from that code."""
import bisect
import math
import random
from datetime import datetime, timedelta, timezone

import config
from two_vehicles import DEV1

ODO_OFFSET = 5              # dashboard km minus what the car's bus tells
CAP = 80.0                  # kWh, vehicles.battery_capacity_kwh of the test car
M_PER_DEG = 111_320.0


class Day:
    """legs: ("drive", minutes, km/h) ("halt", seconds) ("park", minutes) ("charge", minutes, kW, dc)."""

    def __init__(self, start, legs, soc=80.0, odo=20_000.3, seed=1):
        self.t0 = int(start.timestamp())
        self.steps, self.trips, self.charges = [], [], []
        rnd = random.Random(seed)
        la, lo, hd, v = 52.5, 13.4, 90.0, 0.0
        t, trip = self.t0, None

        def close():
            nonlocal trip
            if trip:
                trip.update(end=last_move, odo1=odo, soc1=soc)
                self.trips.append(trip)
                trip = None
        last_move = t
        if legs[-1][0] == "charge":
            legs = [*legs, ("halt", 90)]                # unplugged, the car is awake for a moment
        for leg in legs:
            kind = leg[0]
            secs = int(leg[1] * (1 if kind == "halt" else 60))
            if kind in ("park", "charge"):
                close()
            if kind == "charge":
                self.charges.append({"start": t, "end": t + secs, "kwh": leg[2] * secs / 3600, "soc0": soc, "dc": leg[3]})
            for n in range(secs):
                goal = leg[2] if kind == "drive" and n < secs - 16 else 0.0
                v += max(-9.0, min(6.0, goal - v))
                v = max(0.0, v)
                if kind == "drive" and n % 40 == 0:
                    turn = rnd.choice((0, 0, 0, 2.0, -2.0))
                if v > 0:
                    if trip is None:
                        trip = {"start": t, "odo0": odo, "soc0": soc}
                    hd = (hd + turn) % 360
                    d = v / 3.6
                    la += d * math.cos(math.radians(hd)) / M_PER_DEG
                    lo += d * math.sin(math.radians(hd)) / (M_PER_DEG * math.cos(math.radians(la)))
                    odo += d / 1000
                    soc -= d / 1000 * 0.18 / CAP * 100
                    last_move = t
                power = leg[2] if kind == "charge" else (v * 0.18 if v else 0.3)
                if kind == "charge":
                    soc = min(100.0, soc + leg[2] / 3600 / CAP * 100)
                self.steps.append({"t": t, "la": la, "lo": lo, "hd": hd, "v": v, "s": soc, "od": odo, "p": power,
                                   "c": kind == "charge", "dc": kind == "charge" and leg[3], "on": kind != "park"})
                t += 1
            if kind == "charge":
                self.charges[-1]["soc1"] = soc
        close()
        self.end = t

    def _row(self, st, offset):
        out = {"la": round(st["la"], 6), "lo": round(st["lo"], 6), "s": round(st["s"], 1), "p": round(st["p"], 1),
               "v": round(st["v"], 1), "od": math.floor(st["od"]) + offset, "bt": 20, "et": 10, "r": 300.0}
        if st["v"] >= 3:
            out["hd"] = round(st["hd"])
        if st["c"]:
            out["c"] = 1
            if st["dc"]:
                out["dc"] = 1
        return out

    def rows(self, offset, phase=0, every=2, lag=0, halt_row=False):
        """[(ts, fields)] as a sender picks them. phase: seconds its clock is off; every: how often it looks."""
        out, last, curve_at = [], None, -9
        stood = None
        for n, st in enumerate(self.steps):
            if (n + phase) % every:
                continue
            t, v, take = st["t"], st["v"], False
            stood = None if v > 0 else (t if stood is None else stood)
            if last is None:
                take = v > 0 or st["c"]
            else:
                m = math.hypot((st["la"] - last["la"]), (st["lo"] - last["lo"]) * 0.61) * M_PER_DEG
                turned = abs((st["hd"] - last["hd"] + 540) % 360 - 180)
                far = 350 if v > 110 else 200 if v > 80 else 150 if v > 50 else 100
                since = t - last["t"]
                if v >= 3:
                    take = (turned >= 12 and t - curve_at >= 2) or m >= far or since >= 60
                elif st["c"]:
                    take = since >= (15 if st["dc"] else 60) or not last["c"]
                elif last["c"]:
                    take = True                                      # the plug is out: one row without "charging"
                elif halt_row and last["v"] > 0:
                    take = stood is not None and t - stood >= 10
                ended = last["v"] > 0 and v == 0 and (n + every >= len(self.steps) or not self.steps[min(n + every, len(self.steps) - 1)]["on"])
                take = take or ended
                if take and turned >= 12:
                    curve_at = t
            if take and (st["on"] or last is not None and last["v"] > 0):
                out.append((t + lag, self._row(st, offset)))
                last = st
        return out


class MemoryInflux:
    """What InfluxStore does, in memory. Keys are times in seconds, like there."""

    def __init__(self):
        self.points, self.down = {}, False
        self._times = []

    def _check(self):
        if self.down:
            raise ConnectionError("InfluxDB unreachable")

    def write(self, device, ts, fields):
        self._check()
        ts = round(float(ts), 3)
        if ts not in self.points:
            bisect.insort(self._times, ts)
        self.points[ts] = {**self.points.get(ts, {}), **fields}

    def delete(self, device, ts):
        self._check()
        ts = round(float(ts), 3)
        if self.points.pop(ts, None) is not None:
            self._times.remove(ts)

    def read(self, device, start, stop):
        self._check()
        a, b = bisect.bisect_left(self._times, start), bisect.bisect_left(self._times, stop)
        return {t: dict(self.points[t]) for t in self._times[a:b]}


def _inside(t, windows):
    return next((w for w in windows if w[0] <= t < w[1]), None)


def arrivals(rows, dead=(), offline=(), delay=2, drain=0.5):
    """[(arrival, ts, fields)]: nothing recorded while *dead*; kept while *offline* and sent afterwards, oldest first."""
    out, free = [], 0
    for ts, f in rows:
        if _inside(ts, dead):
            continue
        w = _inside(ts, offline)
        at = max(ts + delay, free) if not w else max(w[1] + 5, free)
        free = at + (drain if w or at > ts + delay else 0)
        if w and w[1] == math.inf:
            continue
        out.append((at, ts, f))
    return out


def run(app, db, monkeypatch, day, stick=(), mate=(), third=(), mode="worker", billed=None, influx_down=(), restart=()):
    """Play a day. mode: "stick" today's server, "both" everything written as it comes, "worker" second_source.
    Returns the memory database; trips, charges and sessions are in *db*."""
    import blueprints.charges as charges
    import detector
    import second_source as ss
    clock = [day.t0]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock[0], tz)
    for mod in (app, detector, charges):
        monkeypatch.setattr(mod, "datetime", Clock)
    store = MemoryInflux()

    def query(client, since, device, until=None):
        if device != DEV1:
            return []
        stop = until.timestamp() if until else clock[0] + 1
        return [{"_time": datetime.fromtimestamp(t, timezone.utc), **f} for t, f in store.read(device, since.timestamp(), stop).items()]
    monkeypatch.setattr(detector, "query_drive_data", query)
    monkeypatch.setattr(app, "_influx_soc_for_session", lambda *a, **k: (None, None))
    monkeypatch.setattr(config, "ODO_OFFSET_KM", ODO_OFFSET)
    monkeypatch.setattr(app, "_trend_cache", {})         # the capacity learned in another test
    for table in ("trips", "charges", "charge_sessions", "charge_readings", "second_rows"):
        db.execute(f"DELETE FROM {table}")
    db.execute("UPDATE vehicles SET battery_capacity_kwh = ? WHERE device = ?", (CAP, DEV1))
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, '2020-01-01T00:00:00')", (f"odo_corr_since:{DEV1}",))
    db.execute("DELETE FROM settings WHERE key = 'charge_billed_until'")
    if billed:
        db.execute("INSERT INTO settings (key, value) VALUES ('charge_billed_until', ?)", (billed,))
    db.commit()

    def scan(lo=None, hi=None):
        detector._run_scan(db, None, lo, hi)
        db.commit()

    def new():
        return ss.SecondSource(app.get_db, {"mate": DEV1, "zoe": DEV1}, store, clock=lambda: clock[0], rescan=scan)
    second = new()
    events = sorted([(a, 0, ts, f) for a, ts, f in stick] + [(a, 1, ts, f) for a, ts, f in mate]
                    + [(a, 2, ts, f) for a, ts, f in third], key=lambda e: e[:3])
    end = max([day.end] + [e[0] for e in events]) + 1800
    i, tick, silent_scan = 0, day.t0, None
    restarts = list(restart)
    while tick <= end:
        while i < len(events) and events[i][0] <= tick:
            at, who, ts, f = events[i]
            clock[0] = at
            i += 1
            if who == 0:
                store.down = False                  # the stick keeps its row until the write worked: as if in time
                store.write(DEV1, ts, f)
                second.note_stick(DEV1, ts)
            elif mode == "both":
                store.write(DEV1, ts, {**f, "od": f["od"] + ODO_OFFSET})
            elif mode == "worker":
                assert second.take("mate" if who == 1 else "zoe", {**f, "ts": ts})
            if who == 0 or mode != "stick":
                silent_scan = at + 300
        clock[0] = tick
        store.down = bool(_inside(tick, influx_down))
        if restarts and tick >= restarts[0]:
            restarts.pop(0)
            second = new()
        if mode == "worker":
            second.round()
        if not store.down and ((tick - day.t0) % 600 == 0 or silent_scan and tick >= silent_scan):
            silent_scan = None
            scan()
        tick += 60
    store.down = False
    return store


def local(ts):
    return datetime.fromtimestamp(ts, config.LOCAL_TZ).replace(tzinfo=None).isoformat(timespec="seconds")


def errors(db, day):
    """What the database says about the day, against the truth: a list of (what, deviation). Empty = right."""
    out = []
    trips = [dict(r) for r in db.execute("SELECT * FROM trips ORDER BY start_time")]
    if len(trips) != len(day.trips):
        out.append(("trips", len(trips) - len(day.trips)))
    got, want = sum(t["distance_km"] or 0 for t in trips), sum(t["odo1"] - t["odo0"] for t in day.trips)
    if abs(got - want) > 1.0 + 0.01 * want:
        out.append(("km", round(got - want, 1)))
    got_e, want_e = sum(t["energy_kwh"] or 0 for t in trips), sum(t["soc0"] - t["soc1"] for t in day.trips) * CAP / 100
    if abs(got_e - want_e) > 0.25 + 0.03 * want_e:
        out.append(("kWh driven", round(got_e - want_e, 2)))
    if len(trips) == len(day.trips):
        for t, w in zip(trips, day.trips):
            for side, ts in (("start", w["start"]), ("end", w["end"])):
                off = (datetime.fromisoformat(t[f"{side}_time"]) - datetime.fromisoformat(local(ts))).total_seconds()
                if abs(off) > 90:
                    out.append((f"trip {side} s", round(off)))
    charges = [dict(r) for r in db.execute("SELECT * FROM charges ORDER BY start_time")]
    if len(charges) != len(day.charges):
        out.append(("charges", len(charges) - len(day.charges)))
    got_c, want_c = sum(c["energy_kwh"] or 0 for c in charges), sum(c["kwh"] for c in day.charges)
    if abs(got_c - want_c) > 0.2 + 0.04 * want_c:
        out.append(("kWh charged", round(got_c - want_c, 2)))
    return out


def doubled(store, second_times):
    """Rows of the second source beside rows of the stick (each within a minute of two of them)."""
    stick = sorted(t for t in store.points if t not in second_times)
    n = 0
    for t in second_times:
        i = bisect.bisect_left(stick, t)
        n += 0 < i < len(stick) and stick[i] - stick[i - 1] <= 120
    return n


def at(year, month, day, hour=8, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=config.LOCAL_TZ)


def spans(day, *minutes):
    """Windows in minutes since the start of the day → unix seconds (None: open end)."""
    return [(day.t0 + a * 60, math.inf if b is None else day.t0 + b * 60) for a, b in minutes]


__all__ = ["Day", "MemoryInflux", "arrivals", "at", "doubled", "errors", "local", "run", "spans", "timedelta"]
