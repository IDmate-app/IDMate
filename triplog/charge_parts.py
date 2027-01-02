"""One charge = one plug-in: totals of a charge from its 15-minute readings, and
splitting a charge that holds several of them.

A split is stored (table charge_splits, one row per part), so every rebuild keeps
it. The original and all its parts must still be open for edits.
The parts are numbered 98a, 98b, …; undo restores the charge as it was."""

import json
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

import charge_guard
import fahrzeugmodell as fm

PAUSE_MIN = 20          # more than one 15-minute interval between two readings
NEW_PLUG_MIN = 720      # a pause this long is a new plug-in in any case
MAX_PARTS = 26          # a … z


class SplitError(ValueError):
    """Carries the translation key of the message."""


def visible_readings(reads):
    """The displayed charging window in chronological order, including DST folds."""
    limit = max(max((r["kwh"] or 0) for r in reads) * 0.30, 0.1)
    strong = [i for i, r in enumerate(reads) if (r["kwh"] or 0) >= limit]
    return reads[strong[0]:strong[-1] + 1] if strong else reads


def totals(db, reads):
    """Columns of charge_sessions from the ordered readings of one charge, plus
    'main': the readings of the visible time window.

    Leading/trailing low-energy readings are trimmed from the window — the
    ~300 Wh handshake at plug-in and the trickle at the end — so the log shows
    when the wallbox actually charged. Energy, costs and meter readings use ALL
    readings (the handshake is metered and paid, too). Threshold = max(30 % of
    the strongest reading, 0.1 kWh): keeps a uniform low-current charge intact.
    Low readings inside the window (pauses) stay."""
    main = visible_readings(reads)
    start, end = main[0]["timestamp"], main[-1]["timestamp"]
    kwh = sum(r["kwh"] or 0 for r in reads)
    odos = [r["odometer"] for r in reads if r["odometer"] is not None]
    try:
        t0, t1 = datetime.fromisoformat(start), datetime.fromisoformat(end)
        # The last interval is seldom full: estimate its minutes from the power before
        minutes, last = 15, main[-1]["kwh"] or 0
        before = (main[-2]["kwh"] or 0) if len(main) >= 2 else 0
        if last > 0 and before > 0:
            minutes = min(last / (before * 4) * 60, 15)
        end = (t1 + timedelta(minutes=round(minutes))).isoformat()
        # real elapsed time (a charge through the double hour is 1 h longer)
        elapsed = ((main[-1]["_utc"] - main[0]["_utc"]) / 60
                   if main[0]["_utc"] is not None and main[-1]["_utc"] is not None
                   else (t1 - t0).total_seconds() / 60)
        duration = max(int(elapsed + round(minutes)), 15)
    except Exception:
        duration = 15

    priced = all(r["tibber_price"] is not None or not r["kwh"] for r in reads)
    dyn = sum((r["kwh"] or 0) * (r["tibber_price"] or 0) + (r["tibber_grundgebuehr"] or 0)
              for r in reads) if priced else None
    flat = kwh * fm.flat_rate(db, start)
    return {"start_time": start, "end_time": end, "meter_start": reads[0]["meter_start"],
            "meter_end": reads[-1]["meter_end"], "total_kwh": round(kwh, 3), "duration_minutes": duration,
            "avg_kw": round(kwh / (duration / 60), 2), "odometer": round(odos[-1]) if odos else None,
            "cost_tibber": round(dyn, 4) if priced else None, "cost_pauschale": round(flat, 4),
            "cost_diff": round(flat - dyn, 4) if priced else None,
            "avg_tibber_price": round(dyn / kwh, 4) if priced and kwh > 0 else None, "main": main}


def _gap(a, b):
    """Minutes between two readings, None when a time cannot be read."""
    return None if a["_utc"] is None or b["_utc"] is None else (b["_utc"] - a["_utc"]) / 60


def highest(odo, new):
    """Highest odometer so far. It only counts up: a lower value is a reading
    entered later or stamped wrongly, and no reason to split at the next one."""
    return new if odo is None else odo if new is None else max(odo, new)


def drove(db, device, prev, odo_before, r):
    """True when the odometer says that the car was driven between two readings.

    The odometer can arrive late: when the last recorded trip before the pause
    already ended at the new value, the car stood there all along."""
    if odo_before is None or r["odometer"] is None or r["odometer"] - odo_before < 1:
        return False
    if device:
        t = db.execute("SELECT odo_end FROM trips WHERE device = ? AND odo_end IS NOT NULL "
                       "AND datetime(end_time) <= datetime(?) ORDER BY datetime(end_time) DESC LIMIT 1",
                       (device, prev["timestamp"])).fetchone()
        if t and t["odo_end"] >= r["odometer"] - 1:
            return False
    return True


def blocks(reads):
    """Runs of charging inside one charge, separated by a pause or a new
    odometer value: [{at, end, kwh, km, pause (minutes before it), new_km,
    propose}]. 'propose': the pause is a new plug-in."""
    out, odo, km = [], None, None
    for prev, r in zip([None] + reads[:-1], reads):
        gap = _gap(prev, r) if prev else None
        new_km = odo is not None and r["odometer"] is not None and r["odometer"] - odo >= 1
        pause = gap is not None and gap > PAUSE_MIN
        if prev is None or pause or new_km:
            out.append({"at": r["timestamp"], "kwh": 0.0, "km": None, "new_km": new_km,
                        "pause": round(gap) - 15 if pause else 0,
                        "propose": bool(pause and (new_km or gap > NEW_PLUG_MIN))})
        b = out[-1]
        b["kwh"] += r["kwh"] or 0
        odo = highest(odo, r["odometer"])
        km = r["odometer"] if r["odometer"] is not None else km
        b["km"] = km
        try:
            b["end"] = (datetime.fromisoformat(r["timestamp"]) + timedelta(minutes=15)).isoformat()
        except ValueError:
            b["end"] = r["timestamp"]
    return out


def forced(db):
    """{plate: [start of every stored part]} for the rebuild."""
    out = {}
    for r in db.execute("SELECT vehicle_plate, at_ts FROM charge_splits"):
        out.setdefault(r["vehicle_plate"], []).append(r["at_ts"])
    return out


def is_part(db, sess):
    return db.execute("SELECT 1 FROM charge_splits WHERE vehicle_plate = ? AND number = ?",
                      (sess["vehicle_plate"], sess["session_number"])).fetchone() is not None


def _readings(db, sid):
    return fm.order_readings(db.execute(
        "SELECT * FROM charge_readings WHERE session_id = ? ORDER BY timestamp", (sid,)).fetchall())


def _write(db, sid, row):
    db.execute(f"UPDATE charge_sessions SET {', '.join(k + ' = ?' for k in row)} WHERE id = ?", [*row.values(), sid])


def time_key(ts):
    """Compare local CSV and webhook times including optional seconds."""
    try:
        return datetime.fromisoformat(str(ts)).isoformat()
    except ValueError:
        return str(ts or "")


def distance(odo, next_odo):
    if odo is None or next_odo is None or next_odo < odo:
        return None
    return round(next_odo - odo, 1)


def sessions_with_distances(db, where, params, *, newest_first=False):
    """Check odometer conflicts against the actual successor, including
    beyond a date filter. Never edit stored distances in a read path."""
    sql = ("SELECT * FROM (SELECT *, LEAD(odometer) OVER "
           "(PARTITION BY vehicle_plate ORDER BY datetime(start_time), id) AS next_odo "
           "FROM charge_sessions) WHERE " + where)
    sql += " ORDER BY datetime(start_time) DESC, id DESC" if newest_first else " ORDER BY datetime(start_time), id"
    rows = [dict(s) for s in db.execute(sql, params)]
    for s in rows:
        nxt = s.pop("next_odo")
        s["distance_conflict"] = ((s["distance"] or 0) < 0 or
                                  (s["odometer"] is not None and nxt is not None and nxt < s["odometer"]))
        if s["distance_conflict"]:
            s["distance"] = None
    return rows


def _distances(db, plate, lo, hi):
    """km to the next charge, for the charges from the one before ``lo`` up to ``hi``."""
    rows = db.execute("SELECT id, start_time, odometer FROM charge_sessions WHERE vehicle_plate = ? "
                      "ORDER BY datetime(start_time), id", (plate,)).fetchall()
    lo, hi = lo.replace(" ", "T"), hi.replace(" ", "T")
    boundary = charge_guard.floor(db)
    for a, b in zip(rows, rows[1:]):
        if charge_guard.before(boundary, a["start_time"]):
            continue
        if (b["start_time"] or "").replace(" ", "T") >= lo and (a["start_time"] or "").replace(" ", "T") <= hi \
                and a["odometer"] is not None and b["odometer"] is not None:
            _write(db, a["id"], {"distance": distance(a["odometer"], b["odometer"])})


def _balance_costs(original, rows):
    """Keep the original four-decimal totals across a split. Only absorb
    rounding noise (half a unit per part and the original)."""
    changes = {}
    for key in ("cost_pauschale", "cost_tibber"):
        values = [r[key] for r in rows]
        if original[key] is None and None in values:
            continue
        if original[key] is None or None in values:
            raise SplitError("charges_split_cost")
        total = sum(Decimal(str(v)) for v in values)
        delta = Decimal(str(original[key])) - total
        if abs(delta) > Decimal("0.00005") * (len(rows) + 1):
            raise SplitError("charges_split_cost")
        if delta:
            changes[key] = delta
    if changes:
        row = max(rows, key=lambda r: r["total_kwh"])
        for key, delta in changes.items():
            row[key] = float(Decimal(str(row[key])) + delta)
        if row["cost_tibber"] is not None:
            row["cost_diff"] = round(row["cost_pauschale"] - row["cost_tibber"], 4)


def rebalance_parts(db, built):
    """Repeat the rounding adjustment only for complete, rebuilt splits.
    Never change earlier parts outside the rebuild, or override new prices."""
    groups = {}
    for r in db.execute("SELECT vehicle_plate, base, at_ts, original FROM charge_splits ORDER BY id"):
        groups.setdefault((r["vehicle_plate"], r["base"]), []).append(r)
    for (plate, _), group in groups.items():
        rows = [built.get((plate, part["at_ts"])) for part in group]
        if not group[0]["original"] or not all(rows):
            continue
        original = json.loads(group[0]["original"])
        if round(sum(r["total_kwh"] for r in rows), 3) != original["total_kwh"]:
            continue
        try:
            _balance_costs(original, rows)
        except SplitError:
            continue  # prices or measurements have changed since the split


def split(db, sid, at, soc=None):
    """Split charge ``sid`` before the readings with the timestamps ``at``.
    ``soc(main, row)`` gives (odometer, soc_start, soc_end) of a part.
    Returns the ids of the parts. The caller commits."""
    sess = db.execute("SELECT * FROM charge_sessions WHERE id = ?", (sid,)).fetchone()
    if not sess or sess["is_external"]:
        raise SplitError("charges_split_none")
    if charge_guard.locked(db, sess["start_time"]):
        raise SplitError("charges_merge_billed")
    plate, base = sess["vehicle_plate"], str(sess["session_number"] or sess["id"])
    if is_part(db, sess):
        raise SplitError("charges_split_again")
    if db.execute("SELECT 1 FROM charge_session_bridges WHERE vehicle_plate = ? AND label = ?",
                  (plate, sess["session_number"])).fetchone():
        raise SplitError("charges_split_merged")
    parts, cut, reads = [], set(at), _readings(db, sid)
    for r in reads:
        if not parts or r["timestamp"] in cut:
            cut.discard(r["timestamp"])          # the double hour has every time twice
            parts.append([])
        parts[-1].append(r)
    if len(parts) < 2 or len(parts) > MAX_PARTS or cut:
        raise SplitError("charges_split_none")

    # Validate exactly the rows to be written, before modifying any links.
    calculated = [totals(db, group) for group in parts]
    energy = sum(Decimal(str(row["total_kwh"])) for row in calculated)
    if energy != Decimal(str(sess["total_kwh"] or 0)).quantize(Decimal("0.001"), ROUND_HALF_UP):
        raise SplitError("charges_split_readings")
    _balance_costs(sess, calculated)

    manual = {f for f in (sess["manual_fields"] or "").split(",") if f}
    ids = []
    for i, reads in enumerate(parts):
        first, last = i == 0, i == len(parts) - 1
        row = calculated[i]
        main = row.pop("main")
        odo, s0, s1 = soc(main, row) if soc else (row["odometer"], None, None)
        # what was entered by hand or known for the whole stays at its end of it
        if first and (s0 is None or "soc_start" in manual):
            s0 = sess["soc_start"]
        if last and (s1 is None or "soc_end" in manual):
            s1 = sess["soc_end"]
        if last and (odo is None or "odometer" in manual):
            odo = sess["odometer"]
        keep = manual & (({"soc_start"} if first else set()) | ({"soc_end", "odometer"} if last else set()))
        number = base + chr(97 + i)
        row.update(odometer=odo, soc_start=s0, soc_end=s1, session_number=number, distance=None,
                   manual_fields=",".join(sorted(keep)) or None)
        if first:
            pid = sid
            _write(db, sid, row)
        else:
            row.update({k: sess[k] for k in ("vehicle_plate", "is_external", "location_name", "operator", "lat", "lon")})
            pid = db.execute(f"INSERT INTO charge_sessions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             list(row.values())).lastrowid
            db.executemany("UPDATE charge_readings SET session_id = ? WHERE id = ?", [(pid, r["id"]) for r in reads])
        db.execute("INSERT INTO charge_splits (vehicle_plate, base, number, at_ts, original) VALUES (?, ?, ?, ?, ?)",
                   (plate, base, number, reads[0]["timestamp"], json.dumps(dict(sess)) if first else None))
        ids.append(pid)
    _distances(db, plate, parts[0][0]["timestamp"], sess["end_time"] or parts[-1][-1]["timestamp"])
    return ids


def undo(db, sid):
    """Join the parts of a split again. Returns the id of the charge."""
    sess = db.execute("SELECT * FROM charge_sessions WHERE id = ?", (sid,)).fetchone()
    own = sess and db.execute("SELECT base FROM charge_splits WHERE vehicle_plate = ? AND number = ?",
                              (sess["vehicle_plate"], sess["session_number"])).fetchone()
    if not own:
        raise SplitError("charges_split_none")
    plate = sess["vehicle_plate"]
    rows = db.execute("SELECT * FROM charge_splits WHERE vehicle_plate = ? AND base = ? ORDER BY id",
                      (plate, own["base"])).fetchall()
    ids = [r["id"] for r in db.execute(
        "SELECT cs.id FROM charge_sessions cs JOIN charge_splits sp ON sp.vehicle_plate = cs.vehicle_plate "
        "AND sp.number = cs.session_number WHERE sp.vehicle_plate = ? AND sp.base = ? "
        "ORDER BY datetime(cs.start_time), cs.id", (plate, own["base"]))]
    if len(ids) != len(rows):               # a part was deleted meanwhile
        raise SplitError("charges_split_changed")
    old = json.loads(rows[0]["original"])
    if charge_guard.sessions_locked(db, ids) or charge_guard.locked(db, old["start_time"]):
        raise SplitError("charges_merge_billed")
    old.pop("id")
    keep, others = ids[0], ids[1:]
    for o in others:
        db.execute("UPDATE charge_readings SET session_id = ? WHERE session_id = ?", (keep, o))
        db.execute("DELETE FROM charge_sessions WHERE id = ?", (o,))
    _write(db, keep, old)
    db.execute("DELETE FROM charge_splits WHERE vehicle_plate = ? AND base = ?", (plate, own["base"]))
    _distances(db, plate, old["start_time"], old["start_time"])
    return keep


def corrected_totals(db, session, kwh, start):
    """Derived values for a manual energy correction. The actual supplier
    amount still comes from the original meter intervals."""
    values = {}
    if session["cost_pauschale"] is not None:
        flat = round(kwh * fm.flat_rate(db, start), 4)
        values["cost_pauschale"] = flat
        if session["cost_tibber"] is not None:
            values["cost_diff"] = round(flat - session["cost_tibber"], 4)
    if session["cost_tibber"] is not None:
        values["avg_tibber_price"] = round(session["cost_tibber"] / kwh, 4) if kwh else None
    return values
