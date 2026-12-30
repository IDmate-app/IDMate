"""Vehicle values from Home Assistant to IDmate (integration "IDMate Telemetry",
menu "Export"): which vehicles may be fed, and the values themselves. The other
direction is /api/ha/vehicles in app.py. Same token for both; writing works only
for vehicles the admin has set to "Home Assistant → IDmate"."""

import hmac
import json
import threading

from flask import Blueprint, jsonify, request

import config
import teslamate_mqtt
from app import (_ha_export_token, _plausible_ts, _sanitize_range, _sanitize_soc, csrf, get_db, influx_write_v, log,
                 reset_device_timer, sse_publish)

ha_link_bp = Blueprint("ha_link", __name__)

MAX_ROWS = 500
# key: (lowest, highest, decimals), the resolution of the telegrams (telegram.py); 0 decimals = whole number
FIELDS = {"la": (-90, 90, 6), "lo": (-180, 180, 6), "hd": (0, 360, 0), "s": (0, 100, 1), "v": (0, 400, 1),
          "p": (-1000, 1000, 1), "et": (-60, 70, 0), "ct": (-60, 90, 0), "r": (0, 2000, 1), "od": (0, 5_000_000, 1),
          "se": (0, 500, 1), "hk": (-50, 100, 2)}

_writer, _lock = None, threading.Lock()


def receive_devices(db):
    """Device tags of the vehicles Home Assistant may feed."""
    row = db.execute("SELECT value FROM settings WHERE key = 'ha_receive_devices'").fetchone()
    try:
        val = json.loads(row["value"]) if row and row["value"] else []
    except ValueError:
        return []
    return [str(d) for d in val] if isinstance(val, list) else []


def _refused():
    """The error answer for a caller without the token, or None."""
    token = _ha_export_token()
    if not token:
        return jsonify({"error": "not_configured"}), 503
    if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()):
        return jsonify({"error": "unauthorized"}), 401
    return None


def _influx():
    global _writer
    with _lock:
        if _writer is None and config.INFLUX_TOKEN:
            from influxdb_client import InfluxDBClient
            from influxdb_client.client.write_api import SYNCHRONOUS
            _writer = InfluxDBClient(url=config.INFLUX_URL, token=config.INFLUX_TOKEN,
                                     org=config.INFLUX_ORG).write_api(write_options=SYNCHRONOUS)
        return _writer


def clean(values):
    """Known fields within their range, everything else left out. A position only as a pair."""
    out = {}
    for key, (lo, hi, digits) in FIELDS.items():
        x = values.get(key)
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not lo <= x <= hi:      # NaN fails too
            continue
        out[key] = round(float(x), digits) if digits else int(round(x))
    if "la" not in out or "lo" not in out or (out["la"] == 0 and out["lo"] == 0):
        out.pop("la", None)
        out.pop("lo", None)
    if "s" in out:
        out["s"] = _sanitize_soc(out["s"])
    if "r" in out:
        out["r"] = _sanitize_range(out["r"])
    if values.get("pk") in (1, True):
        out["pk"] = True
    return {k: v for k, v in out.items() if v is not None}


def store(device, values, ts):
    """Write one cleaned row. Returns None, or the error."""
    writer = _influx()
    return "no InfluxDB token" if writer is None else influx_write_v(writer, device, values, int(ts))


@ha_link_bp.route("/api/ha/targets")
def ha_targets():
    """The vehicles Home Assistant may feed, for the choice in the integration."""
    no = _refused()
    if no:
        return no
    db = get_db()
    try:
        ok = set(receive_devices(db))
        rows = db.execute("SELECT plate, name, model, device FROM vehicles WHERE device IS NOT NULL AND device != '' "
                          "ORDER BY plate").fetchall()
    finally:
        db.close()
    return jsonify({"server": "IDMate", "version": config.VERSION, "vehicles": [
        {"device": r["device"], "plate": r["plate"], "name": r["name"] or r["plate"], "model": r["model"] or ""}
        for r in rows if r["device"] in ok]})


@ha_link_bp.route("/api/ha/state", methods=["POST"])
@csrf.exempt  # no browser session, Bearer token
def ha_state():
    """{"device": …, "rows": [{"ts": unix seconds, "v": {short field names}}]}, oldest first.
    The same row twice is stored once, so the sender may repeat after an error."""
    no = _refused()
    if no:
        return no
    body = request.get_json(force=True, silent=True)
    rows = body.get("rows") if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        return jsonify({"error": "bad_request"}), 400
    device = str(body.get("device") or "")
    db = get_db()
    try:
        allowed = device in receive_devices(db)
    finally:
        db.close()
    if not allowed:
        return jsonify({"error": "not_released"}), 403
    if teslamate_mqtt.feeds(device):            # one source per vehicle
        return jsonify({"ok": True, "stored": 0, "source": "teslamate"})
    if _influx() is None:
        return jsonify({"error": "no_influx"}), 503
    stored, newest = 0, None
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("v"), dict) or not _plausible_ts(row.get("ts")):
            continue
        values = clean(row["v"])
        if not values:
            continue
        err = store(device, values, row["ts"])
        if err is not None:
            log.warning("Home Assistant → InfluxDB write error for %s: %s", device, err)
            return jsonify({"error": "write_failed", "stored": stored}), 503
        stored += 1
        if newest is None or row["ts"] >= newest[0]:
            newest = (row["ts"], values)
    if newest:
        reset_device_timer(device)
        sse_publish(device, dict(newest[1]))
    return jsonify({"ok": True, "stored": stored})
