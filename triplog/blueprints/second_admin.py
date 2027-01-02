"""Settings → Interfaces → More senders per vehicle: which MQTT account beside the stick belongs to which vehicle, what arrives,
and the QR code for Mate.

The accounts themselves are in .env (MQTT_USERS), the address in MQTT_TLS_HOST. The QR code holds the password of the account and
the AES key, so it is only in the answer to a POST of an administrator."""
import json
import os

import config
import second_source
from flask import Blueprint, jsonify, request

from app import admin_required, get_db, log
from blueprints.readapi import _qr_png_b64

second_admin_bp = Blueprint("second_admin", __name__)


def _accounts():
    """{name: password} of MQTT_USERS, without the first one (IDmate itself)."""
    pairs = [p.partition(":") for p in os.environ.get("MQTT_USERS", "").split(",") if ":" in p]
    return {name: password for name, _, password in pairs[1:]}


def _missing(account):
    """What is still to be set up before this account can send, as keys of the texts second_miss_*."""
    return [k for k, bad in (("host", not config.MQTT_TLS_HOST), ("account", account not in _accounts()),
                             ("key", not config.MQTT_AES_KEY)) if bad]


@second_admin_bp.route("/api/admin/second-source")
@admin_required
def second_get():
    db = get_db()
    try:
        vehicles = [dict(r) for r in db.execute("SELECT id, device, COALESCE(NULLIF(name, ''), plate) AS name FROM vehicles "
                                                "WHERE device IS NOT NULL AND device != '' ORDER BY plate")]
        chosen = {r["account"]: r["vehicle_id"] for r in db.execute("SELECT account, vehicle_id FROM vehicle_senders ORDER BY rank, account")}
        rows = {(r[0], r[1] == "used"): r[2] for r in db.execute(
            "SELECT account, CASE state WHEN 'used' THEN 'used' ELSE 'new' END AS s, COUNT(*) FROM second_rows GROUP BY account, s")}
    finally:
        db.close()
    sticks = {v["device"] for v in vehicles}
    running = second_source.current()
    out = []
    for account in [*chosen, *(a for a in _accounts() if a not in chosen)]:
        if account in sticks:
            continue
        device = running.device(account) if running else None
        s = running.status(account) if device else {}
        out.append({"account": account, "vehicle_id": chosen.get(account), "missing": _missing(account),
                    "last_at": s.get("last_at"), "version": (s.get("info") or {}).get("fw"),
                    "waiting": rows.get((account, False), 0), "filled": rows.get((account, True), 0),
                    "live": bool(s.get("last_at") and running.stick_silent(device))})
    return jsonify({"senders": out, "vehicles": vehicles, "own_ca": _fingerprint() is not None})


def _fingerprint():
    import mqtt_cert
    return mqtt_cert.fingerprint(config.MQTT_CA_FILE)


@second_admin_bp.route("/api/admin/second-source/<account>", methods=["POST"])
@admin_required
def second_assign(account):
    """Body: {"vehicle_id": id or null}. The one assigned first counts first after the stick."""
    wanted = (request.get_json(force=True, silent=True) or {}).get("vehicle_id")
    db = get_db()
    try:
        with db:
            if wanted is None:
                db.execute("DELETE FROM vehicle_senders WHERE account = ?", (account,))
            else:
                v = db.execute("SELECT device FROM vehicles WHERE id = ? AND device IS NOT NULL AND device != ''", (wanted,)).fetchone()
                stick = db.execute("SELECT 1 FROM vehicles WHERE device = ?", (account,)).fetchone()
                if v is None or stick or account not in _accounts():
                    return jsonify({"error": "not found"}), 404
                db.execute("INSERT INTO vehicle_senders (account, vehicle_id, rank) "
                           "VALUES (?, ?, (SELECT COALESCE(MAX(rank), 0) + 1 FROM vehicle_senders)) "
                           "ON CONFLICT(account) DO UPDATE SET vehicle_id = excluded.vehicle_id, rank = excluded.rank "
                           "WHERE vehicle_id != excluded.vehicle_id", (account, wanted))
    finally:
        db.close()
    if second_source.current():
        second_source.current().reload()
    log.info("second source: %s %s", account, "assigned" if wanted is not None else "no longer assigned")
    return jsonify({"ok": True})


@second_admin_bp.route("/api/admin/second-source/<account>/qr", methods=["POST"])
@admin_required
def second_qr(account):
    db = get_db()
    try:
        assigned = account in second_source.senders(db)
    finally:
        db.close()
    if not assigned or _missing(account):
        return jsonify({"error": "not set up"}), 404
    payload = {"t": "idmate-send", "v": 1, "host": config.MQTT_TLS_HOST.split(",")[0].strip(), "port": config.MQTT_TLS_PORT,
               "user": account, "pass": _accounts()[account], "key": config.MQTT_AES_KEY}
    ca = _fingerprint()
    if ca:
        payload["ca"] = ca
    log.info("second source: QR code for %s shown", account)
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return jsonify({"qr": _qr_png_b64(text), "text": text})
