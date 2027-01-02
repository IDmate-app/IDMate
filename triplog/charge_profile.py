"""Charging power profile over all charges of a vehicle.

Two views for the analysis tab, filled from the stick's rows while charging:

- by SoC: 5-% steps on the x-axis,
- by time: minutes since the charge began (DC 2-min steps, AC 10-min steps).

Each charge is first averaged per step, then the charges are combined per
step: mean, standard deviation, minimum and maximum across the charges. So a
long charge does not outweigh a short one, and min/max show the best and the
worst charge at that point (e.g. a cold battery).

Metrics: power (kW), current (A), voltage (V), battery temperature (°C).
Power and current come as positive values (the stick sends charging negative).
"""

import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone

import config
import detector
from input_checks import flux_str

log = logging.getLogger(__name__)

METRICS = ("p", "i", "u", "bt")
QUERY_FIELDS = ("p", "i", "u", "bt", "s", "c", "dc", "v", "_eq", "_na")
SOC_STEP = 5
TIME_STEP_MIN = {"dc": 2, "ac": 10}
TIME_MAX_MIN = {"dc": 120, "ac": 24 * 60}
SESSION_GAP_S = 10 * 60      # charging rows further apart = a new charge
MIN_ROWS = 3                 # fewer charging rows = not a usable charge
DC_POWER_KW = 22.0           # above this the charge counts as DC even without the dc flag
WINDOW_PAD = timedelta(minutes=10)
WINDOW_MAX = timedelta(hours=24)
CACHE_TTL_S = 30 * 60

_cache = {}
_cache_lock = threading.Lock()


def is_charging_row(r):
    """The car charges: flag from the stick, or clearly negative power while standing."""
    if (r.get("c") or 0) >= 0.5 or (r.get("dc") or 0) >= 0.5:
        return True
    p = r.get("p")
    return p is not None and p <= -1.0 and (r.get("v") or 0) < 1.0


def charging_rows(rows):
    """Expanded rows -> only the rows where the car charges and stands still."""
    return [r for r in rows if r.get("_time") is not None and is_charging_row(r)
            and (r.get("v") or 0) < 1.0]


SOC_SEEN_TOL = 2.0   # % — first/last charging row this close to the SoC before/after = stick saw the edge


def refine_window(rows, start, end, soc_start=None, soc_end=None):
    """Narrow a charge window (aware datetimes) to what the stick saw charging.

    The beginning moves to the first charging row only if the SoC there is
    still the SoC before the charge (else the stick was asleep when the charge
    began and the old start stays); the end likewise to the last charging row
    only if the SoC did not rise any further afterwards. Never widens the
    window. Returns (start, end) or None without at least two charging rows."""
    ch = [r for r in charging_rows(rows) if start <= r["_time"] <= end]
    if len(ch) < 2:
        return None

    def soc_of(r):
        v = _value(r, "s")
        return v if v is not None and 0 <= v <= 100 else None

    first, last = soc_of(ch[0]), soc_of(ch[-1])
    new_s, new_e = start, end
    if soc_start is not None and first is not None and first - soc_start <= SOC_SEEN_TOL:
        new_s = ch[0]["_time"]
    if soc_end is not None and last is not None and soc_end - last <= SOC_SEEN_TOL:
        new_e = ch[-1]["_time"]
    if new_e <= new_s:
        return None
    return new_s, new_e


def split_sessions(rows):
    """Expanded, time-sorted rows -> list of charges (lists of charging rows)."""
    sessions, cur, last_t = [], [], None
    for r in rows:
        t = r.get("_time")
        if t is None:
            continue
        if not is_charging_row(r):
            if cur:
                sessions.append(cur)
            cur, last_t = [], None
            continue
        if last_t is not None and (t - last_t).total_seconds() > SESSION_GAP_S:
            sessions.append(cur)
            cur = []
        cur.append(r)
        last_t = t
    if cur:
        sessions.append(cur)
    return [s for s in sessions if len(s) >= MIN_ROWS]


def session_type(rows):
    if any((r.get("dc") or 0) >= 0.5 for r in rows):
        return "dc"
    if any((_power_kw(r) or 0) > DC_POWER_KW for r in rows):
        return "dc"
    return "ac"


def _value(r, k):
    v = r.get(k)
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v):
        return None
    if k in ("p", "i"):
        return abs(v)
    return v


def _session_buckets(rows, key_fn):
    """One charge -> {bucket: {metric: mean}}."""
    acc = {}
    for r in rows:
        b = key_fn(r)
        if b is None:
            continue
        slot = acc.setdefault(b, {m: [] for m in METRICS})
        for m in METRICS:
            v = _power_kw(r) if m == "p" else _value(r, m)
            if v is not None:
                slot[m].append(v)
    return {b: {m: (sum(vs) / len(vs)) for m, vs in slot.items() if vs} for b, slot in acc.items()}


def _combine(per_session):
    """[{bucket: {metric: mean}}] -> sorted [{x, n, metric: {mean, std, min, max}}]."""
    by_bucket = {}
    for sess in per_session:
        for b, vals in sess.items():
            slot = by_bucket.setdefault(b, {"n": 0, **{m: [] for m in METRICS}})
            slot["n"] += 1
            for m, v in vals.items():
                slot[m].append(v)
    out = []
    for b in sorted(by_bucket):
        slot = by_bucket[b]
        item = {"x": b, "n": slot["n"]}
        for m in METRICS:
            vs = slot[m]
            if not vs:
                item[m] = None
                continue
            mean = sum(vs) / len(vs)
            std = math.sqrt(sum((v - mean) ** 2 for v in vs) / len(vs)) if len(vs) > 1 else 0.0
            item[m] = {"mean": round(mean, 1), "std": round(std, 1),
                       "min": round(min(vs), 1), "max": round(max(vs), 1)}
        out.append(item)
    return out


def build_profile(rows, kind):
    """Expanded rows of a vehicle -> profile for 'dc' or 'ac' charges."""
    sessions = split_sessions(rows)
    counts = {"dc": 0, "ac": 0}
    chosen = []
    for s in sessions:
        t = session_type(s)
        counts[t] += 1
        if t == kind:
            chosen.append(s)

    step = TIME_STEP_MIN[kind]
    tmax = TIME_MAX_MIN[kind]
    by_soc, by_time = [], []
    for s in chosen:
        t0 = s[0]["_time"]

        def soc_key(r):
            v = _value(r, "s")
            if v is None or v < 0 or v > 100:
                return None
            return min(int(v // SOC_STEP) * SOC_STEP, 100 - SOC_STEP)

        def time_key(r, t0=t0):
            mins = (r["_time"] - t0).total_seconds() / 60.0
            if mins < 0 or mins >= tmax:
                return None
            return int(mins // step) * step

        by_soc.append(_session_buckets(s, soc_key))
        by_time.append(_session_buckets(s, time_key))

    return {
        "type": kind,
        "sessions": len(chosen),
        "counts": counts,
        "soc_step": SOC_STEP,
        "time_step_min": step,
        "by_soc": _combine(by_soc),
        "by_time": _combine(by_time),
    }


def merge_windows(windows):
    """[(start, end)] aware datetimes -> padded, clipped, merged, sorted."""
    ws = []
    for s, e in windows:
        if s is None:
            continue
        e = e or s
        if e < s:
            s, e = e, s
        if e - s > WINDOW_MAX:
            e = s + WINDOW_MAX
        ws.append((s - WINDOW_PAD, e + WINDOW_PAD))
    ws.sort()
    merged = []
    for s, e in ws:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _local(ts):
    if not ts:
        return None
    s = str(ts).strip().replace(" ", "T")
    try:
        if s.endswith("Z") or "+" in s[10:]:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        return datetime.fromisoformat(s).replace(tzinfo=config.LOCAL_TZ)
    except ValueError:
        return None


def charge_windows(db, device, plate):
    """Time windows of all known charges of the vehicle: charges seen in the
    telemetry (table charges) and charge sessions (wallbox, external)."""
    rows = db.execute("SELECT start_time, end_time FROM charges WHERE device = ?", (device,)).fetchall()
    wins = [(_local(r["start_time"]), _local(r["end_time"])) for r in rows]
    if plate:
        rows = db.execute("SELECT start_time, end_time FROM charge_sessions WHERE vehicle_plate = ?",
                          (plate,)).fetchall()
        wins += [(_local(r["start_time"]), _local(r["end_time"])) for r in rows]
    return merge_windows(wins)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _ProfileRows(list):
    complete = True


def fetch_rows(device, windows, client=None):
    """Stick rows inside the windows, expanded (delta compression resolved)."""
    own = client is None
    client = client or detector.get_influx(timeout_ms=15000)
    if not client:
        return []
    fields = " or ".join(f'r._field == "{f}"' for f in QUERY_FIELDS)
    out = _ProfileRows()
    try:
        for s, e in windows:
            q = (f'from(bucket: "{config.INFLUX_BUCKET}")\n'
                 f'  |> range(start: {_iso(s)}, stop: {_iso(e)})\n'
                 f'  |> filter(fn: (r) => r._measurement == "v" and r.d == {flux_str(device)})\n'
                 f'  |> filter(fn: (r) => {fields})\n'
                 f'  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
                 f'  |> sort(columns: ["_time"])\n')
            raw = []
            try:
                for table in client.query_api().query(q, org=config.INFLUX_ORG):
                    for rec in table.records:
                        row = {k: rec.values.get(k) for k in QUERY_FIELDS}
                        row["_time"] = rec.get_time()
                        raw.append(row)
            except Exception:
                out.complete = False
                log.warning("charge profile: window %s..%s failed", s, e, exc_info=True)
                continue
            # each window on its own: a value must not carry over from a far earlier charge
            out.extend(detector.expand_rows(raw))
    finally:
        if own:
            client.close()
    return out


# A charge worth showing one by one (I-004): the stick's rows of a few minutes without energy or level are fragments
SESSION_MIN_MIN = 3.0
SESSION_MIN_KWH = 1.0
SESSION_MIN_GAIN_PCT = 2.0


def _power_kw(r):
    """Power into the battery of one row: the power field, else voltage x current (rows of an older stick carry no power)."""
    p = _value(r, "p")
    if p is not None:
        return p
    u, i = _value(r, "u"), _value(r, "i")
    return u * i / 1000.0 if u is not None and i is not None else None


def session_table(rows, kind, limit):
    """The newest [limit] charges of a kind one by one (model data, AARE-Mate-System L-128): a list of them and, per
    whole percent of level, what each did - the raw matter a charging curve by level and battery temperature can be
    read from. Times UTC to the minute. Rows of one charge lie at most SESSION_GAP_S apart (else it is two), so the
    power of a row holds until the next one; fragments (I-004) are left out and counted."""
    head, curve, fragments = [], [], 0
    built = []
    for s in (s for s in split_sessions(rows) if session_type(s) == kind):
        t0, t1 = s[0]["_time"], s[-1]["_time"]
        socs = [v for v in (_value(r, "s") for r in s) if v is not None and 0 <= v <= 100]
        temps = [v for v in (_value(r, "bt") for r in s) if v is not None]
        powers = [v for v in (_power_kw(r) for r in s) if v is not None]
        kwh, acc = 0.0, {}
        for a, b in zip(s, s[1:]):
            dt = (b["_time"] - a["_time"]).total_seconds()
            p = _power_kw(a)
            if p is None or dt <= 0 or dt > SESSION_GAP_S:
                continue
            kwh += p * dt / 3600.0
            level = _value(a, "s")
            if level is None or level < 0 or level > 100:
                continue
            slot = acc.setdefault(int(level), {"s": 0.0, "p": 0.0, "bt": [], "i": [], "u": []})
            slot["s"] += dt
            slot["p"] += p * dt
            for m in ("bt", "i", "u"):
                v = _value(a, m)
                if v is not None:
                    slot[m].append(v)
        minutes = (t1 - t0).total_seconds() / 60.0
        gain = socs[-1] - socs[0] if socs else 0.0
        if minutes < SESSION_MIN_MIN or (kwh < SESSION_MIN_KWH and gain < SESSION_MIN_GAIN_PCT):
            fragments += 1
            continue
        built.append((t0, minutes, socs, temps, kwh, max(powers) if powers else None, acc))
    for n, (t0, minutes, socs, temps, kwh, peak, acc) in enumerate(built[-limit:]):
        start = t0.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        head.append([n, start, round(minutes, 1), round(socs[0], 1) if socs else None, round(socs[-1], 1) if socs else None,
                     round(kwh, 2), round(peak, 1) if peak is not None else None,
                     round(temps[0], 1) if temps else None, round(temps[-1], 1) if temps else None])
        mean = lambda vs: round(sum(vs) / len(vs), 1) if vs else None
        for level in sorted(acc):
            slot = acc[level]
            if slot["s"] <= 0:
                continue
            curve.append([n, level, round(slot["p"] / slot["s"], 1), mean(slot["bt"]), mean(slot["i"]), mean(slot["u"]), round(slot["s"])])
    return {
        "fragments_left_out": fragments,
        "learned": learned(built),
        "list": {"columns": ["charge", "start_utc", "min", "level_from_pct", "level_to_pct", "kwh", "max_kw", "batt_c_start", "batt_c_end"],
                 "rows": head},
        "by_level": {"columns": ["charge", "level_pct", "kw", "batt_c", "current_a", "voltage_v", "s"], "rows": curve},
        "note": "only the charges the stick sent rows for (the complete list is charging.book); kw: mean power into the battery "
                "while the level stood at that percent (time-weighted), s: seconds spent there; kwh: power summed over time, a row's "
                "power holding until the next; rows without a power field: voltage x current. Fragments (under %d min, or under "
                "%d kWh with under %d %% gained) are left out and counted. The charger's own power is not known here: a flat stretch "
                "below the car's curve can be the charger's limit." % (SESSION_MIN_MIN, SESSION_MIN_KWH, SESSION_MIN_GAIN_PCT),
    }


# What the charges themselves teach (AARE-Mate-System E-062, AARE-Mate-Navi L-067): a battery counts as warm from here,
# a row as not held back by its charger within this share of the highest power seen at its level.
LEARN_WARM_C = 20.0
LEARN_NEAR = 0.9
LEARN_LEVEL_STEP = 5
LEARN_TEMP_STEP = 2
# The share by temperature is read where the car's own curve is flat and high: there the charger shows least.
LEARN_SHARE_LEVELS = (10, 60)
# A share below the curve is the battery's own only where the charger showed it could give more (AARE-Mate-Navi I-103,
# 06.12.2026: "dass langsame Ladestationen, die nur 110 kW hergeben, nicht den Schein eintrügen, dass der Akku gerade nur
# mit 110 kW bei 17 Grad laden könnte"): in the same charge it gave this much more current than in that row (a charger at
# its limit gives the same current all along), or - rows without a current - this much more power (the voltage alone
# rises some 14 % from empty to full). A row this near the curve needs no proof.
LEARN_PROOF_CURRENT = 1.1
LEARN_PROOF_POWER = 1.2
LEARN_PROOF_FREE = 0.95


def learned(built):
    """The charging curve and its share by battery temperature as the car's own charges show them - from every
    charge, warm or not: a car that is always warmed before charging brings few cold charges, but each of its charges
    begins at some temperature (L-067). [built]: the charges of session_table.
    curve: per LEARN_LEVEL_STEP % the middle of the rows with a warm battery that lie near the highest power seen at
    their level (not held back by the charger), and that highest. share: per LEARN_TEMP_STEP K of battery temperature
    the highest share of that curve any charge reached - a lower bound of what the battery takes there, exact once a
    charger strong enough was used at that temperature."""
    rows = []                                   # (charge, level, kW, battery C, A or None)
    peak_kw, peak_a = {}, {}                    # the most each charge's charger gave at any level
    for n, (_t0, _minutes, _socs, _temps, _kwh, _peak, acc) in enumerate(built):
        for level, slot in acc.items():
            if slot["s"] < 10:
                continue
            kw = slot["p"] / slot["s"]
            amps = sum(abs(v) for v in slot["i"]) / len(slot["i"]) if slot["i"] else None
            peak_kw[n] = max(peak_kw.get(n, 0.0), kw)
            if amps is not None:
                peak_a[n] = max(peak_a.get(n, 0.0), amps)
            if slot["bt"]:
                rows.append((n, level, kw, sum(slot["bt"]) / len(slot["bt"]), amps))
    top = {}
    for _n, level, kw, bt, _a in rows:
        if bt >= LEARN_WARM_C:
            top[level] = max(top.get(level, 0.0), kw)
    bands = {}
    for n, level, kw, bt, _a in rows:
        if bt >= LEARN_WARM_C and level in top and kw >= LEARN_NEAR * top[level]:
            b = LEARN_LEVEL_STEP * round(level / LEARN_LEVEL_STEP)
            slot = bands.setdefault(b, {"kw": [], "charges": set(), "top": 0.0})
            slot["kw"].append(kw)
            slot["charges"].add(n)
            slot["top"] = max(slot["top"], kw)
    curve = [[b, round(_median(v["kw"]), 1), round(v["top"], 1), len(v["kw"]), len(v["charges"])] for b, v in sorted(bands.items())]
    # the charges whose charger proved strong: warm, they reached the car's own curve - what such a charge took while
    # the battery was colder was the battery's limit, not the charger's (AARE-Mate-Navi L-072)
    strong = set()
    for v in bands.values():
        strong |= v["charges"]
    known = sorted(top)

    def top_at(level):
        """The highest warm power at a level, between the levels a warm charge passed (not every percent was seen warm)."""
        if not known or level < known[0] or level > known[-1]:
            return None
        if level in top:
            return top[level]
        lo = max(k for k in known if k < level)
        hi = min(k for k in known if k > level)
        return top[lo] + (top[hi] - top[lo]) * (level - lo) / (hi - lo)
    def proven(n, kw, amps, share):
        """Whether the charger of charge [n] could have given more than this row took (I-103)."""
        if n not in strong:
            return False
        if share >= LEARN_PROOF_FREE:
            return True
        if amps is not None and n in peak_a:
            return peak_a[n] >= LEARN_PROOF_CURRENT * amps
        return peak_kw.get(n, 0.0) >= LEARN_PROOF_POWER * kw
    temps = {}
    for n, level, kw, bt, amps in rows:
        ref = top_at(level) if LEARN_SHARE_LEVELS[0] <= level <= LEARN_SHARE_LEVELS[1] else None
        if ref:
            t = int(bt // LEARN_TEMP_STEP) * LEARN_TEMP_STEP
            slot = temps.setdefault(t, {"best": 0.0, "by": {}, "proved": {}})
            share = min(1.0, kw / ref)
            slot["by"][n] = max(slot["by"].get(n, 0.0), share)
            slot["best"] = max(slot["best"], share)
            if proven(n, kw, amps, share):
                slot["proved"][n] = max(slot["proved"].get(n, 0.0), share)
    share = []
    for t, v in sorted(temps.items()):
        proved = list(v["proved"].values())
        share.append([t, t + LEARN_TEMP_STEP, round(v["best"], 3), len(v["by"]), sum(1 for x in v["by"].values() if x >= v["best"] - 0.05),
                      round(max(proved), 3) if proved else None, len(proved)])
    return {
        "curve": {"columns": ["level_pct", "kw", "kw_highest", "rows", "charges"], "rows": curve},
        "share_by_battery_temp": {"columns": ["batt_from_c", "batt_to_c", "share_highest", "charges", "charges_near_it",
                                              "share_strong", "charges_strong"], "rows": share},
        "note": "curve: battery of %d C or warmer, rows within %d %% of the highest power seen at their level. share: power over "
                "the highest seen at that level, between %d and %d %% of level; the highest any charge reached in the band - "
                "a lower bound of what the battery takes at that temperature (a weak charger shows less). A battery that "
"begins cold reads warmer than its coldest cells: its share lags the reading. share_strong: the highest among the "
                "charges whose charger proved strong (warm, they reached the curve) and, in that very charge, gave at least "
                "%d %% more current than in the row (without a current: %d %% more power) - there the battery was the limit, "
                "not the charger; a charger at its own limit gives the same current all along and proves nothing. Served to "
                "the planning only from %d such charges on: one charge alone never lowers what the battery is taken to do." % (
                    LEARN_WARM_C, round((1 - LEARN_NEAR) * 100), LEARN_SHARE_LEVELS[0], LEARN_SHARE_LEVELS[1],
                    round((LEARN_PROOF_CURRENT - 1) * 100), round((LEARN_PROOF_POWER - 1) * 100), SERVE_SHARE_CHARGES),
    }


SERVE_CURVE_CHARGES = 3
# I-103: a share below all of the curve is served once this many charges at chargers proved strong show it
SERVE_SHARE_CHARGES = 2


def served(l):
    """What the planning takes from [learned] (AARE-Mate-Navi L-072, 04.12.2026: "Natürlich soll er die Ladeleistung
    anhand der Ladungen lernen"): the curve's points seen on at least SERVE_CURVE_CHARGES charges as [level %, kW], and
    the share by battery temperature measured on charges whose charger proved strong as [C (the band's middle), share,
    charges] - below all of the curve only from SERVE_SHARE_CHARGES such charges on (I-103). Empty lists where nothing is measured yet - the planning keeps its built-in figures there."""
    curve = [[r[0], r[1]] for r in l["curve"]["rows"] if r[4] >= SERVE_CURVE_CHARGES]
    share = [[(r[0] + r[1]) / 2.0, r[5], r[6]] for r in l["share_by_battery_temp"]["rows"]
             if r[5] is not None and (r[6] >= SERVE_SHARE_CHARGES or r[5] >= LEARN_PROOF_FREE)]
    return {"curve": curve, "share": share}


def _median(vals):
    v = sorted(vals)
    return v[len(v) // 2] if len(v) % 2 else (v[len(v) // 2 - 1] + v[len(v) // 2]) / 2.0


def _built(db, device, plate):
    """Both profiles and the DC charges one by one from one pass over the rows (cached 30 min, or until a new
    charge is known) - the rows themselves are not kept."""
    windows = charge_windows(db, device, plate)
    sig = (len(windows), windows[-1][1].isoformat() if windows else "")
    with _cache_lock:
        hit = _cache.get(device)
        if hit and hit[1] == sig and time.time() - hit[0] < CACHE_TTL_S:
            return hit[2]
    rows = fetch_rows(device, windows) if windows else []
    result = {"sessions_dc": session_table(rows, "dc", SESSIONS_MAX)}
    for kind in ("dc", "ac"):
        result[kind] = build_profile(rows, kind)
        result[kind]["windows"] = len(windows)
    if rows and getattr(rows, "complete", True):
        with _cache_lock:
            _cache[device] = (time.time(), sig, result)
    return result


SESSIONS_MAX = 60


def profile_for(db, device, plate, kind):
    """Cached profile of one vehicle (30 min, or until a new charge is known)."""
    return _built(db, device, plate)[kind]


def sessions_for(db, device, plate, kind="dc", limit=SESSIONS_MAX):
    """The newest DC charges one by one ([session_table]), from the same pass as the profile."""
    table = _built(db, device, plate)["sessions_dc"]
    if limit >= SESSIONS_MAX or kind != "dc":
        return table
    keep = {r[0] for r in table["list"]["rows"][-limit:]}
    return {**table, "list": {**table["list"], "rows": [r for r in table["list"]["rows"] if r[0] in keep]},
            "by_level": {**table["by_level"], "rows": [r for r in table["by_level"]["rows"] if r[0] in keep]}}
