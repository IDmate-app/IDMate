"""Settings → Interfaces → Tibber: token, monthly fees, fetch now. The token is
write-only: no answer ever contains it. The work is in tibber_api.py."""

import ladekosten
import tibber_api
from flask import Blueprint, jsonify, request

from app import (_decrypt_setting, _encrypt_setting, _settings_fernet,
                 _translations, admin_required, get_db, get_language)

tibber_admin_bp = Blueprint("tibber_admin", __name__)


def _text(key):
    return _translations.get(get_language(), _translations["DE"]).get(key, key) if key else ""


def _status(db):
    s = tibber_api.status(db)
    s["last_error"] = _text(s["last_error"])
    return s


@tibber_admin_bp.route("/api/admin/tibber")
@admin_required
def tibber_get():
    db = get_db()
    try:
        return jsonify(_status(db))
    finally:
        db.close()


@tibber_admin_bp.route("/api/admin/tibber", methods=["POST"])
@admin_required
def tibber_save():
    """{action: save|fetch|clear, token?, fee?, fee31?, meter_fee?}. save stores what is given and
    fetches at once when there is a token; clear removes the token, the fetched
    figures stay."""
    d = request.get_json(silent=True) or {}
    action = d.get("action", "save")
    db = get_db()
    try:
        if action == "clear":
            tibber_api.put(db, "tibber_token", "")
            tibber_api.put(db, "tibber_last_error", "")
            db.commit()
            return jsonify({"ok": True, **_status(db)})
        if action == "save":
            for field, key in (("fee", "tibber_monthly_fee"), ("fee31", "tibber_monthly_fee_31"),
                               ("meter_fee", "metering_fee_year")):
                if field not in d:
                    continue
                raw = str(d.get(field) or "").strip()
                try:
                    tibber_api.put(db, key, ladekosten.parse_amount(raw) if raw else "")
                except ValueError:
                    return jsonify({"error": _text("err_tibber_fee")}), 400
            f30, f31 = tibber_api.fees(db)
            # one day more never costs less, and never more than a day's share
            if f31 is not None and (f30 is None or not f30 <= f31 <= round(f30 * 31 / 30, 2) + 0.01):
                return jsonify({"error": _text("err_tibber_fee31")}), 400
            if str(d.get("token") or "").strip():
                tibber_api.put(db, "tibber_token", _encrypt_setting(_settings_fernet(), str(d["token"]).strip()))
            db.commit()
        row = db.execute("SELECT value FROM settings WHERE key = 'tibber_token'").fetchone()
        err = tibber_api.run(db, _decrypt_setting(_settings_fernet(), row["value"])) if row else ""
        return jsonify({"ok": not err, "error": _text(err), **_status(db)}), 502 if err else 200
    finally:
        db.close()
