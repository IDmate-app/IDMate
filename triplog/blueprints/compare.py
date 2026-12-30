"""Two vehicles side by side (vehicle_compare.py): the page, its figures and
the trips the models learned from as a table."""

import csv
import io
import threading
import time
from datetime import datetime

from flask import Blueprint, Response, jsonify, render_template, request
from flask_login import login_required

import bms_learn as bl
import vehicle_compare as vc
import vehicle_pick
from app import (_get_charge_efficiency, _real_consumption, _translations, get_bat_kwh, get_db, get_language, log)
from blueprints import bms

compare_bp = Blueprint("compare", __name__)

CACHE_S = 15 * 60
_cache, _lock = {}, threading.Lock()


def _not_found():
    t = _translations.get(get_language(), _translations["DE"])
    return jsonify({"error": t["err_not_found"]}), 404


def _days():
    return 365 if request.args.get("period") == "year" else None


def _sig(db, v):
    """Changes with every trip added, corrected or given a temperature."""
    r = db.execute("SELECT COUNT(*), MAX(end_time), COUNT(temp_c), ROUND(SUM(energy_kwh), 1), ROUND(SUM(distance_km), 1) "
                   "FROM trips WHERE device = ?", (v["device"],)).fetchone()
    return tuple(r)


def _cached(key, make):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_S:
            return hit[1]
    val = make()
    with _lock:
        if len(_cache) > 24:
            _cache.clear()
        _cache[key] = (time.time(), val)
    return val


def _side(db, v, days):
    def make():
        since = datetime.fromtimestamp(time.time() - days * 86400).strftime("%Y-%m-%d") if days else None
        try:
            real = _real_consumption(db, v["plate"], since) or {}
        except Exception:
            log.exception("compare: metered consumption failed for vehicle %s", v["id"])
            real = {}
        s = vc.side(bms._trips(db, v["device"], days=days), real.get("cons_batt"))
        s.update(real={k: real.get(k) for k in ("km", "cons_batt", "cons_grid")},
                 no_temp=sum(1 for r in db.execute(
                     "SELECT 1 FROM trips WHERE device = ? AND temp_c IS NULL AND distance_km >= 10 AND energy_kwh > 0 "
                     "AND start_time < ?", (v["device"], datetime.fromtimestamp(time.time() - 365 * 86400).strftime("%Y-%m-%d")))) if not days else 0,
                 capacity=get_bat_kwh(db, v["device"], datetime.now().isoformat()),
                 efficiency=_get_charge_efficiency(db, v["plate"]))
        return s
    return _cached(("side", v["id"], days, _sig(db, v)), make)


def _public(v, s):
    pts = s["points"]
    return {"id": v["id"], "name": v["name"] or v["plate"], "car": v.get("model") or "",
            "model": s["model"], "usable": s["usable"], "checks": s["checks"], "bands": s["bands"], "sheet": s["sheet"],
            "coverage": s["coverage"], "dots": vc.dots(pts), "real": s["real"], "no_temp": s["no_temp"],
            "capacity": round(s["capacity"], 1) if s["capacity"] else None, "efficiency": s["efficiency"],
            "n": len(pts), "km": round(sum(t["km"] for t in pts)),
            "since": min((t["start"] for t in pts), default="")[:10], "until": max((t["start"] for t in pts), default="")[:10]}


@compare_bp.route("/compare")
@login_required
def compare_page():
    db = get_db()
    try:
        cars = [{"id": v["id"], "name": v["name"] or v["plate"], "trips": db.execute(
            "SELECT COUNT(*) FROM trips WHERE device = ?", (v["device"],)).fetchone()[0]} for v in vehicle_pick.visible(db)]
    finally:
        db.close()
    cars = [c for c in cars if c["trips"]]
    return render_template("compare.html", cars=cars)


@compare_bp.route("/api/compare")
@login_required
def compare_data():
    """?a=<id>&b=<id>&period=all|year"""
    db = get_db()
    try:
        a, b = (vehicle_pick.requested(db, k) if request.args.get(k) else None for k in ("a", "b"))
        if not a or not b or a["id"] == b["id"] or not a["device"] or not b["device"]:
            return _not_found()
        days = _days()
        sa, sb = _side(db, a, days), _side(db, b, days)
        res = _cached(("pair", a["id"], b["id"], days, _sig(db, a), _sig(db, b)), lambda: vc.compare(sa, sb))
        return jsonify({"speeds": vc.SPEEDS, "temps": vc.TEMPS, "a": _public(a, sa), "b": _public(b, sb), **res})
    finally:
        db.close()


@compare_bp.route("/api/model-training.csv")
@login_required
def training_csv():
    """The trips the consumption model learns from, one per line, with what the
    model says for each. No positions, addresses, plate or device name. All
    trips, ?period=year only those the range uses. German Excel style like the
    other lists."""
    db = get_db()
    try:
        v = vehicle_pick.requested(db)
        if not v or not v["device"]:
            return _not_found()
        trips = bms._trips(db, v["device"], days=_days())
    finally:
        db.close()
    model = bl.speed_model(trips)
    used = {id(t) for t in vc.points(trips, model)} if model else set()
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Fahrt", "Start", "Ende", "km", "kWh", "kWh/100 km", "km/h (Schnitt)", "Außentemperatur (°C)",
                "Temperatur aus", "Standzeit vorher (h)", "Regenstufe", "SoC Start (%)", "SoC Ende (%)",
                "im Modell", "Modell kWh/100 km", "Abweichung kWh/100 km"])

    def c(x):
        return "" if x is None else str(x).replace(".", ",")
    for n, t in enumerate(trips, 1):
        ok = id(t) in used
        says = round(bl.trip_prediction(model, t), 2) if ok else None
        w.writerow([n, t["start"], t["end"], c(t["km"]), c(t["kwh"]), c(t["cons"]), c(t["v"]), c(t["temp"]),
                    {"car": "Auto", "archive": "Wetterarchiv"}.get(t["temp_src"], ""), c(t["stood_h"]), c(t["rain"]),
                    c(t["soc_start"]), c(t["soc_end"]), "ja" if ok else "nein", c(says),
                    c(round(t["cons"] - says, 2) if ok else None)])
    name = "idmate-trainingsdaten-%s-%s.csv" % (v["id"], datetime.now().strftime("%Y-%m-%d"))
    return Response(b"\xef\xbb\xbf" + out.getvalue().encode("utf-8"), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={name}"})
