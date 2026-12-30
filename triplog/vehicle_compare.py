"""Two vehicles side by side: what each one's consumption model says under the
same conditions, and whether the two models may be compared at all.

A plain average compares roads and seasons, not cars: one car does the
motorway, the other the town. So the models (bms_learn.speed_model) answer the
same question for both, but only where both have driven:

* sheet():   kWh/100 km of one car for every speed and temperature, each with
             a flag whether its own trips cover it;
* checks():  is the model any good? Residuals per speed band, the spread, and
             the metered consumption (energy charged / odometer), which knows
             nothing of the model;
* fair():    both models on the same trips - those of both cars that lie in
             the range both cover, each car's trips weighing half. The interval
             comes from fitting again on redrawn trips (bootstrap);
* measured(): the same comparison without any model, trips of the same speed
             and temperature against each other. If it says something else than
             fair(), the page says so.

Energy is battery side (drop of the level x capacity at that time).
"""

import random

import bms_learn as bl
import fahrzeugmodell as fm

SPEEDS = tuple(range(30, 131, 5))
TEMPS = tuple(range(-10, 31, 5))
BANDS = ((25, 50), (50, 80), (80, 100), (100, 126))
MIN_TRIPS = 40                 # below: a model exists, but a comparison would be guesswork
MIN_BAND_TRIPS = 8             # trips a speed band needs to be judged
MAX_BIAS = 1.0                 # kWh/100 km a band may be off on average
MAX_MAE = 3.5                  # typical miss of a single trip
METER_LOW, METER_HIGH = -0.15, 0.10   # trips against the metered energy: that one also holds what the parked car drew
ROUNDS = 60                    # refits for the interval
CELL_V, CELL_T, CELL_MIN = 15, 5, 3
AGREE = 1.0                    # kWh/100 km between fair() and measured()


def usable(t):
    """The same rule the model fits with."""
    return bool((t.get("km") or 0) >= fm.MIN_CONS_KM and t.get("cons") and t.get("v")
                and 25 <= t["v"] <= 125 and 5 <= t["cons"] <= 60)


def points(trips, model):
    """The trips the model rests on."""
    return [t for t in trips if usable(t) and (t.get("temp") is not None or not (model and model["temp"]))]


def _mean(pairs):
    w = sum(k for _x, k in pairs)
    return sum(x * k for x, k in pairs) / w if w else None


def _span(trips, key, tail=0.03):
    """Range of a value that holds all but the outer 3 % of the km on each side."""
    vals = sorted((t[key], t["km"]) for t in trips if t.get(key) is not None)
    total = sum(k for _x, k in vals)
    if not total:
        return None
    seen, lo, hi = 0.0, None, None
    for x, k in vals:
        seen += k
        if lo is None and seen >= tail * total:
            lo = x
        if hi is None and seen >= (1 - tail) * total:
            hi = x
    return lo, hi


def coverage(pts):
    return {"v": _span(pts, "v"), "t": _span(pts, "temp")}


def _inside(cov, v, t):
    return bool(cov["v"] and cov["v"][0] - 5 <= v <= cov["v"][1] + 5
                and (cov["t"] is None or t is None or cov["t"][0] - 2.5 <= t <= cov["t"][1] + 2.5))


def sheet(model, cov):
    """[[kWh/100 km, known]] per speed (rows) and temperature (columns), warm car, no wind, dry."""
    return [[[round(bl.consumption(model, v, t), 1), _inside(cov, v, t)] for t in TEMPS] for v in SPEEDS]


def bands(pts, model):
    out = []
    for lo, hi in BANDS:
        g = [t for t in pts if lo <= t["v"] < hi]
        out.append({"from": lo, "to": hi, "n": len(g), "km": round(sum(t["km"] for t in g)),
                    "measured": round(_mean([(t["cons"], t["km"]) for t in g]), 1) if g else None,
                    "bias": round(_mean([(t["cons"] - bl.trip_prediction(model, t), t["km"]) for t in g]), 2) if g and model else None})
    return out


def checks(pts, model, metered):
    """[{key, ok, value…}] - what speaks for and against this model. ok None = cannot be said."""
    if not model:
        return [{"key": "model", "ok": False, "n": len(pts), "need": bl.FIT_MIN_TRIPS}]
    res = [(t["cons"] - bl.trip_prediction(model, t), t["km"]) for t in pts]
    judged = [b for b in bands(pts, model) if b["n"] >= MIN_BAND_TRIPS]
    worst = max(judged, key=lambda b: abs(b["bias"])) if judged else None
    mae = _mean([(abs(r), k) for r, k in res])
    out = [{"key": "trips", "ok": len(pts) >= MIN_TRIPS, "n": len(pts), "km": round(sum(k for _r, k in res))},
           {"key": "temp", "ok": bool(model["temp"])},
           {"key": "bias", "ok": abs(worst["bias"]) <= MAX_BIAS if worst else None,
            "value": worst and worst["bias"], "from": worst and worst["from"], "to": worst and worst["to"]},
           {"key": "mae", "ok": mae <= MAX_MAE, "value": round(mae, 2)}]
    mean = _mean([(t["cons"], t["km"]) for t in pts])
    off = mean / metered - 1 if metered else None
    out.append({"key": "meter", "ok": METER_LOW <= off <= METER_HIGH if off is not None else None, "value": round(mean, 1),
                "metered": metered, "off": round(off * 100) if off is not None else None})
    return out


def _common(a, b, cova, covb):
    """Trips of both cars inside the range both cover, each car's km scaled to one half."""
    out = []
    for own in (a, b):
        g = [t for t in own if _inside(cova, t["v"], t.get("temp")) and _inside(covb, t["v"], t.get("temp"))]
        km = sum(t["km"] for t in g)
        if not km:
            return []
        out += [(t, t["km"] / km / 2) for t in g]
    return out


def _on(model, mix):
    return sum(w * bl.consumption(model, t["v"], t.get("temp")) for t, w in mix)


def fair(a, b, ma, mb, seed=1):
    """Both models on the same trips -> {"a", "b", "diff", "pct", "low", "high", "n"} or None.
    pct: how much more (+) or less (-) b uses than a; low/high: the range 90 % of the refits fall into."""
    mix = _common(a, b, coverage(a), coverage(b))
    if not mix:
        return None
    ca, cb = _on(ma, mix), _on(mb, mix)
    rnd, seen = random.Random(seed), []

    def again(pts, m):
        draw = rnd.choices(pts, k=len(pts))
        f = bl._fit_form(draw, m["form"], m["e_start"]) if m["form"] != "flat" else None
        return f if f else m
    if ma["temp"] and mb["temp"]:
        for _ in range(ROUNDS):
            x, y = _on(again(a, ma), mix), _on(again(b, mb), mix)
            seen.append((y / x - 1) * 100)
        seen.sort()
    lo, hi = (seen[int(0.05 * len(seen))], seen[int(0.95 * len(seen)) - 1]) if seen else (None, None)
    return {"a": round(ca, 1), "b": round(cb, 1), "diff": round(cb - ca, 1), "pct": round((cb / ca - 1) * 100, 1),
            "low": round(lo, 1) if seen else None, "high": round(hi, 1) if seen else None, "n": len(mix),
            "v": [round(max(coverage(a)["v"][0], coverage(b)["v"][0])), round(min(coverage(a)["v"][1], coverage(b)["v"][1]))]}


def measured(a, b, ma, mb):
    """Trips of the same speed and temperature against each other, no model:
    {"diff", "model", "cells", "agree"} or None. model: the difference the models give for the same cells."""
    def cells(pts):
        out = {}
        for t in pts:
            if t.get("temp") is not None:
                out.setdefault((int(t["v"] // CELL_V), int(t["temp"] // CELL_T)), []).append(t)
        return out
    ca, cb = cells(a), cells(b)
    meas, mod, n = [], [], 0
    for c in ca.keys() & cb.keys():
        if len(ca[c]) < CELL_MIN or len(cb[c]) < CELL_MIN:
            continue
        w = min(sum(t["km"] for t in ca[c]), sum(t["km"] for t in cb[c]))
        side = [(_mean([(t["cons"], t["km"]) for t in g]), _mean([(bl.trip_prediction(m, t), t["km"]) for t in g]))
                for g, m in ((ca[c], ma), (cb[c], mb))]
        meas.append((side[1][0] - side[0][0], w))
        mod.append((side[1][1] - side[0][1], w))
        n += 1
    if n < 3:
        return None
    x, y = _mean(meas), _mean(mod)
    return {"diff": round(x, 1), "model": round(y, 1), "cells": n, "agree": abs(x - y) <= AGREE}


def dots(pts, limit=500):
    """Measured trips for the chart, evenly thinned: [km/h, kWh/100 km, °C]."""
    step = max(1, len(pts) / limit)
    return [[round(t["v"]), round(t["cons"], 1), round(t["temp"]) if t.get("temp") is not None else None]
            for t in (pts[int(i * step)] for i in range(int(len(pts) / step)))]


def side(trips, metered):
    """Everything about one car that does not need the other one."""
    model = bl.speed_model(trips)
    pts = points(trips, model)
    cov = coverage(pts)
    ch = checks(pts, model, metered)
    return {"model": model, "points": pts, "coverage": cov, "checks": ch,
            "sheet": sheet(model, cov) if model else None, "bands": bands(pts, model),
            "usable": bool(model) and all(c["ok"] is not False for c in ch)}


def compare(sa, sb):
    """The verdict for two side() results."""
    if not sa["model"] or not sb["model"]:
        return {"fair": None, "measured": None, "ok": False}
    f = fair(sa["points"], sb["points"], sa["model"], sb["model"])
    m = measured(sa["points"], sb["points"], sa["model"], sb["model"])
    return {"fair": f, "measured": m, "ok": bool(f and sa["usable"] and sb["usable"] and (m is None or m["agree"]))}
