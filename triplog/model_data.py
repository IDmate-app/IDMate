"""Model data for analysis (AARE-Mate-System L-128): everything the vehicle's
learned models rest on, in one JSON structure made to be worked through - the
inputs, each step of the fit, what the model says for every trip and how far
it is off, and what is not learned at all. An analyst (a program or a person)
shall be able to recompute every number from this file alone and to find
where a model is wrong and why.

No positions, addresses, place names, plate, device name or tokens.
Times are UTC to the minute ("2026-12-02T07:41Z"); every key carries its unit
(_km, _kmh, _kwh, _kwh100 = kWh per 100 km, _c, _pct, _min, _s, _h, _kw);
tables are {"columns": [...], "rows": [[...]]}.

Served to a logged-in user as a download (/api/model-data) and to the display
app with the vehicle's token (/api/v1/model-data): Mate puts it into the file
it saves from its page "Mein Fahrzeug".
"""
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import bms_learn as bl
import config
import fahrzeugmodell as fm

log = logging.getLogger("triplog.model_data")

FORMAT = "idmate-model-data/1"
CACHE_S = 600                  # a download right after another: the same answer (the build asks InfluxDB)
CHARGES_MAX = 60               # DC charges with their curve, the newest
PLANS_MAX = 30
SPEED_BANDS = ((25, 50), (50, 80), (80, 110), (110, 126))
TEMP_BANDS = ((-50, 0), (0, 10), (10, 20), (20, 60))
KM_BANDS = ((10, 25), (25, 100), (100, 10_000))

_cache = {}
_cache_lock = threading.Lock()


def _utc_minute(local_iso):
    """A local time of the tables as UTC to the minute, None when unreadable."""
    from blueprints import bms
    t = bms._utc(local_iso)
    return t.strftime("%Y-%m-%dT%H:%MZ") if t else None


def _r(v, nd=2):
    return round(v, nd) if isinstance(v, (int, float)) and v == v else None


def _table(columns, rows):
    return {"columns": list(columns), "rows": rows}


def _section(name, make):
    """One part of the file: a part that fails says so and leaves the rest."""
    try:
        return make()
    except Exception as e:                  # the file must not fail as a whole over one part
        log.warning("model data: %s failed", name, exc_info=True)
        return {"error": "%s: %s" % (type(e).__name__, str(e)[:200])}


ABOUT = {
    "purpose": "Everything the vehicle's learned models rest on, to recompute them and to find where a model is wrong and why.",
    "conventions": {
        "time": "UTC to the minute, e.g. 2026-12-02T07:41Z",
        "units": "in every key: _km, _kmh, _kwh, _kwh100 (kWh per 100 km), _c, _pct, _min, _s, _h, _kw",
        "tables": "{columns: [...], rows: [[...]]}; null = not known",
        "speed": "kmh of a trip is its AVERAGE over the whole trip (distance / duration, stops inside it included) - not "
                 "the speed driven on the road. A motorway trip at 130 km/h averages about 110.",
        "energy": "kwh of a trip = drop of the level in percent x capacity at that time (battery side, level read in "
                  "steps of the car's display); below 10 km no consumption is formed",
        "privacy": "no positions, addresses, names, plate or tokens",
    },
    "consumption_model": {
        "formula": "kwh100 = a + b*(kmh/100)^2*air + c*cold_k + p*cold_k*100/max(kmh, HEAT_V_MIN), plus once per trip "
                   "e_start*start_w kWh; cold_k = max(0, COLD_C - temp_c); start_w = 1 - exp(-stood_h/COOL_H) "
                   "(1 when the standing time is unknown); air = (273.15 + AIR_REF_C)/(273.15 + temp_c) when model.air "
                   "is true (the air's density against that at AIR_REF_C: the drag goes with it), else 1",
        "forms": "'km': c is fitted, p = 0 (cold costs per km); 'hour': p is fitted, c = 0 (cold costs per hour, so more "
                 "per km when slow); 'flat': neither (too few trips with a temperature)",
        "fit": "one point per trip of the last 365 days with 25 <= kmh <= 125, 5 <= kwh100 <= 60 and km >= MIN_CONS_KM; "
               "least squares weighted by km, made robust in HUBER_ROUNDS rounds (a trip further off than HUBER_K x "
               "1.4826 x median absolute residual counts less); a form with b <= 0 or a negative cold term is refused",
        "choice": "each form is fitted CV_FOLDS times with every fifth trip left out; cv = sum(|kWh off|) / sum(km) x 100 "
                  "on the trips left out. 'km' is taken unless 'hour' is better by CV_GAIN",
        "start": "e_start = median of what short trips (START_KM) after standing START_STOOD_H or longer used beyond the "
                 "model, from START_MIN_TRIPS such trips; then the fit is repeated with it taken off every trip",
        "rain": "per grade (1 light, 2 moderate, 3 heavy; from the weather archive at the trip's start and end) the "
                "km-weighted mean residual of its trips less that of the dry trips; from RAIN_MIN_TRIPS trips and "
                "RAIN_MIN_KM km, cut to 0..RAIN_MAX_EXTRA",
        "weight_column": "the robust weight is recomputed here from the final model (share of the trip's km that "
                         "counted, 0..1); the fit's own last round can differ slightly",
    },
    "not_learned": [
        "wind: no wind is stored per trip; the range applies head wind physically through b (all of b taken as air drag)",
        "air pressure: the air's density is counted by temperature only - not by height or the weather's pressure",
        "height: climbs and descents are not in the model",
        "charging power: nothing is fitted. charging.profile is a description of the charges seen, "
        "charging.built_in_dc_curve is the fixed curve the route planner uses",
        "battery preheating: nothing on the server",
    ],
    "limits": [
        "one point per trip: what happened inside a trip (speed spread, heating, load) is not seen",
        "the level is read in whole steps: short trips are coarse (about 0.8 kWh per percent)",
        "the model lives in memory and is fitted anew when the trips change: no history of earlier models",
    ],
    "checks": [
        {"id": "C1", "question": "Is the curve right at motorway speed, and at which temperatures is it off?",
         "use": "consumption.fit_quality.by_speed / by_temp; consumption.trips: resid_kwh100 against kmh and temp_c"},
        {"id": "C2", "question": "Do short cold trips bend the fit (start energy against the cold term)?",
         "use": "consumption.start_energy.samples; consumption.fit_quality.by_km; trips with km < 25"},
        {"id": "C3", "question": "Is the rain extra real, or do wet trips differ in speed and temperature?",
         "use": "consumption.rain; trips grouped by rain_grade: kmh, temp_c, resid_kwh100"},
        {"id": "C4", "question": "Which form should win, and is the choice stable?",
         "use": "consumption.forms: cv and the coefficients per fold"},
        {"id": "C5", "question": "Does the figure of the last hours help the forecast?",
         "use": "consumption.recent against the residuals of the newest trips"},
        {"id": "C6", "question": "Is the capacity right and is a percent the same energy at every level?",
         "use": "capacity.points, capacity.soc_profile, capacity.dc_offset, capacity.efficiency"},
        {"id": "C7", "question": "Does the real charging power follow the built-in curve; where not, is it the charger, "
                                 "the level or the battery temperature?",
         "use": "charging.charges (per percent: kw, batt_c; only charges the stick sent rows for) against "
                "charging.built_in_dc_curve; charging.charges.learned: the curve and the share by battery temperature as "
                "these charges show them; charging.book for every charge of the year (energy, levels, mean power)"},
        {"id": "C8", "question": "Which trips were left out, and should they be?", "use": "consumption.excluded; trips with used = false"},
    ],
}


def _constants():
    names = ("FIT_MIN_TRIPS", "FIT_MIN_KM", "FIT_MIN_FAST_KM", "COLD_C", "AIR_REF_C", "COOL_H", "HEAT_V_MIN", "FORMS", "CV_FOLDS", "CV_GAIN",
             "START_KM", "START_STOOD_H", "START_V_MIN", "START_MIN_TRIPS", "HUBER_K", "HUBER_ROUNDS", "RAIN_MIN_TRIPS",
             "RAIN_MIN_KM", "RAIN_MAX_EXTRA", "CRUISE_KMH", "CRUISE_AVG_KMH", "DRIVE_MIN_KM", "FRESH_TRIP_KM")
    out = {n: (list(getattr(bl, n)) if isinstance(getattr(bl, n), tuple) else getattr(bl, n)) for n in names if hasattr(bl, n)}
    out.update(MIN_CONS_KM=fm.MIN_CONS_KM, SPEED_MIN_KMH=25, SPEED_MAX_KMH=125, CONS_MIN_KWH100=5, CONS_MAX_KWH100=60, WINDOW_DAYS=365)
    return out


def _why_not(t, with_temp):
    """Why a trip is not a point of the fit (the first reason that holds), None when it is."""
    if (t.get("km") or 0) < fm.MIN_CONS_KM:
        return "short"
    if not t.get("v"):
        return "no speed"
    if t["v"] < 25:
        return "slower than 25 km/h"
    if t["v"] > 125:
        return "faster than 125 km/h"
    if not t.get("cons"):
        return "no consumption"
    if t["cons"] < 5:
        return "under 5 kWh/100 km"
    if t["cons"] > 60:
        return "over 60 kWh/100 km"
    if with_temp and t.get("temp") is None:
        return "no temperature"
    return None


def _coef(m):
    return {k: _r(m[k], 4) for k in ("a", "b", "c", "p")} if m else None


def _forms(ok, warm):
    """Every form fitted on its own, with the trips left out in turn (as bms_learn._cv_error does it)."""
    out = {}
    for form in bl.FORMS:
        whole = bl._fit_form(warm, form) if warm else None
        folds = []
        for f in range(bl.CV_FOLDS):
            train = [t for i, t in enumerate(warm) if i % bl.CV_FOLDS != f]
            test = [t for i, t in enumerate(warm) if i % bl.CV_FOLDS == f]
            m = bl._fit_form(train, form) if train else None
            km = sum(t["km"] for t in test)
            err = sum(abs(bl.trip_prediction(m, t) - t["cons"]) * t["km"] for t in test) / km if m and km else None
            folds.append({"fold": f, "n_left_out": len(test), "km_left_out": _r(km, 0), "error_kwh100": _r(err), "coefficients": _coef(m)})
        out[form] = {"coefficients": _coef(whole), "refused": whole is None,
                     "cv_kwh100": _r(bl._cv_error(warm, form)) if warm else None, "folds": folds}
    x = bl._fit_speed([[1.0, (t["v"] / 100) ** 2] for t in ok], [t["cons"] for t in ok], [t["km"] for t in ok]) if ok else None
    out["flat"] = {"coefficients": {"a": _r(x[0], 4), "b": _r(x[1], 4), "c": 0.0, "p": 0.0} if x else None, "refused": not x or x[1] <= 0,
                   "note": "speed only, on every usable trip; no trips are left out for it"}
    return out


def _bands(rows, key, bands):
    """bias, mean absolute and root mean square residual per band of [key], weighted by km."""
    out = []
    for lo, hi in bands:
        part = [r for r in rows if r[key] is not None and lo <= r[key] < hi]
        km = sum(r["km"] for r in part)
        if not part or not km:
            out.append({"from": lo, "to": hi, "n": 0})
            continue
        out.append({"from": lo, "to": hi, "n": len(part), "km": _r(km, 0),
                    "bias_kwh100": _r(sum(r["res"] * r["km"] for r in part) / km),
                    "mae_kwh100": _r(sum(abs(r["res"]) * r["km"] for r in part) / km),
                    "rmse_kwh100": _r((sum(r["res"] ** 2 * r["km"] for r in part) / km) ** 0.5)})
    return out


def _consumption(db, v, now):
    from blueprints import bms, readapi
    device = v["device"]
    since = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
    total = db.execute("SELECT COUNT(*) FROM trips WHERE device = ? AND start_time >= ?", (device, since)).fetchone()[0]
    trips = bms._trips(db, device, extra=True)
    model = bms._model(device, trips)
    with_temp = bool(model and model.get("temp"))
    ok = [t for t in trips if bms._usable(t)]
    warm = [t for t in ok if t.get("temp") is not None]
    used = (warm if with_temp else ok) if model else []
    used_ids = {id(t) for t in used}
    fold_of = {id(t): i % bl.CV_FOLDS for i, t in enumerate(warm)}
    # the robust weight, from the final model (see about.consumption_model.weight_column)
    res_used = [t["cons"] - bl.trip_prediction(model, t) for t in used] if model else []
    sigma = 1.4826 * (fm.mad(res_used) or 0) if res_used else 0
    excluded = {"no energy or distance": total - len(trips)}
    cols = ("n", "start_utc", "min", "km", "kwh", "kwh100", "kmh", "temp_c", "temp_src", "stood_h", "rain_grade",
            "soc_start_pct", "soc_end_pct", "batt_c_start", "cabin_c_start", "hvac_kw", "cold_k", "air", "start_w", "used", "why_not",
            "weight", "pred_kwh100", "resid_kwh100", "fold", "start_sample", "start_extra_kwh")
    rows, quality, starts = [], [], []
    for n, t in enumerate(trips):
        t0, t1 = bms._utc(t["start"]), bms._utc(t["end"])
        mins = (t1 - t0).total_seconds() / 60 if t0 and t1 else None
        why = _why_not(t, with_temp)
        in_fit = id(t) in used_ids
        if not in_fit:
            reason = why or ("no model yet" if not model else "not used")
            excluded[reason] = excluded.get(reason, 0) + 1
        pred = res = weight = None
        if model and t.get("v") and t.get("km"):
            pred = bl.trip_prediction(model, t)
            res = t["cons"] - pred if t.get("cons") else None
        if in_fit and res is not None:
            weight = 1.0 if sigma <= 0 or not res else min(1.0, bl.HUBER_K * sigma / abs(res))
            quality.append({"km": t["km"], "res": res, "v": t["v"], "temp": t.get("temp")})
        # the trips the start energy is measured on (bms_learn._start_energy)
        km, kmh = t.get("km") or 0, t.get("v")
        start_extra = None
        if model and bl.START_KM[0] <= km < bl.START_KM[1] and kmh and bl.START_V_MIN <= kmh <= 125 \
                and t.get("stood_h") is not None and t["stood_h"] >= bl.START_STOOD_H and not (with_temp and t.get("temp") is None):
            kwh = t.get("kwh") or (t["cons"] * km / 100.0 if t.get("cons") else None)
            if kwh and kwh > 0:
                start_extra = kwh - bl.consumption(model, kmh, t.get("temp")) * km / 100.0
                starts.append({"n": n, "km": _r(km, 1), "kmh": _r(kmh, 1), "stood_h": t["stood_h"], "temp_c": _r(t.get("temp"), 1),
                               "extra_kwh": _r(start_extra, 3)})
        rows.append([n, _utc_minute(t["start"]), _r(mins, 1), _r(t["km"], 2), _r(t["kwh"], 3), _r(t["cons"], 2), t.get("v"),
                     _r(t.get("temp"), 1), t.get("temp_src"), t.get("stood_h"), t.get("rain"), _r(t.get("soc_start"), 1), _r(t.get("soc_end"), 1),
                     t.get("bat_temp_start"), t.get("cabin_temp_start"), t.get("hvac_kw"), _r(bl.cold_k(t.get("temp")), 1),
                     _r(bl.air(t.get("temp")), 4), _r(bl.start_weight(t.get("stood_h")), 3), in_fit, None if in_fit else (why or ("no model yet" if not model else "not used")),
                     _r(weight, 3), _r(pred), _r(res), fold_of.get(id(t)) if with_temp else None, start_extra is not None, _r(start_extra, 3)])
    km_all = sum(q["km"] for q in quality)
    fit_quality = None
    if quality and km_all:
        fit_quality = {
            "n": len(quality), "km": _r(km_all, 0),
            "bias_kwh100": _r(sum(q["res"] * q["km"] for q in quality) / km_all),
            "mae_kwh100": _r(sum(abs(q["res"]) * q["km"] for q in quality) / km_all),
            "rmse_kwh100": _r((sum(q["res"] ** 2 * q["km"] for q in quality) / km_all) ** 0.5),
            "robust_sigma_kwh100": _r(sigma),
            "note": "residual = measured - model, weighted by km; bias > 0: the car used more than the model says",
            "by_speed": _bands(quality, "v", SPEED_BANDS), "by_temp": _bands(quality, "temp", TEMP_BANDS),
            "by_km": _bands(quality, "km", KM_BANDS),
        }
    # rain: the residuals per grade before the cut (bms_learn.rain_effect)
    rain = None
    if model:
        per = {}
        for t in used:
            if t.get("rain") is None or not t.get("km") or not t.get("cons") or not t.get("v"):
                continue
            per.setdefault(int(t["rain"]), []).append((t["cons"] - bl.trip_prediction(model, t), t["km"]))
        base = bl._wmean(per.get(0) or [])
        rain = {"dry_trips": len(per.get(0) or []), "dry_mean_resid_kwh100": _r(base),
                "grades": [{"grade": g, "trips": len(per.get(g) or []), "km": _r(sum(k for _x, k in per.get(g) or []), 0),
                            "mean_resid_kwh100": _r(bl._wmean(per.get(g) or [])),
                            "extra_before_cut_kwh100": _r(bl._wmean(per[g]) - base) if per.get(g) and base is not None else None,
                            "extra_used_kwh100": (model.get("rain") or {}).get(g)} for g in (1, 2, 3)]}
    recent = {"hours": readapi.RECENT_H, "figure": readapi._driven(trips, now - timedelta(hours=readapi.RECENT_H)),
              "average_days": readapi.AVERAGE_DAYS, "average": readapi._driven(trips, now - timedelta(days=readapi.AVERAGE_DAYS)),
              "trips_n": [n for n, t in enumerate(trips) if (bms._utc(t["end"]) or now - timedelta(days=9999)) >= now - timedelta(hours=readapi.RECENT_H)],
              "note": "the display app multiplies the curve by figure.consumption / curve(figure.speed), within 0.8..1.3, from 50 km on"}
    start_extra_all = [s["extra_kwh"] for s in starts]
    return {
        "model": model,
        "forms": _forms(ok, warm) if ok else None,
        "fit_quality": fit_quality,
        "trips": _table(cols, rows),
        "excluded": {"window_trips": total, "points_of_the_fit": len(used), "by_reason": excluded},
        "start_energy": {"e_start_kwh": (model or {}).get("e_start"), "n": len(starts), "needed": bl.START_MIN_TRIPS,
                         "median_extra_kwh": _r(fm.median(start_extra_all), 3) if start_extra_all else None, "samples": starts},
        "rain": rain,
        "recent": recent,
        "served_to_the_app": readapi._energy_model(db, v),
    }


def _capacity(db, v):
    from app import _capacity_trend, _get_charge_efficiency, get_bat_kwh
    tr = _capacity_trend(db, v["plate"])
    pts = [{"date_utc": _utc_minute(p.get("date")), "capacity_kwh": _r(p.get("cap")), "energy_kwh": _r(p.get("kwh")),
            "level_gain_pct": p.get("dsoc"), "level_from_pct": p.get("s0"), "level_to_pct": p.get("s1"), "dc": p.get("dc")}
           for p in tr.get("points") or []]
    eff = None
    try:
        eff = {"ac": _r(_get_charge_efficiency(db, v["plate"]), 4), "dc": _r(_get_charge_efficiency(db, v["plate"], dc=True), 4)}
    except Exception:                       # the efficiency is a help for reading, not the file's core
        log.debug("model data: efficiency not read", exc_info=True)
    return {
        "capacity_now_kwh": _r(get_bat_kwh(db, v["device"], datetime.now().isoformat())),
        "source": tr.get("source"), "ok": tr.get("ok"), "n": tr.get("n"), "n_reconstructed": tr.get("n_reconstructed"),
        "slope_kwh_per_year": _r(tr.get("slope_per_year"), 3), "span_days": tr.get("span_days"),
        "batteries": [{k: s.get(k) for k in ("from", "nominal", "kind", "n", "cap_now", "slope_per_year", "span_days")} for s in tr.get("segments") or []],
        "battery_change": tr.get("battery_change"),
        "soc_profile": tr.get("soc_profile"), "dc_offset": tr.get("dc_offset"),
        "charge_efficiency": eff,
        "points": pts,
        "note": "source 'counter': the car's energy counter between two trips / the level gained; 'charges': kWh of the "
                "charge x efficiency / the level gained. soc_profile: energy per percent by level band against the mean.",
    }


def _level_display(db, v):
    from blueprints import bms
    st = bms._state(db, v)
    points = [{k: r[k] for k in r.keys() if k not in ("plate", "id")} for r in db.execute(
        "SELECT * FROM bms_points WHERE plate = ? ORDER BY created_at", (v["plate"],))]
    return {"display_model": st.get("display"), "range_model": st.get("range"), "learned": st.get("learn"), "points": points,
            "note": "display_model: level on the display = c0 + c1 x level on the bus + temperature terms; points: typed from "
                    "the display (disp_*) with what the bus said at that moment"}


def _charging(db, v):
    import charge_profile
    from routeplan import energy
    device, plate = v["device"], v["plate"]
    out = {"built_in_dc_curve": {"columns": ["level_pct", "kw"], "rows": [[p, w / 1000.0] for p, w in energy.DC_CURVE],
                                 "note": "the route planner's fixed curve for a warm battery of more than 80 kWh; x 0.875 for a smaller one"}}
    for kind in ("dc", "ac"):
        p = charge_profile.profile_for(db, device, plate, kind)
        out["profile_" + kind] = {"charges": p.get("sessions"), "level_step_pct": p.get("soc_step"),
                                  "by_level": p.get("by_soc"), "note": "p in kW, i in A, u in V, bt battery temperature in C; "
                                  "each: mean, std, min, max over the charges that touched the band"}
    out["charges"] = charge_profile.sessions_for(db, device, plate, "dc", CHARGES_MAX)
    out["book"] = _section("charging.book", lambda: _charge_book(db, v))
    return out


def _charge_book(db, v):
    """Every charge of the last year the server knows, without where (I-004: the charges one by one above are only
    those the stick sent rows for): the charging book - wallbox and outside charges - and the charges the car's own
    telemetry saw."""
    from app import _get_charge_efficiency
    since = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
    eff_ac, eff_dc = _get_charge_efficiency(db, v["plate"]), _get_charge_efficiency(db, v["plate"], dc=True)

    def minutes(a, b, known=None):
        from blueprints import bms
        t0, t1 = bms._utc(a), bms._utc(b)
        return _r((t1 - t0).total_seconds() / 60.0, 0) if t0 and t1 and t1 > t0 else (known if known else None)
    book = []
    for r in db.execute("SELECT session_number, is_external, start_time, end_time, total_kwh, duration_minutes, avg_kw, soc_start, soc_end, "
                        "cost_total, note FROM charge_sessions WHERE vehicle_plate = ? AND start_time >= ? ORDER BY datetime(start_time)",
                        (v["plate"], since)):
        s = dict(r)
        e = fm.session_energy(s, eff_ac, eff_dc) or {}
        dc = False if not s["is_external"] else (fm.is_dc(s) if s["avg_kw"] is not None else None)
        book.append([_utc_minute(s["start_time"]), minutes(s["start_time"], s["end_time"], s["duration_minutes"]),
                     "wallbox" if not s["is_external"] else "outside", dc, _r(s["soc_start"], 1), _r(s["soc_end"], 1),
                     _r(e.get("grid")), _r(e.get("batt")), e.get("source"), _r(s["avg_kw"], 1)])
    seen = [[_utc_minute(r["start_time"]), minutes(r["start_time"], r["end_time"]), r["type"], _r(r["soc_start"], 1), _r(r["soc_end"], 1),
             _r(r["energy_kwh"]), _r(r["max_power_kw"], 1)]
            for r in db.execute("SELECT start_time, end_time, type, soc_start, soc_end, energy_kwh, max_power_kw FROM charges "
                                "WHERE device = ? AND start_time >= ? ORDER BY start_time", (v["device"], since))]
    return {
        "charges": _table(("start_utc", "min", "where", "dc", "level_from_pct", "level_to_pct", "grid_kwh", "battery_kwh", "energy_source", "avg_kw"), book),
        "seen_by_the_car": _table(("start_utc", "min", "type", "level_from_pct", "level_to_pct", "energy_kwh", "max_kw"), seen),
        "note": "charges: the charging book of the last 365 days (wallbox: metered at the wall; outside: from a receipt, an import or "
                "level x capacity - see energy_source); grid and battery side differ by capacity.charge_efficiency. seen_by_the_car: "
                "what the car's telemetry itself recognised as a charge. The same charge can stand in both lists.",
    }


def _plans(db, v):
    """The trips planned on the route tab: what the planner said, without where (no positions, no names)."""
    rows = db.execute("SELECT id, created_at, request, result, sent_at, taken_at FROM route_plans WHERE vehicle_id = ? "
                      "ORDER BY id DESC LIMIT ?", (v["id"], PLANS_MAX)).fetchall()
    out = []
    for r in rows:
        try:
            req, res = json.loads(r["request"]), json.loads(r["result"])
        except ValueError:
            continue
        route = res.get("route") or {}
        out.append({
            "planned_utc": (r["created_at"] or "")[:16] + "Z" if r["created_at"] else None,
            "sent_to_the_car": bool(r["sent_at"]), "taken_by_the_car": bool(r["taken_at"]),
            "level_at_start_pct": req.get("soc"), "rules": req.get("rules"), "kind": req.get("kind"),
            "style": req.get("style"), "own_speed_kmh": req.get("kmh"), "avoid": req.get("avoid"),
            "km": _r((route.get("distance_m") or 0) / 1000.0, 1), "drive_min": _r(res.get("drive_min"), 1),
            "charge_min": _r(res.get("charge_min"), 1), "trip_min": _r(res.get("trip_min"), 1), "arrive_pct": _r(res.get("arrive_pct"), 1),
            "advised_kmh": (res.get("speed") or {}).get("kmh"),
            "stops": [{"at_km": _r((s.get("at_m") or 0) / 1000.0, 1), "kw": s.get("kw"), "arrive_pct": _r(s.get("arrive_pct"), 1),
                       "leave_pct": _r(s.get("leave_pct"), 1), "charge_min": _r(s.get("charge_min"), 1), "leg_kmh": s.get("leg_kmh")}
                      for s in res.get("stops") or []],
        })
    return {"plans": out, "note": "what the planner said for trips planned on the route tab; what the drive then took is not linked to it"}


def _summary(data):
    c = data.get("consumption") or {}
    m = c.get("model") or {}
    q = c.get("fit_quality") or {}
    cap = data.get("capacity") or {}
    ch = (data.get("charging") or {}).get("charges") or {}
    return {
        "consumption_model": ({"form": m.get("form"), "a": m.get("a"), "b": m.get("b"), "c": m.get("c"), "p": m.get("p"),
                               "e_start_kwh": m.get("e_start"), "points": m.get("n"), "km": m.get("km")} if m else "none yet (too few trips)"),
        "fit": {k: q.get(k) for k in ("bias_kwh100", "mae_kwh100", "rmse_kwh100")} if q else None,
        "trips_in_the_file": len((c.get("trips") or {}).get("rows") or []),
        "capacity_now_kwh": cap.get("capacity_now_kwh"), "capacity_points": len(cap.get("points") or []),
        "dc_charges_with_curve": len(((ch.get("list") or {}).get("rows")) or []) if isinstance(ch, dict) else 0,
        "charges_in_the_book": len(((((data.get("charging") or {}).get("book") or {}).get("charges") or {}).get("rows")) or []),
        "charges_seen_by_the_car": len(((((data.get("charging") or {}).get("book") or {}).get("seen_by_the_car") or {}).get("rows")) or []),
        "plans": len((data.get("plans") or {}).get("plans") or []),
    }


def build(db, vehicle_id):
    """The model data of one vehicle (see the module's text). Built anew at most every CACHE_S seconds."""
    with _cache_lock:
        hit = _cache.get(vehicle_id)
        if hit and time.time() - hit[0] < CACHE_S:
            return hit[1]
    row = db.execute("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,)).fetchone()
    if row is None:
        return None
    v = dict(row)
    now = datetime.now(timezone.utc)
    data = {"format": FORMAT, "idmate": config.VERSION, "made_utc": now.strftime("%Y-%m-%dT%H:%MZ"),
            "vehicle": {"model": v.get("model"), "nominal_capacity_kwh": v.get("battery_capacity_kwh")},
            "about": ABOUT, "summary": None, "constants": _section("constants", _constants)}
    if v.get("device"):
        data["consumption"] = _section("consumption", lambda: _consumption(db, v, now))
        data["capacity"] = _section("capacity", lambda: _capacity(db, v))
        data["level_display"] = _section("level_display", lambda: _level_display(db, v))
        data["charging"] = _section("charging", lambda: _charging(db, v))
    data["plans"] = _section("plans", lambda: _plans(db, v))
    data["summary"] = _section("summary", lambda: _summary(data))
    data["sections"] = [k for k in data if k not in ("format", "idmate", "made_utc", "sections")]
    with _cache_lock:
        _cache[vehicle_id] = (time.time(), data)
    return data


def dumps(data):
    """Compact JSON (the file is read by programs: no indentation)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
