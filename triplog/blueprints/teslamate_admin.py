"""Settings → Interfaces → TeslaMate: broker, car and vehicle. The password is
write-only: no answer contains it. The work is in teslamate_mqtt.py."""

import json
import re

import teslamate_mqtt
from flask import Blueprint, jsonify, request

from app import (_decrypt_setting, _encrypt_setting, _settings_fernet, _translations, admin_required, get_db,
                 get_language, log, reset_device_timer, sse_publish)
from blueprints import ha_link

teslamate_admin_bp = Blueprint("teslamate_admin", __name__)


def _store(device, values, ts, live):
    values = ha_link.clean(values)
    if not values:
        return None
    err = ha_link.store(device, values, ts)
    if err is None:
        reset_device_timer(device)
        if live:
            sse_publish(device, dict(values))
    return err


def _show(device, values):
    values = ha_link.clean(values)
    if values:
        sse_publish(device, values)


def _config(db):
    row = db.execute("SELECT value FROM settings WHERE key = 'teslamate_mqtt'").fetchone()
    if not row or not row["value"]:
        return {}
    try:
        cfg = json.loads(_decrypt_setting(_settings_fernet(), row["value"]))
    except ValueError:
        log.warning("TeslaMate settings are unreadable (SECRET_KEY changed?)")
        return {}
    return cfg if isinstance(cfg, dict) else {}


def start_teslamate():
    """At start-up and after saving."""
    db = get_db()
    try:
        cfg = _config(db)
    finally:
        db.close()
    if teslamate_mqtt.link is None:
        teslamate_mqtt.link = teslamate_mqtt.Link(_store, _show)
    try:
        teslamate_mqtt.link.start(cfg if cfg.get("device") else None)
    except Exception:                           # never keep IDmate from starting
        log.exception("TeslaMate: start failed")


def _status(db):
    cfg, link = _config(db), teslamate_mqtt.link
    cars = db.execute("SELECT plate, name, device FROM vehicles WHERE device IS NOT NULL AND device != '' ORDER BY plate").fetchall()
    return {"device": cfg.get("device", ""), "host": cfg.get("host", ""), "port": cfg.get("port", 1883),
            "user": cfg.get("user", ""), "has_password": bool(cfg.get("password")), "car": cfg.get("car", 1),
            "tls": bool(cfg.get("tls")),
            "vehicles": [{"device": c["device"], "name": c["name"] or c["plate"]} for c in cars],
            "state": link.state if link else "off", "received": link.received() if link else None,
            "last_message": link and link.last_message, "last_stored": link and link.last_stored}


@teslamate_admin_bp.route("/api/admin/teslamate")
@admin_required
def teslamate_get():
    db = get_db()
    try:
        return jsonify(_status(db))
    finally:
        db.close()


@teslamate_admin_bp.route("/api/admin/teslamate", methods=["POST"])
@admin_required
def teslamate_save():
    """{device ('' = off), host, port, user, password (empty = keep), car, tls}."""
    d = request.get_json(silent=True) or {}
    db = get_db()
    try:
        old = _config(db)
        host = re.sub(r"^\w+://", "", str(d.get("host") or "").strip()).rstrip("/")
        cfg = {"device": str(d.get("device") or ""), "host": host, "user": str(d.get("user") or "").strip(),
               "password": str(d.get("password") or ""), **({"tls": True} if d.get("tls") else {})}
        try:
            cfg["port"], cfg["car"] = (int(str(d.get(k, "")).strip() or std) for k, std in (("port", 1883), ("car", 1)))
        except (TypeError, ValueError):
            cfg["port"] = 0
        known = db.execute("SELECT 1 FROM vehicles WHERE device = ?", (cfg["device"],)).fetchone()
        if not 1 <= cfg["port"] <= 65535 or cfg["car"] < 1 or (cfg["device"] and (
                not known or not re.fullmatch(r"[\w.\-]+|\[[0-9a-fA-F:]+\]", host))):
            t = _translations.get(get_language(), _translations["DE"])
            return jsonify({"error": t["err_tm_input"]}), 400
        # The stored password goes only to the broker it was entered for.
        if not cfg["password"] and cfg["user"] and (cfg["host"], cfg["user"]) == (old.get("host"), old.get("user")):
            cfg["password"] = old.get("password", "")
        value = _encrypt_setting(_settings_fernet(), json.dumps(cfg))
        db.execute("INSERT INTO settings (key, value) VALUES ('teslamate_mqtt', ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (value,))
        db.commit()
        start_teslamate()
        return jsonify({"ok": True, **_status(db)})
    finally:
        db.close()
