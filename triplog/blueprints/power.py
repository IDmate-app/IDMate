"""Electricity at home: what charging really cost against the flat rate, when it
was charged and how green (power_stats.py). It shows figures of the whole
household, so only to users who may see every vehicle."""

from datetime import datetime

from flask import Blueprint, abort, jsonify, render_template, request
from flask_login import current_user, login_required

import detector
import fahrzeugmodell as fm
import ladekosten
import power_stats
from app import _translations, active_vehicle, allowed_vehicle_ids, get_db, get_language
from blueprints.charges import _IS_HOME_SQL

power_bp = Blueprint("power", __name__)


def _open():
    db = get_db()
    if allowed_vehicle_ids(db, current_user) is not None:
        db.close()
        abort(403)
    return db


@power_bp.route("/power")
@login_required
def power_page():
    db = _open()
    try:
        cars = [dict(r) for r in db.execute(
            "SELECT v.id, v.name, v.plate, COUNT(*) AS n FROM vehicles v JOIN charge_sessions ON vehicle_plate = v.plate "
            "WHERE " + _IS_HOME_SQL + " GROUP BY v.id ORDER BY v.id")]
        years = [r[0] for r in db.execute(
            "SELECT DISTINCT substr(start_time, 1, 4) FROM charge_sessions WHERE is_external = 0 ORDER BY 1 DESC")]
        av = active_vehicle(db)
    finally:
        db.close()
    return render_template("power.html", cars=cars, years=years, active_id=av["id"] if av else None,
                           flat_next=ladekosten.OFFICIAL_FLAT.get(datetime.now().year + 1))


@power_bp.route("/api/power")
@login_required
def power_data():
    """?vehicle=<id> (none = all) &year=<YYYY> (none = all)"""
    db = _open()
    try:
        year = request.args.get("year") or ""
        if year and not (year.isdigit() and len(year) == 4):
            return jsonify({"error": _translations.get(get_language(), _translations["DE"])["err_invalid_date"]}), 400
        where, params = _IS_HOME_SQL + " AND COALESCE(total_kwh, 0) > 0 AND start_time LIKE ?", [year + "%"]
        if request.args.get("vehicle"):
            row = db.execute("SELECT plate FROM vehicles WHERE id = ?", (request.args.get("vehicle", type=int),)).fetchone()
            where, params = where + " AND vehicle_plate = ?", params + [row["plate"] if row else ""]
        sessions = db.execute(f"SELECT * FROM charge_sessions WHERE {where} ORDER BY start_time", params).fetchall()
        rate = fm.flat_rates(db.execute("SELECT valid_from, pauschale_kwh FROM charge_tariffs").fetchall())
        names = {r["plate"]: r["name"] or r["plate"] for r in db.execute("SELECT plate, name FROM vehicles")}
        d = power_stats.report(db, sessions, year, rate, lambda t: datetime.fromtimestamp(t, detector.LOCAL_TZ))
    finally:
        db.close()
    for c in d["charges"]:
        c["car"] = names.get(c.pop("plate"), "?")
    return jsonify(d)
