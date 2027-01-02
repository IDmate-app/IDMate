"""Split a charge into its plug-ins and undo it (charge_parts.py)."""

from flask import Blueprint, jsonify, request

import charge_parts as cp
import detector
from input_checks import BadValue, checked_timestamp
from app import _translations, admin_required, get_db, get_language, session_soc

charge_split_bp = Blueprint("charge_split", __name__)


def _run(work):
    db = get_db()
    try:
        with db:
            return jsonify({"ok": True, **work(db)})
    except cp.SplitError as e:
        _t = _translations.get(get_language(), _translations["DE"])
        return jsonify({"ok": False, "error": _t[str(e)]}), 409
    finally:
        db.close()


@charge_split_bp.route("/api/charge/sessions/<int:session_id>/split", methods=["POST"])
@admin_required
def split_charge(session_id):
    at = (request.get_json(silent=True) or {}).get("at", [])
    if not isinstance(at, list):
        raise BadValue("at")
    at = [checked_timestamp(a) for a in at]

    def work(db):
        v = db.execute("SELECT v.device FROM vehicles v JOIN charge_sessions cs ON cs.vehicle_plate = v.plate "
                       "WHERE cs.id = ?", (session_id,)).fetchone()
        client = detector.get_influx(timeout_ms=2500) if v and v["device"] else None
        try:
            return {"ids": cp.split(db, session_id, at, lambda main, row: session_soc(
                db, v["device"] if v else None, main, row["start_time"], row["end_time"], row["odometer"], client))}
        finally:
            if client:
                client.close()
    return _run(work)


@charge_split_bp.route("/api/charge/sessions/<int:session_id>/unsplit", methods=["POST"])
@admin_required
def unsplit_charge(session_id):
    return _run(lambda db: {"id": cp.undo(db, session_id)})
