"""What the electricity at home really cost, when it was charged and how green
it was (/power).

The question behind it: the flat rate pays so many cents per kWh. What would
have been paid if every charge were settled to the cent?

* energy: every reading's kWh x the price of the quarter hour it was charged
  in. A reading is sent at the END of its quarter, together with the price
  shown at that moment, which already is the next quarter's. So the price comes
  from Tibber's list; without it from the reading before, else from the hour;
* fixed costs: Tibber's monthly fees and the metering operator's charge are
  shared out by kWh: fees of the month / kWh of the whole household x kWh
  charged. In a month that is still running only the part of the fees up to the
  last metered hour counts, or its few kWh would carry all of them;
* average: the household's average price of the month including the same fixed
  costs. That is the way tax rules know for actual cost (ladekosten.py).

A charge without prices for nearly all of its energy is left out on both sides.
Pure functions and reads, no Flask in here.
"""

import calendar
from datetime import datetime, timezone

import fahrzeugmodell as fm
import ladekosten
import tibber_api

QUARTER = 900
MIN_PRICED = 0.98
CHEAP_HOURS = 8                 # "the cheap third of the day"


def _iso(epoch, step):
    return datetime.fromtimestamp(epoch // step * step, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slots(sess, own, prev_of):
    """[(epoch inside the quarter, kWh, price of the reading that came before)] of one charge."""
    if own:
        out = []
        for r in own:
            if r["_utc"] is None or not r["kwh"]:
                continue
            p = prev_of.get(r["id"])
            near = p is not None and 0 < r["_utc"] - p["_utc"] <= QUARTER + 60
            begin = max(p["_utc"], r["_utc"] - QUARTER) if near else r["_utc"] - QUARTER
            out.append(((begin + r["_utc"]) / 2, r["kwh"], p["tibber_price"] if near else r["tibber_price"]))
        return out
    # a charge at home without readings (level only): evenly over its time
    a, b = (fm.order_readings([{"timestamp": sess[k]}])[0]["_utc"] for k in ("start_time", "end_time"))
    if a is None or b is None or b <= a or not sess["total_kwh"]:
        return []
    n = max(1, round((b - a) / QUARTER))
    return [(a + (i + 0.5) * (b - a) / n, sess["total_kwh"] / n, None) for i in range(n)]


def fixed(db, ym):
    """{tibber, meter, avg} in EUR/kWh for a month, None where something is not
    known. avg: the household's average energy price without fees."""
    bill, m = ladekosten.bill_for(db, ym), tibber_api.months(db).get(ym)
    fee, meter = tibber_api.fee(db, ym), tibber_api.meter_fee(db, ym)
    part = 1.0
    if bill:
        kwh = bill["kwh"]
        fee = bill["fees"] if bill["fees"] is not None else fee
        avg = (bill["amount"] - (fee or 0)) / kwh
    elif m and m["kwh"]:
        kwh, avg = m["kwh"], m["cost"] / m["kwh"]
        if not m["complete"]:
            seen = db.execute("SELECT COUNT(*) FROM tibber_hours WHERE kwh IS NOT NULL AND substr(local, 1, 7) = ?", (ym,)).fetchone()[0]
            part = min(1.0, seen / (calendar.monthrange(int(ym[:4]), int(ym[5:7]))[1] * 24))
    else:
        return {"tibber": None, "meter": None, "avg": None, "kwh": None}
    return {"tibber": fee * part / kwh if fee is not None else None, "meter": meter * part / kwh if meter is not None else None,
            "avg": avg, "kwh": kwh}


def _mean(pairs):
    pairs = [(v, w) for v, w in pairs if v is not None and w]
    total = sum(w for _v, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else None


def _r(x, n=2):
    return None if x is None else round(x, n)


def charges(db, sessions, rate):
    """One dict per charge at home, with its slots. rate(ts): the flat rate of the day."""
    by_sess, prev_of, prev = {}, {}, None
    for r in fm.order_readings(db.execute("SELECT * FROM charge_readings").fetchall()):
        if r["_utc"] is None:
            continue
        if prev is not None:
            prev_of[r["id"]] = prev
        by_sess.setdefault(r["session_id"], []).append(r)
        prev = r
    quarters = {r["start"]: r["price"] for r in db.execute("SELECT start, price FROM tibber_quarters")}
    hours = {r["start"]: r["price"] for r in db.execute("SELECT start, price FROM tibber_hours")}
    grid = {r["start"]: (r["ren"], r["co2"]) for r in db.execute("SELECT start, ren, co2 FROM grid_hours")}
    out = []
    for s in sessions:
        slots = []
        for at, kwh, before in _slots(s, by_sess.get(s["id"]), prev_of):
            h = _iso(at, 3600)
            price = quarters.get(_iso(at, QUARTER), before if before is not None else hours.get(h))
            slots.append({"at": at, "kwh": kwh, "price": price, "hour": h, "ren": grid.get(h, (None, None))[0],
                          "co2": grid.get(h, (None, None))[1]})
        total = s["total_kwh"] or 0
        seen = sum(x["kwh"] for x in slots)
        priced = [x for x in slots if x["price"] is not None]
        ok = bool(seen) and sum(x["kwh"] for x in priced) >= MIN_PRICED * seen
        out.append({"id": s["id"], "start": s["start_time"], "ym": s["start_time"][:7], "plate": s["vehicle_plate"], "kwh": total,
                    "flat": s["cost_pauschale"] if s["cost_pauschale"] is not None else total * rate(s["start_time"]),
                    "price": _mean([(x["price"], x["kwh"]) for x in priced]) if ok else None,
                    "ren": _mean([(x["ren"], x["kwh"]) for x in slots]), "co2": _mean([(x["co2"], x["kwh"]) for x in slots]),
                    "slots": slots, "estimated": s["id"] not in by_sess})
    return out


def _household(db, lo, hi):
    """Per month and per hour of the day: mean price over time and how often it was below the flat rate."""
    return [dict(r) for r in db.execute(
        "SELECT start, local, price, kwh FROM tibber_hours WHERE local >= ? AND local < ? ORDER BY start", (lo, hi))]


def report(db, sessions, year, rate, local):
    """Everything /power shows. sessions: charges at home of the chosen vehicle(s)
    in the chosen time. local(epoch) → local datetime."""
    cs = charges(db, sessions, rate)
    lo, hi = (f"{year}-01", f"{int(year) + 1}-01") if year else (min((c["ym"] for c in cs), default="9999"), "9999")
    house = _household(db, lo, hi)
    grid = [(local(datetime.fromisoformat(r["start"].replace("Z", "+00:00")).timestamp()), r["ren"], r["co2"]) for r in db.execute(
        "SELECT start, ren, co2 FROM grid_hours WHERE start >= ? ORDER BY start", (lo,))]
    grid = [(t, a, b) for t, a, b in grid if lo <= t.strftime("%Y-%m") < hi]
    yms = sorted({c["ym"] for c in cs} | {h["local"][:7] for h in house})
    fees = {ym: fixed(db, ym) for ym in yms}

    for c in cs:
        f = fees[c["ym"]]
        ok = c["price"] is not None
        c["energy"] = c["price"] * c["kwh"] if ok else None
        c["fixed"] = ((f["tibber"] or 0) + (f["meter"] or 0)) * c["kwh"]
        c["real"] = c["energy"] + c["fixed"] if ok else None
        c["gain"] = c["flat"] - c["real"] if ok else None
        c["average"] = (f["avg"] + (f["tibber"] or 0) + (f["meter"] or 0)) * c["kwh"] if f["avg"] is not None else None

    def total(rows):
        ok = [c for c in rows if c["real"] is not None]
        kwh = sum(c["kwh"] for c in ok)
        s = lambda k: sum(c[k] for c in ok)
        co2 = [(c["co2"], c["kwh"]) for c in rows]
        return {"n": len(rows), "kwh": _r(sum(c["kwh"] for c in rows), 1), "kwh_priced": _r(kwh, 1), "left_out": len(rows) - len(ok),
                "flat": _r(s("flat")), "energy": _r(s("energy")), "fixed": _r(s("fixed")), "real": _r(s("real")), "gain": _r(s("gain")),
                "average": _r(s("average")) if ok and all(c["average"] is not None for c in ok) else None,
                "ct": _r(s("real") / kwh * 100) if kwh else None, "ct_energy": _r(s("energy") / kwh * 100) if kwh else None,
                "ct_flat": _r(s("flat") / kwh * 100) if kwh else None,
                "ren": _r(_mean([(c["ren"], c["kwh"]) for c in rows]), 1), "co2_g": _r(_mean(co2), 0),
                "co2_kg": _r(_mean(co2) * sum(c["kwh"] for c in rows) / 1000, 0) if _mean(co2) is not None else None}

    months = []
    for ym in yms:
        f, mine = fees[ym], [h for h in house if h["local"][:7] == ym]
        extra = (f["tibber"] or 0) + (f["meter"] or 0)
        below = [h for h in mine if h["price"] + extra < rate(ym + "-15")]
        g = [(a, b) for t, a, b in grid if t.strftime("%Y-%m") == ym]
        t = total([c for c in cs if c["ym"] == ym])
        months.append({"ym": ym, **t, "house_kwh": _r(f["kwh"], 0), "house_ct": _r(f["avg"] * 100) if f["avg"] is not None else None,
                       "fee_ct": _r(f["tibber"] * 100) if f["tibber"] is not None else None,
                       "meter_ct": _r(f["meter"] * 100) if f["meter"] is not None else None,
                       "mean_ct": _r(_mean([(h["price"], 1) for h in mine]) * 100) if mine else None,
                       "below": _r(len(below) / len(mine) * 100, 0) if mine else None,
                       "grid_ren": _r(_mean([(a, 1) for a, _b in g]), 1), "grid_co2": _r(_mean([(b, 1) for _a, b in g]), 0)})

    slots = [(local(x["at"]), x) for c in cs for x in c["slots"]]
    day = [{"h": h, "kwh": 0.0, "price": _r(_mean([(x["price"], 1) for x in house if int(x["local"][11:13]) == h]), 4),
            "ren": _r(_mean([(a, 1) for t, a, _b in grid if t.hour == h]), 1)} for h in range(24)]
    week = [[0.0] * 24 for _ in range(7)]
    for t, x in slots:
        day[t.hour]["kwh"] += x["kwh"]
        week[t.weekday()][t.hour] += x["kwh"]
    for d in day:
        d["kwh"], d["price"] = round(d["kwh"], 1), _r(d["price"] * 100) if d["price"] is not None else None

    # how well the time was chosen: against the mean price of the day, and in its cheapest hours
    days = {}
    for h in house:
        days.setdefault(h["local"][:10], []).append((h["price"], h["start"]))
    cheap = {s for v in days.values() for _p, s in sorted(v)[:CHEAP_HOURS]}
    mean_of = {d: sum(p for p, _s in v) / len(v) for d, v in days.items()}
    timed = [(x, mean_of[t.strftime("%Y-%m-%d")]) for t, x in slots if x["price"] is not None and t.strftime("%Y-%m-%d") in mean_of]
    kwh = sum(x["kwh"] for x, _m in timed)
    ren_mean = _mean([(a, 1) for _t, a, _b in grid])
    house_kwh = sum(h["kwh"] or 0 for h in house)
    ends = sorted((h["price"], h["local"]) for h in house)
    known = [c for c in cs if c["real"] is not None]
    pick = lambda c, k: {"id": c["id"], "start": c["start"][:16], "kwh": _r(c["kwh"], 1), "value": _r(c[k] * (100 if k == "price" else 1), 1)}
    best = {}
    for name, rows, k in (("price", known, "price"), ("ren", [c for c in cs if c["ren"] is not None], "ren")):
        rows = [c for c in rows if c["kwh"] >= 5]
        if len(rows) > 1:
            best[name] = {"low": pick(min(rows, key=lambda c: c[k]), k), "high": pick(max(rows, key=lambda c: c[k]), k)}
    return {
        "total": total(cs), "months": months, "day": day, "week": [[round(v, 1) for v in w] for w in week],
        "timing": {"saved": _r(sum((m - x["price"]) * x["kwh"] for x, m in timed)), "kwh": _r(kwh, 0),
                   "cheap": _r(sum(x["kwh"] for x, _m in timed if x["hour"] in cheap) / kwh * 100, 0)} if kwh else None,
        "green": {"grid": _r(ren_mean, 1), "house": _r(_mean([(g, k) for g, k in _house_green(db, house)]), 1)} if ren_mean is not None else None,
        "house": {"kwh": _r(house_kwh, 0), "below_zero": sum(1 for p, _l in ends if p < 0),
                  "cheapest": {"ct": _r(ends[0][0] * 100, 1), "at": ends[0][1]} if ends else None,
                  "dearest": {"ct": _r(ends[-1][0] * 100, 1), "at": ends[-1][1]} if ends else None} if house else None,
        "best": best,
        "charges": [{"id": c["id"], "start": c["start"][:16], "plate": c["plate"], "kwh": _r(c["kwh"], 1), "estimated": c["estimated"],
                     "ct": _r(c["price"] * 100, 1) if c["price"] is not None else None, "real": _r(c["real"]), "flat": _r(c["flat"]),
                     "gain": _r(c["gain"]), "ren": _r(c["ren"], 0), "co2": _r(c["co2"], 0)} for c in reversed(cs)],
        "missing": {"tibber": not house, "fee": tibber_api.fees(db)[0] is None, "meter": tibber_api.meter_fee(db) is None,
                    "grid": not grid},
    }


def _house_green(db, house):
    grid = {r["start"]: r["ren"] for r in db.execute("SELECT start, ren FROM grid_hours")}
    return [(grid.get(h["start"]), h["kwh"]) for h in house]
