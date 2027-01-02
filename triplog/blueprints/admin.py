"""Admin & management routes: settings, value rename/merge, gaps, TeslaMate
import, users, DB stats, geocode, hardware stats (FIXES 6.1).

Moved verbatim out of app.py (``@app.route`` → ``@admin_bp.route``). These views
have no internal ``url_for`` to admin endpoints and templates use hardcoded
paths, so endpoint renaming has no ripple. ``import_job`` and ``_trend_cache``
are module objects mutated in place (safe across ``from app import``). The MQTT
monitor and ``debug_page`` routes stay in app.py — they read MQTT background
globals that get rebound there.
"""

import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import access
import config
import charge_guard
import fahrzeugmodell as fm
import detector
import geocoder as geo
import teslamate_import
from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user
import carrier_stats

from app import (ENCRYPTED_SETTINGS, SECRET_SETTINGS, _decrypt_setting, _encrypt_setting,
                 _find_odo_gaps, _point_in_polygon, _settings_fernet,
                 _translations, _trend_cache, _validate_password, active_device,
                 active_vehicle, admin_required, debug_required,
                 generate_password_hash, get_bat_kwh, get_db, get_language,
                 get_purpose_meta, haversine_m, import_job, log,
                 purpose_groups_follow, rebuild_charge_sessions)
from input_checks import (BadValue, checked_timestamp, day, flag, flux_str, hex_color, id_list,
                          integer, latitude, longitude, number)
from journey_sync import sync_journey_trips
import login_state
import tag_rights
import trip_check

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/admin")
def admin_page():
    prefill_lat = request.args.get("lat", "")
    prefill_lon = request.args.get("lon", "")
    prefill_tab = request.args.get("tab", "")
    prefill_name = request.args.get("name", "")
    db = get_db()
    allowed = access.allowed_vehicle_ids(db, current_user)
    vehicles = [v for v in db.execute("SELECT * FROM vehicles ORDER BY id") if allowed is None or v["id"] in allowed]
    tariffs = db.execute("SELECT * FROM charge_tariffs ORDER BY valid_from DESC").fetchall()
    start_row = db.execute("SELECT value FROM settings WHERE key = 'charge_session_start'").fetchone()
    session_start = int(start_row['value']) if start_row else 1
    bu_row = db.execute("SELECT value FROM settings WHERE key = 'charge_billed_until'").fetchone()
    billed_until = bu_row['value'] if bu_row and bu_row['value'] else ''
    has_routes = db.execute("SELECT 1 FROM route_rules LIMIT 1").fetchone() is not None
    db.close()
    # Telemetry coverage map: own range, default the last 30 days.
    today = datetime.now(detector.LOCAL_TZ).date()
    return render_template("admin.html",
                           carrier_from=(today - timedelta(days=29)).isoformat(),
                           carrier_to=today.isoformat(),
                           prefill_lat=prefill_lat,
                           prefill_lon=prefill_lon,
                           prefill_tab=prefill_tab,
                           has_routes=has_routes,
                           prefill_name=prefill_name,
                           vehicles=vehicles,
                           sees_all=allowed is None,
                           tariffs=tariffs,
                           session_start=session_start,
                           billed_until=billed_until,
                           gap_limits={k: getattr(trip_check, k) for k in (
                               "SPEED_MIN_KMH", "SPEED_MAX_KMH", "SLOW_CHECK_MIN_KM",
                               "CONS_MIN", "CONS_MAX", "CONS_MIN_KM", "SOC_STEP_MAX")},
                           teslamate_configured=teslamate_import.is_configured(),
                           mdl_t={k[4:]: v for k, v in _translations.get(get_language(), _translations["DE"]).items()
                                  if k.startswith("mdl_")})


@admin_bp.route("/api/admin/values")
def admin_values():
    """All used values with counts for purposes, destinations, reasons; for a
    user with assigned vehicles only what belongs to these."""
    db = get_db()
    own, params = access.where_in("device", access.allowed_devices(db))
    offered = tag_rights.offered(db, current_user)

    def used(field):
        return db.execute(
            f"""SELECT {field} AS name, COUNT(*) AS count FROM trips
                WHERE {field} IS NOT NULL AND {field} != '' AND {own}
                GROUP BY {field} ORDER BY {field} COLLATE NOCASE""", params).fetchall()

    purposes = used("purpose")
    destinations = used("destination")
    reasons = used("visit_reason")

    locations = db.execute(
        "SELECT * FROM locations ORDER BY name COLLATE NOCASE"
    ).fetchall()

    # Visit count per location (by geofence match on end coordinates)
    loc_visits = {}
    trips_with_coords = db.execute(
        "SELECT end_lat, end_lon FROM trips WHERE end_lat IS NOT NULL AND end_lon IS NOT NULL AND device = ?",
        (active_device(),),
    ).fetchall()
    for loc in locations:
        count = 0
        poly = None
        if loc["shape"] == "polygon" and loc["polygon_coords"]:
            try:
                poly = json.loads(loc["polygon_coords"])
            except (TypeError, ValueError):
                poly = None
        for t in trips_with_coords:
            if poly:
                if _point_in_polygon(t["end_lat"], t["end_lon"], poly):
                    count += 1
            elif haversine_m(t["end_lat"], t["end_lon"], loc["lat"], loc["lon"]) <= loc["radius_m"]:
                count += 1
        loc_visits[loc["id"]] = count
    # An alias geofence's visits are visits of its parent location.
    for loc in locations:
        parent_id = loc["alias_of"] if "alias_of" in loc.keys() else None
        if parent_id and parent_id in loc_visits:
            loc_visits[parent_id] += loc_visits.get(loc["id"], 0)

    # Preset values (pre-saved suggestions)
    presets_dest = db.execute(
        "SELECT value AS name FROM preset_values WHERE field = 'destination' ORDER BY value COLLATE NOCASE"
    ).fetchall()
    presets_reason = db.execute(
        "SELECT value AS name FROM preset_values WHERE field = 'visit_reason' ORDER BY value COLLATE NOCASE"
    ).fetchall()

    if offered is not None:
        presets_dest = [p for p in presets_dest if p["name"] in offered["destination"]]
        presets_reason = [p for p in presets_reason if p["name"] in offered["visit_reason"]]

    # Merge presets into used values (deduplicated). After append, re-sort
    # because appending breaks the original alphabetic order — a brand-new
    # preset "Apotheke" would otherwise land at the end behind "Zoo".
    dest_names = {d["name"] for d in destinations}
    for p in presets_dest:
        if p["name"] not in dest_names:
            destinations.append({"name": p["name"], "count": 0})
    destinations = sorted(destinations, key=lambda x: (x["name"] or "").lower())

    reason_names = {r["name"] for r in reasons}
    for p in presets_reason:
        if p["name"] not in reason_names:
            reasons.append({"name": p["name"], "count": 0})
    reasons = sorted(reasons, key=lambda x: (x["name"] or "").lower())

    pmeta = [p for p in get_purpose_meta(db) if offered is None or p["name"] in offered["purpose"]]
    db.close()
    return jsonify({
        "purposes": [dict(r) if isinstance(r, sqlite3.Row) else r for r in purposes],
        "destinations": [dict(r) if isinstance(r, sqlite3.Row) else r for r in destinations],
        "visit_reasons": [dict(r) if isinstance(r, sqlite3.Row) else r for r in reasons],
        "locations": [dict(r) for r in locations],
        "location_visits": loc_visits,
        "purpose_meta": pmeta,
        "default_visit_reasons": [],
    })


@admin_bp.route("/api/settings")
def get_settings():
    """All settings as key-value object (sensitive fields decrypted), without
    keys and tokens (SECRET_SETTINGS). Everybody but the administrator gets
    the two values of the display only."""
    db = get_db()
    rows = db.execute("SELECT key, value FROM settings").fetchall()
    db.close()
    f = _settings_fernet()
    result = {}
    for r in rows:
        if r["key"] in SECRET_SETTINGS or not (current_user.is_admin or r["key"] in ("language", "map_style")):
            continue
        v = r["value"]
        if r["key"] in ENCRYPTED_SETTINGS:
            v = _decrypt_setting(f, v)
        result[r["key"]] = v
    return jsonify(result)


@admin_bp.route("/api/settings", methods=["POST"])
@admin_required
def save_settings():
    """Save settings — sensitive fields are stored encrypted.

    @admin_required: settings are global configuration (language, map style,
    tokens, invoice templates) — previously any logged-in user could write
    arbitrary keys (mass assignment) including the invoice_* HTML fields."""
    data = request.get_json()
    db = get_db()
    f = _settings_fernet()
    for key, value in data.items():
        if key in SECRET_SETTINGS:
            continue
        v = str(value)
        if key in ENCRYPTED_SETTINGS:
            v = _encrypt_setting(f, v)
        db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, v, v),
        )
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/ha-export")
@admin_required
def ha_export_get():
    """Home Assistant export config: token, selected devices, vehicle list, URL."""
    db = get_db()
    vehicles = db.execute(
        "SELECT plate, name, device FROM vehicles "
        "WHERE device IS NOT NULL AND device != '' ORDER BY plate"
    ).fetchall()
    tok_row = db.execute(
        "SELECT value FROM settings WHERE key = 'ha_export_token'"
    ).fetchone()
    dev_row = db.execute(
        "SELECT value FROM settings WHERE key = 'ha_export_devices'"
    ).fetchone()
    url_row = db.execute(
        "SELECT value FROM settings WHERE key = 'ha_export_url'"
    ).fetchone()
    from blueprints.ha_link import receive_devices
    receive = set(receive_devices(db))
    db.close()

    token = ""
    if tok_row and tok_row["value"]:
        token = _decrypt_setting(_settings_fernet(), tok_row["value"])
    try:
        selected = set(json.loads(dev_row["value"])) if dev_row and dev_row["value"] else set()
    except Exception:
        selected = set()
    # Prefer the admin-saved base URL (e.g. the LAN IP). Fall back to however
    # this page was reached — which is the reverse-proxy domain when accessed
    # externally, and only the LAN IP when reached directly. Inside Docker the
    # host's LAN IP cannot be auto-detected, so the field is editable.
    url = url_row["value"] if url_row and url_row["value"] else f"{request.scheme}://{request.host}"

    return jsonify({
        "token": token,
        "url": url,
        "vehicles": [
            {
                "device": v["device"],
                "plate": v["plate"],
                "name": v["name"] or v["plate"],
                "exposed": v["device"] in selected,
                "direction": "receive" if v["device"] in receive else "send" if v["device"] in selected else "off",
            }
            for v in vehicles
        ],
    })


@admin_bp.route("/api/admin/ha-export", methods=["POST"])
@admin_required
def ha_export_save():
    """Save selected devices and optionally (re)generate or clear the token.

    Body: {"devices": [...], "receive": [...], "action": "save"|"regenerate"|"clear"}.
    devices: IDmate → Home Assistant, receive: Home Assistant → IDmate. A
    vehicle goes one way only, otherwise its values would run in a circle.
    """
    data = request.get_json(force=True, silent=True) or {}
    action = data.get("action", "save")
    devices = data.get("devices", [])
    if not isinstance(devices, list):
        devices = []
    devices = [str(d) for d in devices]

    db = get_db()
    from blueprints.ha_link import receive_devices
    receive = data.get("receive")
    receive = [str(d) for d in receive] if isinstance(receive, list) else receive_devices(db)
    devices = [d for d in devices if d not in receive]
    db.execute("INSERT INTO settings (key, value) VALUES ('ha_receive_devices', ?) "
               "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(receive),))
    db.execute(
        "INSERT INTO settings (key, value) VALUES ('ha_export_devices', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = ?",
        (json.dumps(devices), json.dumps(devices)),
    )

    # Base URL the HA integration should call (e.g. the LAN IP). Empty -> clear,
    # so it falls back to the request-derived URL.
    if "url" in data:
        url = str(data.get("url") or "").strip().rstrip("/")
        if url:
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('ha_export_url', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = ?",
                (url, url),
            )
        else:
            db.execute("DELETE FROM settings WHERE key = 'ha_export_url'")

    token = None
    if action == "regenerate":
        token = secrets.token_urlsafe(24)
        enc = _encrypt_setting(_settings_fernet(), token)
        db.execute(
            "INSERT INTO settings (key, value) VALUES ('ha_export_token', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (enc, enc),
        )
    elif action == "clear":
        db.execute("DELETE FROM settings WHERE key = 'ha_export_token'")
        token = ""

    db.commit()
    db.close()

    result = {"ok": True, "devices": devices, "receive": receive}
    if token is not None:
        result["token"] = token
    return jsonify(result)


@admin_bp.route("/api/trips/<int:trip_id>/clear-address", methods=["POST"])
def clear_trip_address(trip_id):
    """Clear address(es) of a single trip."""
    data = request.get_json() or {}
    which = data.get("which", "both")  # 'start', 'end', 'both'
    db = get_db()
    if which == "start":
        db.execute("UPDATE trips SET start_address = NULL WHERE id = ?", (trip_id,))
    elif which == "end":
        db.execute("UPDATE trips SET end_address = NULL WHERE id = ?", (trip_id,))
    else:
        db.execute("UPDATE trips SET start_address = NULL, end_address = NULL WHERE id = ?", (trip_id,))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/geocode-missing", methods=["POST"])
@admin_required
def geocode_missing():
    """Geocode missing addresses in the background.
    Activates the geocoder backfill window (slower rate) so we don't burn
    through Nominatim's per-second budget when catching up on a backlog."""
    import threading
    geo.extend_backfill_window()
    def _geocode():
        import geocoder as g
        g.run_once()
    threading.Thread(target=_geocode, daemon=True).start()
    return jsonify({"ok": True, "backfill_active": True})


@admin_bp.route("/api/geocode-status")
@admin_required
def geocode_status():
    """Return current geocoder rate-limit state for the admin UI."""
    active = geo.is_backfill_active()
    until = geo._read_backfill_until() if active else 0.0
    return jsonify({
        "backfill_active": active,
        "backfill_until": until,
        "interval_seconds": (
            config.GEOCODE_BACKFILL_INTERVAL if active else config.GEOCODE_RATE_LIMIT
        ),
        "cooldown_hours": config.GEOCODE_BACKFILL_COOLDOWN_HOURS,
    })


@admin_bp.route("/api/reverse-geocode")
def api_reverse_geocode():
    """On-demand reverse geocode for a single point → name + country code.
    Used as a geofence-name suggestion when creating a geofence from a charge
    that has no station name yet — same source trip destinations use."""
    try:
        lat = latitude(request.args.get("lat"))
        lon = longitude(request.args.get("lon"))
    except (TypeError, ValueError):
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["err_lat_lon_required"]}), 400
    try:
        name, cc = geo.reverse_geocode(lat, lon)
    except Exception as e:
        log.warning("reverse-geocode failed: %s", e)
        return jsonify({"name": "", "country_code": ""})
    return jsonify({"name": name or "", "country_code": (cc or "").upper()[:2]})


@admin_bp.route("/api/purpose-meta", methods=["POST"])
def update_purpose_meta():
    """Create a trip purpose, or update color and is_private of an own one (administrators: of any). The default
    purpose (is_main) is set by administrators."""
    data = request.get_json()
    name = data.get("name", "").strip()
    if not name:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_js_name_required_short"]}), 400

    db = get_db()
    before = db.execute("SELECT is_main FROM purpose_meta WHERE name = ?", (name,)).fetchone()
    if before and tag_rights.refusal(db, current_user, "purpose", name):
        # Somebody else's purpose stays as it is; asking for it puts it on the own list.
        added = db.execute("INSERT OR IGNORE INTO purpose_visibility (name, user_id) VALUES (?, ?)",
                           (name, current_user.id)).rowcount
        db.commit()
        db.close()
        if added:
            return jsonify({"ok": True})
        _t = _translations.get(get_language(), _translations["DE"])
        return jsonify({"error": _t["admin_err_only_own_tags"]}), 403
    private = flag(data.get("is_private", 0))
    if current_user.is_admin:
        is_main = flag(data.get("is_main", 0))
    else:
        is_main = before["is_main"] if before else 0
    if is_main:
        db.execute("UPDATE purpose_meta SET is_main = 0")
    # FIXES 15.2: if the purpose is new, record the creator + grant them
    # visibility so it shows up in the dropdown immediately (even before it
    # appears on any trip).
    is_new = before is None
    uid = current_user.id if current_user.is_authenticated else None
    creator = uid if current_user.is_admin or not tag_rights.in_use(db, "purpose", name) else None
    color = hex_color(data.get("color"), "#8b949e")
    db.execute(
        """INSERT INTO purpose_meta (name, color, is_private, is_main, sort_order, created_by)
           VALUES (?, ?, ?, ?, (SELECT COALESCE(MAX(sort_order),0)+1 FROM purpose_meta), ?)
           ON CONFLICT(name) DO UPDATE SET color = ?, is_private = ?, is_main = ?""",
        (name, color, private, is_main, creator,
         color, private, is_main),
    )
    if is_new and uid is not None:
        db.execute("INSERT OR IGNORE INTO purpose_visibility (name, user_id) VALUES (?, ?)", (name, uid))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/preset-values", methods=["POST"])
def add_preset_value():
    """Save new preset value (destination or visit_reason).
    FIXES 15.2: @login_required (was @admin_required) — every user may create
    their own suggestions; created_by + visibility row makes them visible at once."""
    data = request.get_json()
    field = data.get("field", "").strip()
    value = data.get("value", "").strip()
    if field not in ("destination", "visit_reason") or not value:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_err_field_value_required"]}), 400

    db = get_db()
    uid = current_user.id if current_user.is_authenticated else None
    # A value that trips or places already use belongs to nobody in particular.
    creator = uid if current_user.is_admin or not tag_rights.in_use(db, field, value) else None
    db.execute(
        "INSERT OR IGNORE INTO preset_values (field, value, created_by) VALUES (?, ?, ?)",
        (field, value, creator),
    )
    # fetch the id of the (possibly already existing) entry, then visibility for the user
    row = db.execute("SELECT id FROM preset_values WHERE field = ? AND value = ?", (field, value)).fetchone()
    if row and uid is not None:
        db.execute("INSERT OR IGNORE INTO preset_value_visibility (value_id, user_id) VALUES (?, ?)",
                   (row["id"], uid))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/rename", methods=["POST"])
def admin_rename():
    """Rename a value in all trips. FIXES 15.6: @login_required — everyone may
    rename their own tags, admins all of them."""
    data = request.get_json()
    field = data.get("field")
    old_name = data.get("old_name", "").strip()
    new_name = data.get("new_name", "").strip()

    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if field not in ("purpose", "destination", "visit_reason"):
        return jsonify({"error": _t["admin_err_invalid_field"]}), 400
    if not old_name or not new_name:
        return jsonify({"error": _t["admin_err_name_not_empty"]}), 400

    db = get_db()
    refusal = tag_rights.refusal(db, current_user, field, old_name)
    if refusal:
        db.close()
        return jsonify({"error": _t[refusal]}), 403
    # purpose_visibility has an FK on purpose_meta.name without ON UPDATE
    # CASCADE — defer FK checks for this transaction so parent + child can be
    # renamed consistently (otherwise an FK error on rename).
    db.execute("PRAGMA defer_foreign_keys = ON")
    cur = db.execute(
        f"UPDATE trips SET {field} = ? WHERE {field} = ?",
        (new_name, old_name)
    )
    # Also update related tables
    if field == "destination":
        db.execute("UPDATE locations SET name = ? WHERE name = ?", (new_name, old_name))
        db.execute("UPDATE locations SET default_destination = ? WHERE default_destination = ?", (new_name, old_name))
    elif field == "purpose":
        db.execute("UPDATE purpose_meta SET name = ? WHERE name = ?", (new_name, old_name))
        db.execute("UPDATE purpose_visibility SET name = ? WHERE name = ?", (new_name, old_name))
        db.execute("UPDATE route_rules SET purpose = ? WHERE purpose = ?", (new_name, old_name))
        db.execute("UPDATE locations SET default_purpose = ? WHERE default_purpose = ?", (new_name, old_name))
        purpose_groups_follow(db, old_name, new_name, rename=True)
    elif field == "visit_reason":
        db.execute("UPDATE locations SET default_reason = ? WHERE default_reason = ?", (new_name, old_name))
    if field in ("destination", "visit_reason"):
        db.execute("UPDATE preset_values SET value = ? WHERE field = ? AND value = ?",
                    (new_name, field, old_name))
    db.commit()
    count = cur.rowcount
    db.close()
    return jsonify({"ok": True, "updated": count})


@admin_bp.route("/api/admin/merge", methods=["POST"])
def admin_merge():
    """Merge two values (source → target). FIXES 15.6: @login_required — the
    SOURCE value gets deleted, so check ownership of it (admins all)."""
    data = request.get_json()
    field = data.get("field")
    source = data.get("source", "").strip()
    target = data.get("target", "").strip()

    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if field not in ("purpose", "destination", "visit_reason"):
        return jsonify({"error": _t["admin_err_invalid_field"]}), 400
    if not source or not target:
        return jsonify({"error": _t["admin_err_both_names_required"]}), 400

    db = get_db()
    refusal = tag_rights.refusal(db, current_user, field, source)
    if refusal:
        db.close()
        return jsonify({"error": _t[refusal]}), 403
    cur = db.execute(
        f"UPDATE trips SET {field} = ? WHERE {field} = ?",
        (target, source)
    )
    if field == "destination":
        db.execute("DELETE FROM locations WHERE alias_of IN (SELECT id FROM locations WHERE name = ?)", (source,))
        db.execute("DELETE FROM locations WHERE name = ?", (source,))
        db.execute("UPDATE locations SET default_destination = ? WHERE default_destination = ?", (target, source))
    elif field == "purpose":
        db.execute("DELETE FROM purpose_meta WHERE name = ?", (source,))
        db.execute("UPDATE route_rules SET purpose = ? WHERE purpose = ?", (target, source))
        db.execute("UPDATE locations SET default_purpose = ? WHERE default_purpose = ?", (target, source))
        purpose_groups_follow(db, source, target)
    elif field == "visit_reason":
        db.execute("UPDATE locations SET default_reason = ? WHERE default_reason = ?", (target, source))
    if field in ("destination", "visit_reason"):
        db.execute("DELETE FROM preset_values WHERE field = ? AND value = ?", (field, source))
    db.commit()
    count = cur.rowcount
    db.close()
    return jsonify({"ok": True, "merged": count})


@admin_bp.route("/api/admin/delete-value", methods=["POST"])
def admin_delete_value():
    """Delete a value from all trips (set to empty). FIXES 15.6: @login_required —
    everyone may delete their own tags, admins all of them."""
    data = request.get_json()
    field = data.get("field")
    name = data.get("name", "").strip()
    confirm = data.get("confirm", "").strip()

    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if field not in ("purpose", "destination", "visit_reason"):
        return jsonify({"error": _t["admin_err_invalid_field"]}), 400
    if not name:
        return jsonify({"error": _t["admin_js_name_required_short"]}), 400
    if confirm != name:
        return jsonify({"error": _t["admin_err_confirm_mismatch"]}), 400

    db = get_db()
    refusal = tag_rights.refusal(db, current_user, field, name)
    if refusal:
        db.close()
        return jsonify({"error": _t[refusal]}), 403
    cur = db.execute(
        f"UPDATE trips SET {field} = '' WHERE {field} = ?",
        (name,)
    )
    if field == "destination":
        db.execute("DELETE FROM locations WHERE alias_of IN (SELECT id FROM locations WHERE name = ?)", (name,))
        db.execute("DELETE FROM locations WHERE name = ?", (name,))
        # Geofences that only pointed at this destination lose the link, not their shape.
        db.execute("UPDATE locations SET default_destination = NULL WHERE default_destination = ?", (name,))
    elif field == "purpose":
        db.execute("DELETE FROM purpose_meta WHERE name = ?", (name,))
        purpose_groups_follow(db, name)
    if field in ("destination", "visit_reason"):
        db.execute("DELETE FROM preset_values WHERE field = ? AND value = ?", (field, name))
    db.commit()
    count = cur.rowcount
    db.close()
    return jsonify({"ok": True, "cleared": count})


@admin_bp.route("/api/admin/gaps")
@admin_required
def admin_gaps():
    plate = request.args.get("vehicle", "").strip()
    if not plate:
        v = active_vehicle()
        plate = v["plate"] if v else ""
    if not plate:
        return jsonify({"vehicle": "", "gaps": []})
    min_km = number(request.args.get("min_km") or 2)
    date_from = day(request.args.get("from"))
    date_to = day(request.args.get("to"))
    db = get_db()
    gaps = _find_odo_gaps(db, plate, min_km=min_km, date_from=date_from, date_to=date_to)
    db.close()
    return jsonify({"vehicle": plate, "gaps": gaps,
                    "min_km": min_km, "from": date_from, "to": date_to})


@admin_bp.route("/api/admin/gaps", methods=["POST"])
@admin_required
def admin_gaps_save():
    """Fill a telemetry gap with trips entered by hand, and optionally correct
    the trip before and after it (gap editor table).

    Payload: vehicle, from_km/to_km, start_time/end_time (fallback window for
    splits without own times), splits[] (km, purpose, destination,
    visit_reason, note, start_time, end_time, soc_start, soc_end, gps),
    replace_trip_ids (previous fill of this gap), and optionally
      prev: {id, end_time, odo_end, soc_end, gps}
      next: {id, start_time, odo_start, soc_start, gps}
    With prev/next the gap runs from prev.odo_end to next.odo_start; the
    splits must add up to exactly that. The next trip then counts its km from
    its own odo_start — the gap km are in the splits, never twice.
    """
    data = request.get_json() or {}
    _t = _translations.get(get_language(), _translations["DE"])
    plate = (data.get("vehicle") or "").strip()
    splits = data.get("splits") or []
    charges = data.get("charges") or []
    for rows in (splits, charges):
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise BadValue("gap rows")
    if not plate:
        return jsonify({"error": "vehicle required"}), 400
    if not splits or len(splits) > GAP_MAX_SPLITS:
        return jsonify({"error": _t["admin_gaps_err_splits"].replace("{0}", str(GAP_MAX_SPLITS))}), 400

    db = get_db()
    try:
        v = db.execute("SELECT device FROM vehicles WHERE plate = ?", (plate,)).fetchone()
        if not v or not v["device"]:
            return jsonify({"error": "vehicle not found"}), 404
        device = v["device"]

        def _num(val):
            if val in (None, ""):
                return None
            return number(str(val).replace(",", "."))

        def _neighbour(key):
            spec = data.get(key)
            if spec is not None and not isinstance(spec, dict):
                raise BadValue(key)
            if not spec or spec.get("id") in (None, ""):
                return None, None
            row = db.execute("SELECT * FROM trips WHERE id = ? AND device = ? AND is_manual = 0",
                             (integer(spec["id"]), device)).fetchone()
            if not row:
                raise ValueError(_t["admin_gaps_err_neighbour"])
            return spec, dict(row)

        def _gps(val, label):
            if val in (None, ""):
                return None
            pt = trip_check.parse_gps(val)
            if pt is None:
                raise ValueError(_t["admin_gaps_err_gps"].replace("{0}", label))
            return pt

        try:
            prev_spec, prev = _neighbour("prev")
            next_spec, nxt = _neighbour("next")
            prev_odo_end = _num(prev_spec.get("odo_end")) if prev_spec else None
            next_odo_start = _num(next_spec.get("odo_start")) if next_spec else None
            # Gap bounds: the (corrected) odometers of the neighbour trips;
            # without a neighbour the request's from_km/to_km.
            if prev_odo_end is None and prev:
                prev_odo_end = prev["odo_end"]
            if next_odo_start is None and nxt:
                next_odo_start = nxt["odo_start"]
            from_km = prev_odo_end if prev_odo_end is not None else _num(data.get("from_km"))
            to_km = next_odo_start if next_odo_start is not None else _num(data.get("to_km"))
            prev_gps = _gps(prev_spec.get("gps"), _t["admin_gaps_prev_trip"]) if prev_spec else None
            next_gps = _gps(next_spec.get("gps"), _t["admin_gaps_next_trip"]) if next_spec else None
            rows = []
            for i, sp in enumerate(splits, 1):
                km = _num(sp.get("km")) or 0.0
                if km <= 0:
                    continue
                st = _norm_ts(sp.get("start_time") or data.get("start_time"))
                en = _norm_ts(sp.get("end_time") or data.get("end_time"))
                if not st or not en:
                    raise ValueError(_t["admin_gaps_err_time"].replace("{0}", str(i)))
                rows.append({"km": km, "start_time": st, "end_time": en,
                             "soc_start": _num(sp.get("soc_start")), "soc_end": _num(sp.get("soc_end")),
                             "gps": _gps(sp.get("gps"), f"{_t['admin_gaps_split']} {i}"),
                             "purpose": (sp.get("purpose") or "").strip(),
                             "destination": (sp.get("destination") or "").strip(),
                             "visit_reason": (sp.get("visit_reason") or "").strip(),
                             "note": (sp.get("note") or "").strip() or None})
            # Charges in the gap (odometer / SoC corrected in the table). Found
            # by vehicle + start time: a rebuild of the charge log (every new
            # wallbox reading) gives sessions new ids, so the id the editor
            # loaded may be gone by the time it saves.
            charge_updates = []
            for c in charges:
                start = checked_timestamp(c["start_time"]) if c.get("start_time") not in (None, "") else None
                sid = integer(c["id"]) if c.get("id") not in (None, "") else None
                row = _charge_in_gap(db, plate, start, sid)
                if row is None:
                    raise ValueError(_t["admin_gaps_err_charge"].replace("{0}", str(c.get("start_time") or c.get("id"))))
                sets = {f: _num(c[f]) for f in ("odometer", "soc_start", "soc_end") if f in c}
                if sets:
                    if charge_guard.locked(db, row["start_time"]):
                        return jsonify({"error": _t["charges_merge_billed"], "frozen": True,
                                        "blocked": True, "billed_floor": charge_guard.floor(db)}), 409
                    charge_updates.append((row, sets))
        except (TypeError, ValueError) as e:
            return jsonify({"error": str(e) or "invalid input"}), 400

        if from_km is None or to_km is None or to_km <= from_km:
            return jsonify({"error": _t["admin_gaps_err_range"]}), 400
        total_km = round(to_km - from_km, 1)
        sum_km = round(sum(r["km"] for r in rows), 1)
        if abs(sum_km - total_km) > 0.1:
            return jsonify({"error": _t["admin_gaps_err_sum"].replace("{0}", f"{sum_km:g}")
                            .replace("{1}", f"{total_km:g}")}), 400

        def _energy(soc_s, soc_e, dist, at):
            if soc_s is None or soc_e is None or soc_s <= soc_e:
                return None, None
            cap = get_bat_kwh(db, device, at_time=at)
            energy = round((soc_s - soc_e) / 100.0 * cap, 2)
            cons = fm.trip_consumption(energy, dist)
            return energy, cons

        def _lock(row, side):
            locked = {f for f in (row.get("manual_fields") or "").split(",") if f}
            locked.add(side)
            return ",".join(sorted(locked))

        # ── Trip before the gap: its end side ──
        if prev:
            end_time = _norm_ts(prev_spec.get("end_time")) or prev["end_time"]
            odo_end = prev_odo_end if prev_odo_end is not None else prev["odo_end"]
            soc_end = _num(prev_spec.get("soc_end")) if prev_spec.get("soc_end") not in (None, "") else prev["soc_end"]
            lat, lon = prev_gps if prev_gps else (prev["end_lat"], prev["end_lon"])
            changed = (end_time != prev["end_time"] or odo_end != prev["odo_end"]
                       or soc_end != prev["soc_end"] or (lat, lon) != (prev["end_lat"], prev["end_lon"]))
            if changed:
                dist = prev["distance_km"]
                if dist is not None and odo_end is not None and prev["odo_end"] is not None:
                    dist = round(dist + (odo_end - prev["odo_end"]), 1)
                energy, cons = prev["energy_kwh"], None
                if soc_end != prev["soc_end"]:
                    energy, cons = _energy(prev["soc_start"], soc_end, dist, prev["start_time"])
                else:
                    cons = fm.trip_consumption(energy, dist)
                moved = (lat, lon) != (prev["end_lat"], prev["end_lon"])
                db.execute(
                    f"""UPDATE trips SET end_time = ?, odo_end = ?, soc_end = ?, end_lat = ?,
                           end_lon = ?, distance_km = ?, energy_kwh = ?, consumption = ?,
                           manual_fields = ?{", end_address = NULL, end_geo_lat = NULL, end_geo_lon = NULL" if moved else ""}
                        WHERE id = ?""",
                    (end_time, odo_end, soc_end, lat, lon, dist, energy, cons,
                     _lock(prev, "end"), prev["id"]))
            prev_pos = (lat, lon)
        else:
            prev_pos = (None, None)

        # ── Trip after the gap: its start side; km from its OWN odo_start ──
        if nxt:
            start_time = _norm_ts(next_spec.get("start_time")) or nxt["start_time"]
            odo_start = next_odo_start if next_odo_start is not None else nxt["odo_start"]
            soc_start = _num(next_spec.get("soc_start")) if next_spec.get("soc_start") not in (None, "") else nxt["soc_start"]
            lat, lon = next_gps if next_gps else (nxt["start_lat"], nxt["start_lon"])
            dist = nxt["distance_km"]
            if odo_start is not None and nxt["odo_end"] is not None:
                dist = round(nxt["odo_end"] - odo_start, 1)
            changed = (start_time != nxt["start_time"] or odo_start != nxt["odo_start"]
                       or soc_start != nxt["soc_start"] or dist != nxt["distance_km"]
                       or (lat, lon) != (nxt["start_lat"], nxt["start_lon"]))
            if changed:
                energy, cons = nxt["energy_kwh"], None
                if soc_start != nxt["soc_start"]:
                    energy, cons = _energy(soc_start, nxt["soc_end"], dist, start_time)
                else:
                    cons = fm.trip_consumption(energy, dist)
                moved = (lat, lon) != (nxt["start_lat"], nxt["start_lon"])
                db.execute(
                    f"""UPDATE trips SET start_time = ?, odo_start = ?, soc_start = ?, start_lat = ?,
                           start_lon = ?, distance_km = ?, energy_kwh = ?, consumption = ?,
                           manual_fields = ?{", start_address = NULL, start_geo_lat = NULL, start_geo_lon = NULL" if moved else ""}
                        WHERE id = ?""",
                    (start_time, odo_start, soc_start, lat, lon, dist, energy, cons,
                     _lock(nxt, "start"), nxt["id"]))
            next_pos = (lat, lon)
        else:
            next_pos = (None, None)

        # Charges: corrected values are marked manual, so rebuilds keep them.
        for row, sets in charge_updates:
            manual = {f for f in (row["manual_fields"] or "").split(",") if f}
            for f, val in sets.items():
                manual.add(f) if val is not None else manual.discard(f)
            cols = ", ".join(f"{f} = ?" for f in sets)
            db.execute(f"UPDATE charge_sessions SET {cols}, manual_fields = ? WHERE id = ?",
                       (*sets.values(), ",".join(sorted(manual)) or None, row["id"]))

        # Re-assigning a gap: delete the previous fill first so save is
        # idempotent (no leftover splits, no double-counting).
        replace_ids = [int(i) for i in (data.get("replace_trip_ids") or []) if str(i).isdigit()]
        if replace_ids:
            placeholders = ",".join("?" for _ in replace_ids)
            db.execute(
                f"DELETE FROM trips WHERE device = ? AND is_manual = 1 AND id IN ({placeholders})",
                (device, *replace_ids))

        # Each filled trip starts where the one before ended (first: the end of
        # the trip before the gap, last one without a point: the start of the
        # trip after); the odometer runs on from from_km.
        running = from_km
        pos = prev_pos
        for i, r in enumerate(rows):
            odo_start, odo_end = round(running, 1), round(running + r["km"], 1)
            running = odo_end
            end_pos = r["gps"] or (next_pos if i == len(rows) - 1 else (None, None))
            energy, cons = _energy(r["soc_start"], r["soc_end"], r["km"], r["start_time"])
            db.execute(
                """INSERT INTO trips
                   (device, start_time, end_time, distance_km, odo_start, odo_end,
                    soc_start, soc_end, energy_kwh, consumption,
                    start_lat, start_lon, end_lat, end_lon,
                    purpose, destination, visit_reason, note, is_manual, manual_fields)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'end,start')""",
                (device, r["start_time"], r["end_time"], round(r["km"], 1), odo_start, odo_end,
                 r["soc_start"], r["soc_end"], energy, cons,
                 pos[0], pos[1], end_pos[0], end_pos[1],
                 r["purpose"], r["destination"], r["visit_reason"], r["note"]))
            pos = end_pos
        db.commit()
        # A journey covering these days takes the manual trips in right away.
        sync_journey_trips(db, device=device)
        return jsonify({"ok": True, "splits_saved": len(rows), "charges_saved": len(charge_updates)})
    finally:
        db.close()


def _charge_in_gap(db, plate, start_time, session_id):
    """The charge session the gap editor showed: same vehicle and start time,
    else the nearest start within 30 min (a rebuild may trim the start),
    else the id it was loaded with."""
    if start_time:
        row = db.execute("SELECT * FROM charge_sessions WHERE vehicle_plate = ? AND start_time = ?",
                         (plate, start_time)).fetchone()
        if row:
            return row
        row = db.execute(
            """SELECT * FROM charge_sessions WHERE vehicle_plate = ?
               AND ABS(julianday(start_time) - julianday(?)) * 1440 <= 30
               ORDER BY ABS(julianday(start_time) - julianday(?)) LIMIT 1""",
            (plate, start_time, start_time)).fetchone()
        if row:
            return row
    if session_id:
        return db.execute("SELECT * FROM charge_sessions WHERE id = ? AND vehicle_plate = ?",
                          (session_id, plate)).fetchone()
    return None


# Up to this many trips can fill one gap.
GAP_MAX_SPLITS = 10


def _norm_ts(value):
    """'2026-10-01T08:00' / '2026-10-01 08:00:00' → '2026-10-01T08:00:00'."""
    if not value:
        return None
    s = str(value).strip().replace(" ", "T")[:19]
    if len(s) == 16:
        s += ":00"
    try:
        datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return s


@admin_bp.route("/api/admin/teslamate/info")
@admin_required
def admin_teslamate_info():
    """Connection-test + summary stats. Read-only, never writes anywhere."""
    if not teslamate_import.is_configured():
        return jsonify({"ok": False, "configured": False,
                        "error": "TESLAMATE_PG_URL not set"}), 200
    info = teslamate_import.fetch_info()
    info["configured"] = True
    return jsonify(info)


@admin_bp.route("/api/admin/teslamate/day-compare", methods=["POST"])
@admin_required
def admin_teslamate_day_compare():
    """Side-by-side spot-check for a single (car_id, date) — first 25 + last
    25 samples from each side. Read-only, never writes.
    """
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    try:
        car_id = integer(data.get("car_id"), 1)
    except (TypeError, ValueError):
        return jsonify({"error": "car_id required"}), 400
    plate = data.get("plate")
    plate = plate.strip() if isinstance(plate, str) else ""
    date = day(data.get("date"))
    if not date or not plate:
        return jsonify({"error": "date + plate required"}), 400

    db = get_db()
    vrow = db.execute("SELECT device FROM vehicles WHERE plate = ?", (plate,)).fetchone()
    device = vrow["device"] if vrow else None
    db.close()

    try:
        tm_samples = teslamate_import.sample_positions_for_day(car_id, date, per_side=25)
    except Exception as e:
        log.exception("teslamate day-compare TM fetch failed: %s", e)
        return jsonify({"error": str(e)}), 500

    # IDMate side: pull first 25 + last 25 samples from InfluxDB for the day
    idm_samples = []
    if device:
        client = detector.get_influx()
        if client is not None:
            try:
                # Local (Europe/Berlin) day window, DST-correct: derive the
                # actual UTC offset for THIS day from zoneinfo instead of a
                # hardcoded +02:00 (wrong in winter / on DST-switch days). Stop
                # is the next local midnight (exclusive), matching the local-day
                # window used by the TM import + dedup.
                _start_local = datetime.fromisoformat(date + "T00:00:00").replace(tzinfo=detector.LOCAL_TZ)
                _stop_local = _start_local + timedelta(days=1)
                start_iso = _start_local.isoformat()
                stop_iso = _stop_local.isoformat()
                # First 25 ascending
                flux_first = (
                    f'from(bucket: "{config.INFLUX_BUCKET}")\n'
                    f'  |> range(start: {start_iso}, stop: {stop_iso})\n'
                    f'  |> filter(fn: (r) => r._measurement == "v" and r.d == {flux_str(device)})\n'
                    f'  |> filter(fn: (r) => r._field == "la" or r._field == "lo" or r._field == "s" or r._field == "v" or r._field == "p" or r._field == "od" or r._field == "et")\n'
                    f'  |> pivot(rowKey:["_time"], columnKey:["_field"], valueColumn:"_value")\n'
                    f'  |> sort(columns:["_time"], desc:false)\n'
                    f'  |> limit(n: 25)\n'
                )
                flux_last = flux_first.replace("desc:false", "desc:true")
                rows = []
                for fq in (flux_first, flux_last):
                    for tbl in client.query_api().query(fq, org=config.INFLUX_ORG):
                        for rec in tbl.records:
                            t = rec.get_time().astimezone(detector.LOCAL_TZ)
                            rows.append({
                                "date": t.strftime("%Y-%m-%d %H:%M:%S"),
                                "latitude": rec.values.get("la"),
                                "longitude": rec.values.get("lo"),
                                "battery_level": rec.values.get("s"),
                                "speed": rec.values.get("v"),
                                "power": rec.values.get("p"),
                                "odometer": rec.values.get("od"),
                                "outside_temp": rec.values.get("et"),
                            })
                # De-dup + sort
                seen = set()
                for r in rows:
                    if r["date"] in seen:
                        continue
                    seen.add(r["date"])
                    idm_samples.append(r)
                idm_samples.sort(key=lambda r: r["date"])
            except Exception as e:
                log.warning("Influx day-compare failed: %s", e)
            finally:
                client.close()

    # Plausibility checks: no unsafe imports without a sanity pass
    def _check(side_name, rows, ranges):
        issues = []
        stats = {}
        for field, (lo, hi) in ranges.items():
            vals = []
            for r in rows:
                v = r.get(field)
                if v is None:
                    continue
                if not isinstance(v, (int, float)):
                    issues.append({
                        "field": field, "kind": "type",
                        "got": type(v).__name__, "example": str(v)[:32],
                    })
                    continue
                vals.append(v)
                if v < lo or v > hi:
                    issues.append({
                        "field": field, "kind": "range",
                        "value": v, "expected": [lo, hi],
                    })
            if vals:
                stats[field] = {"min": min(vals), "max": max(vals), "n": len(vals)}
            else:
                stats[field] = {"min": None, "max": None, "n": 0}
        return {"side": side_name, "ok": not issues, "issues": issues[:10],
                "issue_count": len(issues), "stats": stats}

    # Range-check bounds: deliberately set wide so journeys across all of
    # Europe don't show up as outliers — Crete to North Cape, Iceland to the
    # Caucasus. The goal is only "is it still geographically sensible" and "is
    # it a numeric type".
    tm_ranges = {
        "latitude":      (30.0, 72.0),
        "longitude":     (-30.0, 45.0),
        "battery_level": (0, 100),
        "speed":         (0, 300),
        "power":         (-600.0, 600.0),
        "odometer":      (0, 9_999_999),
    }
    idm_ranges = {
        "latitude":      (30.0, 72.0),
        "longitude":     (-30.0, 45.0),
        "battery_level": (0, 100),
        "speed":         (0, 300),
        "power":         (-600.0, 600.0),
        "odometer":      (0, 9_999_999),
    }
    checks = {
        "tm": _check("tm", tm_samples, tm_ranges),
        "idmate": _check("idmate", idm_samples, idm_ranges),
    }
    return jsonify({"date": date, "plate": plate, "device": device,
                    "car_id": car_id,
                    "tm": tm_samples, "idmate": idm_samples,
                    "checks": checks})


@admin_bp.route("/api/admin/teslamate/positions-preview", methods=["POST"])
@admin_required
def admin_teslamate_positions_preview():
    """Per-day position counts from TeslaMate vs. InfluxDB for the same
    device mapping. Read-only — no filter is applied yet, just raw counts
    so the user sees the order of magnitude before kicking off an import.
    """
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    car_map_raw = data.get("car_mapping") or {}
    car_map = {}
    for k, v in car_map_raw.items():
        if v:
            try:
                car_map[int(k)] = v
            except (TypeError, ValueError):
                log.debug("car_mapping: non-integer car id %r — entry skipped", k)
                continue
    if not car_map:
        return jsonify({"days": [], "summary": {}, "error": "no car mapping"}), 200

    date_from = day(data.get("from"))
    date_to = day(data.get("to"))

    db = get_db()
    plate_device = {}
    for plate in set(car_map.values()):
        row = db.execute(
            "SELECT device FROM vehicles WHERE plate = ?", (plate,)
        ).fetchone()
        plate_device[plate] = row["device"] if row else None
    db.close()

    car_ids = list(car_map.keys())
    try:
        tm_rows = teslamate_import.count_positions_per_day(
            car_ids, date_from, date_to
        )
    except Exception as e:
        log.exception("teslamate positions-preview TM count failed: %s", e)
        return jsonify({"error": str(e)}), 500

    # InfluxDB counts per (device, day) for the matching range
    influx_by_day = {}  # (device, 'YYYY-MM-DD') -> count
    devices = tuple(d for d in set(plate_device.values()) if d)
    if devices:
        client = detector.get_influx()
        if client is not None:
            try:
                # Use widest date range from tm_rows if no explicit range
                if not date_from and tm_rows:
                    date_from = tm_rows[0]["date"]
                if not date_to and tm_rows:
                    date_to = tm_rows[-1]["date"]
                start_iso = (date_from or "1970-01-01") + "T00:00:00Z"
                stop_iso = (date_to or "2099-12-31") + "T23:59:59Z"
                for device in devices:
                    flux = (
                        f'from(bucket: "{config.INFLUX_BUCKET}")\n'
                        f'  |> range(start: {start_iso}, stop: {stop_iso})\n'
                        f'  |> filter(fn: (r) => r._measurement == "v" and r.d == {flux_str(device)} and r._field == "la")\n'
                        f'  |> aggregateWindow(every: 1d, fn: count, createEmpty: false)\n'
                    )
                    for table in client.query_api().query(flux, org=config.INFLUX_ORG):
                        for rec in table.records:
                            day = rec.get_time().date().isoformat()
                            influx_by_day[(device, day)] = int(rec.get_value() or 0)
            except Exception as e:
                log.warning("Influx count_per_day failed: %s", e)
            finally:
                client.close()

    # Merge: one row per day with TM count, IDMate count, estimated-new
    out = []
    tm_total = 0
    idm_total = 0
    new_estimate_total = 0
    for r in tm_rows:
        plate = car_map.get(r["car_id"])
        device = plate_device.get(plate)
        idm_n = influx_by_day.get((device, r["date"]), 0) if device else 0
        # Density cap: max 4320 samples/day (1 every 20s over 24h)
        density_capped = min(r["count"], 86400 // 20)
        # Estimate "new": density_capped minus what IDMate has already (clamp >= 0)
        est_new = max(0, density_capped - idm_n)
        tm_total += r["count"]
        idm_total += idm_n
        new_estimate_total += est_new
        out.append({
            "date": r["date"],
            "car_id": r["car_id"],
            "plate": plate,
            "device": device,
            "tm_count": r["count"],
            "idmate_count": idm_n,
            "est_new": est_new,
        })
    # Overlap is capped at 100% — same semantic as in the per-row UI.
    capped_overlap = min(idm_total, tm_total)
    summary = {
        "tm_total": tm_total,
        "idmate_total": idm_total,
        "est_new_total": new_estimate_total,
        "days": len(out),
        "overlap_pct": round((capped_overlap / tm_total * 100) if tm_total else 0, 1),
    }
    return jsonify({"days": out, "summary": summary})


@admin_bp.route("/api/admin/teslamate/import/start", methods=["POST"])
@admin_required
def admin_teslamate_import_start():
    """Kick off a background import job. Body: car_id, plate, from, to."""
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    try:
        car_id = integer(data.get("car_id"), 1)
    except (TypeError, ValueError):
        return jsonify({"error": "car_id required"}), 400
    plate = data.get("plate")
    plate = plate.strip() if isinstance(plate, str) else ""
    if not plate:
        return jsonify({"error": "plate required"}), 400
    db = get_db()
    row = db.execute("SELECT device FROM vehicles WHERE plate = ?", (plate,)).fetchone()
    db.close()
    device = row["device"] if row and row["device"] else config.INFLUX_DEVICE
    date_from = day(data.get("from"))
    date_to = day(data.get("to"))
    if not date_from or not date_to:
        return jsonify({"error": "from + to required"}), 400
    geo.extend_backfill_window()
    res = import_job.start(car_id, date_from, date_to, device)
    code = 200 if res.get("ok") else 409
    return jsonify(res), code


@admin_bp.route("/api/admin/teslamate/import/pause", methods=["POST"])
@admin_required
def admin_teslamate_import_pause():
    return jsonify(import_job.pause())


@admin_bp.route("/api/admin/teslamate/import/resume", methods=["POST"])
@admin_required
def admin_teslamate_import_resume():
    geo.extend_backfill_window()
    return jsonify(import_job.resume())


@admin_bp.route("/api/admin/teslamate/import/stop", methods=["POST"])
@admin_required
def admin_teslamate_import_stop():
    return jsonify(import_job.stop())


@admin_bp.route("/api/admin/teslamate/import/status")
@admin_required
def admin_teslamate_import_status():
    return jsonify(import_job.get_status())


@admin_bp.route("/api/admin/teslamate/charges-preview", methods=["POST"])
@admin_required
def admin_teslamate_charges_preview():
    """Per-day counts of TM charging_processes vs. IDMate charge_sessions
    for the same car mapping. Used so the user can spot ranges that are
    already mostly covered before starting an import."""
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    car_map_raw = data.get("car_mapping") or {}
    car_map = {}
    for k, v in car_map_raw.items():
        if v:
            try:
                car_map[int(k)] = v
            except (TypeError, ValueError):
                log.debug("car_mapping: non-integer car id %r — entry skipped", k)
                continue
    if not car_map:
        return jsonify({"days": [], "summary": {}, "error": "no car mapping"}), 200

    date_from = day(data.get("from"))
    date_to = day(data.get("to"))

    car_ids = list(car_map.keys())
    try:
        tm_rows = teslamate_import.count_charges_per_day(car_ids, date_from, date_to)
    except Exception as e:
        log.exception("teslamate charges-preview TM count failed: %s", e)
        return jsonify({"error": str(e)}), 500

    # IDMate counts per (plate, day) — match by date(start_time) on charge_sessions
    plates = set(car_map.values())
    idm_by_day = {}  # (plate, 'YYYY-MM-DD') -> count
    if plates and tm_rows:
        db = get_db()
        placeholders = ",".join(["?"] * len(plates))
        rows = db.execute(
            f"""SELECT vehicle_plate AS plate,
                       date(start_time) AS day,
                       COUNT(*) AS n
                FROM charge_sessions
                WHERE vehicle_plate IN ({placeholders})
                  AND date(start_time) BETWEEN ? AND ?
                GROUP BY vehicle_plate, day""",
            (*plates,
             date_from or tm_rows[0]["date"],
             date_to or tm_rows[-1]["date"]),
        ).fetchall()
        db.close()
        for r in rows:
            idm_by_day[(r["plate"], r["day"])] = int(r["n"])

    out = []
    tm_total = idm_total = est_new_total = 0
    for r in tm_rows:
        plate = car_map.get(r["car_id"])
        idm_n = idm_by_day.get((plate, r["date"]), 0)
        est_new = max(0, r["count"] - idm_n)
        tm_total += r["count"]
        idm_total += idm_n
        est_new_total += est_new
        out.append({
            "date": r["date"], "car_id": r["car_id"], "plate": plate,
            "tm_count": r["count"], "idmate_count": idm_n, "est_new": est_new,
        })
    capped = min(idm_total, tm_total)
    summary = {
        "tm_total": tm_total,
        "idmate_total": idm_total,
        "est_new_total": est_new_total,
        "days": len(out),
        "overlap_pct": round((capped / tm_total * 100) if tm_total else 0, 1),
    }
    return jsonify({"days": out, "summary": summary})


@admin_bp.route("/api/admin/teslamate/charges-list", methods=["POST"])
@admin_required
def admin_teslamate_charges_list():
    """Return every TM charging_process in the range plus a per-row flag
    indicating whether IDMate already has a matching session (same rule as
    the import job). Used by the UI for the side-by-side preview."""
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    try:
        car_id = integer(data.get("car_id"), 1)
    except (TypeError, ValueError):
        return jsonify({"error": "car_id required"}), 400
    plate = data.get("plate")
    plate = plate.strip() if isinstance(plate, str) else ""
    if not plate:
        return jsonify({"error": "plate required"}), 400
    date_from = day(data.get("from"))
    date_to = day(data.get("to"))
    try:
        items = teslamate_import.fetch_charges_list(car_id, date_from, date_to)
    except Exception as e:
        log.exception("teslamate charges-list failed: %s", e)
        return jsonify({"error": str(e)}), 500

    db = get_db()
    out = []
    for it in items:
        dup_id = import_job.find_duplicate_charge(db, plate, it.get("start_time"), it.get("end_time"))
        out.append({**it, "duplicate_of": dup_id, "blocked": charge_guard.locked(db, it.get("start_time"))})
    db.close()
    return jsonify({"items": out, "count": len(out)})


@admin_bp.route("/api/admin/teslamate/charges-import/start", methods=["POST"])
@admin_required
def admin_teslamate_charges_import_start():
    if not teslamate_import.is_configured():
        return jsonify({"error": "TESLAMATE_PG_URL not set"}), 400
    data = request.get_json() or {}
    try:
        car_id = integer(data.get("car_id"), 1)
    except (TypeError, ValueError):
        return jsonify({"error": "car_id required"}), 400
    plate = data.get("plate")
    plate = plate.strip() if isinstance(plate, str) else ""
    date_from = day(data.get("from"))
    date_to = day(data.get("to"))
    if not plate or not date_from or not date_to:
        return jsonify({"error": "plate + from + to required"}), 400
    db = get_db()
    if charge_guard.locked(db, date_from, date_to):
        return charge_guard.conflict(db)
    db.close()
    res = import_job.start_charges(car_id, date_from, date_to, plate)
    return jsonify(res), (200 if res.get("ok") else 409)


@admin_bp.route("/api/admin/teslamate/charges-import/pause", methods=["POST"])
@admin_required
def admin_teslamate_charges_import_pause():
    return jsonify(import_job.pause_charges())


@admin_bp.route("/api/admin/teslamate/charges-import/resume", methods=["POST"])
@admin_required
def admin_teslamate_charges_import_resume():
    return jsonify(import_job.resume_charges())


@admin_bp.route("/api/admin/teslamate/charges-import/stop", methods=["POST"])
@admin_required
def admin_teslamate_charges_import_stop():
    return jsonify(import_job.stop_charges())


@admin_bp.route("/api/admin/teslamate/charges-by-plate")
@admin_required
def admin_teslamate_charges_by_plate():
    """Diagnostic: per plate, how many charge_sessions are internal vs TM
    imports — so a mis-mapped import (TM rows under the wrong plate) is
    immediately visible."""
    db = get_db()
    rows = db.execute(
        """SELECT vehicle_plate AS plate,
                  SUM(CASE WHEN session_number LIKE 'TM-%' THEN 1 ELSE 0 END) AS tm,
                  SUM(CASE WHEN session_number LIKE 'TM-%' THEN 0 ELSE 1 END) AS internal
           FROM charge_sessions
           GROUP BY vehicle_plate
           ORDER BY vehicle_plate"""
    ).fetchall()
    db.close()
    return jsonify([{"plate": r["plate"], "tm": r["tm"], "internal": r["internal"]}
                    for r in rows])


@admin_bp.route("/api/admin/teslamate/charges-reassign", methods=["POST"])
@admin_required
def admin_teslamate_charges_reassign():
    """Move TM-imported charge_sessions (session_number LIKE 'TM-%') from one
    plate to another — fixes a mis-mapped import without re-importing."""
    data = request.get_json() or {}
    from_plate = (data.get("from_plate") or "").strip()
    to_plate = (data.get("to_plate") or "").strip()
    if not from_plate or not to_plate:
        return jsonify({"error": "from_plate + to_plate required"}), 400
    if from_plate == to_plate:
        return jsonify({"error": "from_plate == to_plate"}), 400
    db = get_db()
    boundary = charge_guard.floor(db)
    if boundary and db.execute("SELECT id FROM charge_sessions WHERE vehicle_plate=? AND session_number LIKE 'TM-%' "
                               "AND datetime(start_time)<datetime(?)", (from_plate, boundary)).fetchone():
        return charge_guard.conflict(db)
    cur = db.execute(
        "UPDATE charge_sessions SET vehicle_plate = ? "
        "WHERE vehicle_plate = ? AND session_number LIKE 'TM-%'",
        (to_plate, from_plate),
    )
    db.commit()
    moved = cur.rowcount
    db.close()
    _trend_cache.clear()  # estimates depend on plate assignment
    return jsonify({"ok": True, "moved": moved})


@admin_bp.route("/api/admin/teslamate/charges-import/status")
@admin_required
def admin_teslamate_charges_import_status():
    return jsonify(import_job.get_charges_status())


@admin_bp.route("/api/charges/delete-range", methods=["POST"])
@admin_required
def delete_charge_range():
    """Delete charge readings by ID range and rebuild sessions."""
    data = request.get_json()
    id_from = data.get("from")
    id_to = data.get("to")
    if id_from is None or id_to is None:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_err_from_to_required"]}), 400
    id_from, id_to = integer(id_from), integer(id_to)
    db = get_db()
    ids = db.execute("SELECT id FROM charge_readings WHERE id BETWEEN ? AND ?", (id_from, id_to))
    if charge_guard.readings_locked(db, (r[0] for r in ids)):
        return charge_guard.conflict(db)
    # Capture the affected time range before deleting, so the rebuild stays scoped.
    rng = db.execute(
        "SELECT MIN(timestamp) AS m FROM charge_readings WHERE id >= ? AND id <= ?",
        (id_from, id_to),
    ).fetchone()
    since = rng["m"] if rng else None
    cur = db.execute(
        "DELETE FROM charge_readings WHERE id >= ? AND id <= ?",
        (id_from, id_to),
    )
    deleted = cur.rowcount
    db.commit()
    if deleted:
        rebuild_charge_sessions(db, since=since)
    db.close()
    return jsonify({"ok": True, "deleted": deleted})


@admin_bp.route("/api/admin/scan-debug")
@debug_required
def admin_scan_debug():
    """Show what the detector would see — without saving."""
    device = request.args.get("device") or active_device()
    hours = integer(request.args.get("hours", 24), low=0)
    try:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
    except OverflowError:
        raise BadValue("hours") from None

    db = detector.get_db()

    # Whitelist device against vehicles table. The value lands unquoted in an
    # Influx-Flux predicate (via query_drive_data), so anything but a known
    # device opens a predicate-injection.
    valid_devices = {r["device"] for r in db.execute(
        "SELECT device FROM vehicles WHERE device IS NOT NULL AND device != ''"
    ).fetchall()}
    if device not in valid_devices:
        db.close()
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_err_unknown_device"]}), 400

    client = detector.get_influx()
    if not client:
        db.close()
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["err_influx_unreachable"]}), 503

    last_end = detector.last_trip_end(db, device)
    rows_raw = detector.query_drive_data(client, since, device)
    client.close()

    rows = detector.expand_rows(rows_raw) if rows_raw else []
    has_ig = any(r.get("ig") is not None for r in rows)

    from app import capacity_at
    trips = detector.detect_trips(rows, capacity_at(db, device), device=device) if rows else []
    db.close()

    return jsonify({
        "device": device,
        "since_used": since.isoformat(),
        "last_trip_end_in_db": str(last_end),
        "raw_rows_count": len(rows_raw),
        "expanded_rows_count": len(rows),
        "has_ig": has_ig,
        "trips_detected": len(trips),
        "trips": [
            {
                "start": t["start_time"],
                "end": t["end_time"],
                "distance_km": t.get("distance_km"),
                "soc": f"{t.get('soc_start')}→{t.get('soc_end')}",
            }
            for t in trips
        ],
        "first_row_time": str(rows[0].get("_time")) if rows else None,
        "last_row_time": str(rows[-1].get("_time")) if rows else None,
    })


@admin_bp.route("/api/admin/stats/stick-battery")
@admin_required
def stats_stick_battery():
    """ESP-stick battery (bd field) per device for last 48h."""
    client = detector.get_influx()
    if not client:
        return jsonify({"devices": []})
    try:
        query = f'''
        from(bucket: "{config.INFLUX_BUCKET}")
          |> range(start: -48h)
          |> filter(fn: (r) => r._measurement == "v" and r._field == "bd")
          |> aggregateWindow(every: 15m, fn: mean, createEmpty: false)
          |> sort(columns: ["_time"])
        '''
        tables = client.query_api().query(query, org=config.INFLUX_ORG)
        # Group by device tag
        by_device = {}
        for table in tables:
            for rec in table.records:
                dev = rec.values.get("d") or "unknown"
                t = rec.get_time()
                v = rec.get_value()
                if t is None or v is None:
                    continue
                ts_ms = int(t.timestamp() * 1000)
                by_device.setdefault(dev, []).append([ts_ms, round(v, 1)])
    finally:
        client.close()

    # Stable colors per device
    palette = ["#58a6ff", "#f85149", "#3fb950", "#d29922", "#bc8cff", "#f0883e"]
    devices = []
    for i, (dev, points) in enumerate(sorted(by_device.items())):
        devices.append({
            "name": dev,
            "color": palette[i % len(palette)],
            "data": points,
        })
    return jsonify({"devices": devices})


@admin_bp.route("/api/admin/stats/data-volume")
@admin_required
def stats_data_volume():
    """Hourly count of telemetry points per device (last 48h)."""
    client = detector.get_influx()
    if not client:
        return jsonify({"hours": [], "devices": []})
    try:
        # Use a single field (la) to count "rows" — multi-field points share a timestamp
        query = f'''
        from(bucket: "{config.INFLUX_BUCKET}")
          |> range(start: -48h)
          |> filter(fn: (r) => r._measurement == "v" and r._field == "la")
          |> aggregateWindow(every: 1h, fn: count, createEmpty: true)
        '''
        tables = client.query_api().query(query, org=config.INFLUX_ORG)
        # Build matrix: hour timestamp -> device -> count
        by_device = {}
        all_hours = set()
        for table in tables:
            for rec in table.records:
                dev = rec.values.get("d") or "unknown"
                t = rec.get_time()
                cnt = rec.get_value() or 0
                if t is None:
                    continue
                ts_ms = int(t.timestamp() * 1000)
                all_hours.add(ts_ms)
                by_device.setdefault(dev, {})[ts_ms] = cnt
    finally:
        client.close()

    hours = sorted(all_hours)
    palette = ["#58a6ff", "#f85149", "#3fb950", "#d29922", "#bc8cff", "#f0883e"]
    devices = []
    for i, dev in enumerate(sorted(by_device.keys())):
        # ~80 bytes per point estimate
        data = [round(by_device[dev].get(h, 0) * 80 / 1024, 1) for h in hours]  # KB
        devices.append({
            "name": dev,
            "color": palette[i % len(palette)],
            "data": data,
        })
    return jsonify({"hours": hours, "devices": devices})


@admin_bp.route("/api/admin/stats/carrier-coverage")
@admin_required
def stats_carrier_coverage():
    """LTE signal strength per carrier on a coordinate grid.

    ?from=&to= (local dates, inclusive) pick the range; without them the
    last 30 days, an empty from means all data. Returns clusters of points
    grouped by carrier with average signal.
    """
    start, stop, days = carrier_stats.parse_range(
        request.args.get("from"), request.args.get("to"), detector.LOCAL_TZ)
    client = detector.get_influx(timeout_ms=60000)
    if not client:
        return jsonify({"carriers": []})
    db = get_db()
    colors = carrier_stats.load_colors(db)
    db.close()
    window = carrier_stats.window_s(days, fine=True)
    try:
        # `last` (not `mean`) keeps real GPS samples instead of fictional time
        # averages — otherwise curves and turns get cut into chords. The
        # window grows with the range so a year stays loadable.
        query = f'''
        from(bucket: "{config.INFLUX_BUCKET}")
          |> range(start: {carrier_stats.rfc(start)}, stop: {carrier_stats.rfc(stop)})
          |> filter(fn: (r) => r._measurement == "v")
          |> filter(fn: (r) => r._field == "la" or r._field == "lo" or r._field == "ls" or r._field == "lp")
          |> aggregateWindow(every: {window}s, fn: last, createEmpty: false)
          |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
          |> filter(fn: (r) => exists r.la and exists r.lo and exists r.ls and exists r.lp)
        '''
        tables = client.query_api().query(query, org=config.INFLUX_ORG)
        # Group by carrier + grid cell (4 decimal places ≈ 11m / road width)
        cells = {}  # (plmn, lat_grid, lon_grid) -> {"sum": ls, "n": ..., "la_sum": ..., "lo_sum": ...}
        for table in tables:
            for rec in table.records:
                la = rec.values.get("la")
                lo = rec.values.get("lo")
                ls = rec.values.get("ls")
                lp = rec.values.get("lp")
                if la is None or lo is None or ls is None or lp is None:
                    continue
                if abs(la) < 0.5 or abs(lo) < 0.5 or ls > 31:
                    continue
                lp_int = int(lp)
                key = (lp_int, round(la, 4), round(lo, 4))
                if key not in cells:
                    cells[key] = {"sum": 0, "n": 0, "la_sum": 0, "lo_sum": 0}
                c = cells[key]
                c["sum"] += ls
                c["n"] += 1
                c["la_sum"] += la
                c["lo_sum"] += lo
    finally:
        client.close()
    return jsonify(_carrier_cells(cells, colors, start, stop, window))


def _carrier_cells(cells, colors, start, stop, window):
    """Group grid cells by carrier *name* (Telekom 26201 + 26206 merge into
    one legend entry). Brand colour from plmn.py, a colour the user picked
    in the telemetry tab first."""
    carriers_dict: dict[str, dict] = {}
    for (plmn, _, _), c in cells.items():
        name, color, _brand = carrier_stats.carrier(plmn, colors)
        entry = carriers_dict.setdefault(name, {
            "key": name,
            "name": name,
            "color": color,
            "plmns": set(),
            "points": [],
        })
        entry["plmns"].add(plmn)
        entry["points"].append({
            "lat": round(c["la_sum"] / c["n"], 5),
            "lon": round(c["lo_sum"] / c["n"], 5),
            "csq": round(c["sum"] / c["n"], 1),
            "n": c["n"],
        })

    carriers = []
    for entry in sorted(carriers_dict.values(), key=lambda e: e["name"]):
        carriers.append({
            "key": entry["key"],
            "name": entry["name"],
            "color": entry["color"],
            "plmns": sorted(entry["plmns"]),
            "points": entry["points"],
            "total_n": sum(p["n"] for p in entry["points"]),
        })
    tz = detector.LOCAL_TZ
    return {"carriers": carriers, "window_s": window,
            "from": start.astimezone(tz).strftime("%Y-%m-%d"),
            "to": stop.astimezone(tz).strftime("%Y-%m-%d")}


@admin_bp.route("/api/admin/stats/carrier-history")
@admin_required
def stats_carrier_history():
    """Carriers over a range (?from=&to= as the coverage map): connected time,
    share, time while driving, signal bands, countries, per day or month, and
    how often the stick changed carrier."""
    start, stop, days = carrier_stats.parse_range(
        request.args.get("from"), request.args.get("to"), detector.LOCAL_TZ)
    client = detector.get_influx(timeout_ms=60000)
    if not client:
        return jsonify({"carriers": [], "buckets": [], "countries": []})
    db = get_db()
    colors = carrier_stats.load_colors(db)
    db.close()
    window = carrier_stats.window_s(days)
    samples = []
    try:
        query = f'''
        from(bucket: "{config.INFLUX_BUCKET}")
          |> range(start: {carrier_stats.rfc(start)}, stop: {carrier_stats.rfc(stop)})
          |> filter(fn: (r) => r._measurement == "v")
          |> filter(fn: (r) => r._field == "lp" or r._field == "ls" or r._field == "v")
          |> aggregateWindow(every: {window}s, fn: last, createEmpty: false)
          |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
          |> filter(fn: (r) => exists r.lp)
        '''
        for table in client.query_api().query(query, org=config.INFLUX_ORG):
            for rec in table.records:
                samples.append((rec.get_time(), rec.values.get("lp"),
                                rec.values.get("ls"), rec.values.get("v")))
    finally:
        client.close()
    out = carrier_stats.summarize(samples, window, days, detector.LOCAL_TZ, colors)
    out["from"] = start.astimezone(detector.LOCAL_TZ).strftime("%Y-%m-%d")
    out["to"] = stop.astimezone(detector.LOCAL_TZ).strftime("%Y-%m-%d")
    return jsonify(out)


@admin_bp.route("/api/admin/stats/carrier-color", methods=["POST"])
@admin_required
def stats_carrier_color():
    """Own colour for a carrier on the map and in the charts; empty resets to
    the brand colour."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name"}), 400
    db = get_db()
    try:
        carrier_stats.save_color(db, name, (data.get("color") or "").strip())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    finally:
        db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/influx-delete", methods=["POST"])
@debug_required
def admin_influx_delete():
    """Delete individual data points from InfluxDB (by exact timestamp)."""
    data = request.get_json() or {}
    device = data.get("device", "")
    timestamps = data.get("timestamps", [])
    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if not device or not timestamps:
        return jsonify({"ok": False, "error": _t["admin_err_device_timestamps_required"]}), 400

    # Whitelist device against vehicles table. The value lands unquoted in an
    # Influx-Flux predicate (line below), so anything but a known device opens a
    # predicate-injection that could delete arbitrary points in the time window.
    db = get_db()
    valid_devices = {r["device"] for r in db.execute(
        "SELECT device FROM vehicles WHERE device IS NOT NULL AND device != ''"
    ).fetchall()}
    db.close()
    if device not in valid_devices:
        return jsonify({"ok": False, "error": _t["admin_err_unknown_device"]}), 400

    client = detector.get_influx()
    if not client:
        return jsonify({"ok": False, "error": _t["err_influx_unreachable"]}), 503

    delete_api = client.delete_api()
    deleted = 0
    try:
        for ts in timestamps:
            # Delete exact timestamp: start = ts, stop = ts + 1µs
            start = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            stop = start + timedelta(microseconds=1)
            delete_api.delete(
                start, stop,
                predicate=f'_measurement="v" AND d="{device}"',
                bucket=config.INFLUX_BUCKET,
                org=config.INFLUX_ORG,
            )
            deleted += 1
    except Exception as e:
        log.exception("InfluxDB delete failed")
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        client.close()

    return jsonify({"ok": True, "deleted": deleted})


@admin_bp.route("/api/admin/rescan", methods=["POST"])
@admin_required
def admin_rescan():
    """Fill gaps without replacing, extending or re-tagging existing records."""
    data = request.get_json() or {}
    date_from = data.get("date_from", "")
    date_to = data.get("date_to", "")
    try:
        since = datetime.fromisoformat(date_from).replace(tzinfo=detector.LOCAL_TZ).astimezone(timezone.utc) if date_from else datetime.now(timezone.utc) - timedelta(days=30)
        until = (datetime.fromisoformat(date_to).replace(tzinfo=detector.LOCAL_TZ) + timedelta(days=1)).astimezone(timezone.utc) if date_to else None
    except ValueError:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["err_invalid_date"]}), 400

    dev = active_device()
    client = detector.get_influx()
    if not client:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["err_influx_unreachable"]}), 503

    db = detector.get_db()
    trips_found = charges_found = 0
    try:
        rows = detector.query_drive_data(client, since, dev, until=until)
        if rows:
            rows = detector.expand_rows(rows)
            from app import capacity_at
            trips = detector.detect_trips(rows, capacity_at(db, dev), device=dev)
            charges = detector.detect_charges(rows, device=dev)
            # Check for overlaps and write both sets under the same lock.
            with db:
                db.execute("BEGIN IMMEDIATE")
                trips_found = detector.save_trips(db, trips, insert_only=True, commit=False)
                charges_found = detector.save_charges(db, charges, commit=False)
            if trips_found:
                detector.journey_sync.sync_journeys_for_trips(db, trips)
    except Exception as e:
        log.exception("Error during rescan")
        return jsonify({"error": str(e)}), 500
    finally:
        db.close()
        client.close()

    return jsonify({
        "device": dev,
        "deleted_trips": 0,
        "deleted_charges": 0,
        "trips_found": trips_found,
        "charges_found": charges_found,
    })


@admin_bp.route("/api/admin/users")
@admin_required
def list_users():
    db = get_db()
    rows = db.execute("SELECT id, username, is_admin, created_at, totp_enabled, all_vehicles FROM users ORDER BY id").fetchall()
    # Per-user vehicle visibility: all_vehicles, else exactly vehicle_ids (none = no vehicle).
    access = {}
    for r in db.execute("SELECT user_id, vehicle_id FROM user_vehicle_access").fetchall():
        access.setdefault(r["user_id"], []).append(r["vehicle_id"])
    db.close()
    out = []
    for r in rows:
        d = dict(r)
        d["vehicle_ids"] = sorted(access.get(r["id"], []))
        out.append(d)
    return jsonify(out)


@admin_bp.route("/api/admin/users/<int:user_id>/vehicles", methods=["POST"])
@admin_required
def set_user_vehicles(user_id):
    """Which vehicles the user may see: all_vehicles = every one, also those added
    later, else exactly vehicle_ids (rows replaced; an empty list = none)."""
    data = request.get_json(silent=True) or {}
    see_all = data.get("all_vehicles") is True
    raw = data.get("vehicle_ids") or []
    try:
        ids = id_list(raw)
    except (TypeError, ValueError):
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_err_invalid_vehicle_ids"]}), 400
    db = get_db()
    valid = {r["id"] for r in db.execute("SELECT id FROM vehicles").fetchall()}
    ids = [v for v in ids if v in valid]
    with db:
        db.execute("UPDATE users SET all_vehicles = ? WHERE id = ?", (1 if see_all else 0, user_id))
        db.execute("DELETE FROM user_vehicle_access WHERE user_id = ?", (user_id,))
        for v in ids:
            db.execute("INSERT OR IGNORE INTO user_vehicle_access (user_id, vehicle_id) VALUES (?, ?)",
                       (user_id, v))
    db.close()
    return jsonify({"ok": True, "vehicle_ids": sorted(ids), "all_vehicles": see_all})


@admin_bp.route("/api/admin/users", methods=["POST"])
@admin_required
def create_user():
    data = request.get_json()
    username = data.get("username", "").strip()
    password = data.get("password", "")
    is_admin = 1 if data.get("is_admin") else 0

    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if not username or not password:
        return jsonify({"error": _t["admin_err_username_password_required"]}), 400
    pw_err = _validate_password(password)
    if pw_err:
        return jsonify({"error": pw_err}), 400

    db = get_db()
    existing = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if existing:
        db.close()
        return jsonify({"error": _t["admin_err_username_exists"]}), 400

    db.execute(
        "INSERT INTO users (username, password_hash, is_admin, old_sessions_ended) VALUES (?, ?, ?, 1)",
        (username, generate_password_hash(password), is_admin),
    )
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/users/<int:user_id>", methods=["DELETE"])
@admin_required
def delete_user(user_id):
    if user_id == current_user.id:
        lang = get_language()
        _t = _translations.get(lang, _translations["DE"])
        return jsonify({"error": _t["admin_err_cannot_delete_own_account"]}), 400
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/users/<int:user_id>/password", methods=["POST"])
@admin_required
def change_password(user_id):
    data = request.get_json()
    password = data.get("password", "")
    pw_err = _validate_password(password)
    if pw_err:
        return jsonify({"error": pw_err}), 400
    db = get_db()
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
               (generate_password_hash(password), user_id))
    db.commit()
    if user_id == current_user.id:
        login_state.end_others(db, current_user)
    else:
        login_state.end_all(db, user_id)
    db.close()
    return jsonify({"ok": True})


@admin_bp.route("/api/admin/db-stats")
@admin_required
def admin_db_stats():
    import time
    import os
    result = {"sqlite": {}, "influx": {}}

    db = get_db()
    try:
        try:
            result["sqlite"]["file_bytes"] = os.path.getsize(config.DB_PATH)
        except Exception:
            result["sqlite"]["file_bytes"] = 0

        pc = db.execute("PRAGMA page_count").fetchone()[0]
        ps = db.execute("PRAGMA page_size").fetchone()[0]
        fl = db.execute("PRAGMA freelist_count").fetchone()[0]
        result["sqlite"]["fragmentation_pct"] = round(fl / pc * 100, 1) if pc > 0 else 0

        tables = [
            "trips", "locations", "charges", "route_rules", "users",
            "purpose_meta", "preset_values", "settings", "vehicles",
            "charge_tariffs", "charge_readings", "charge_sessions",
            "charge_locations", "journeys", "journey_trips",
            "electricity_bills", "tibber_months", "tibber_hours", "tibber_quarters", "grid_hours",
        ]
        counts = {}
        for tbl in tables:
            try:
                counts[tbl] = db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            except Exception:
                counts[tbl] = None
        result["sqlite"]["tables"] = counts
        result["sqlite"]["total_rows"] = sum(v for v in counts.values() if v is not None)

        t0 = time.time()
        ic = db.execute("PRAGMA integrity_check(20)").fetchall()
        result["sqlite"]["integrity_ms"] = round((time.time() - t0) * 1000)
        result["sqlite"]["integrity_ok"] = ic[0][0] == "ok"
        result["sqlite"]["integrity_issues"] = [r[0] for r in ic if r[0] != "ok"]

        t0 = time.time()
        db.execute("CREATE TEMP TABLE _spd (x INTEGER)")
        for i in range(100):
            db.execute("INSERT INTO _spd VALUES (?)", (i,))
        db.execute("SELECT COUNT(*) FROM _spd")
        db.execute("DROP TABLE _spd")
        result["sqlite"]["write_100_ms"] = round((time.time() - t0) * 1000)
    finally:
        db.close()

    if not config.INFLUX_TOKEN:
        result["influx"]["status"] = "not_configured"
    else:
        try:
            from influxdb_client import InfluxDBClient
            client = InfluxDBClient(url=config.INFLUX_URL, token=config.INFLUX_TOKEN, org=config.INFLUX_ORG)
            t0 = time.time()
            health = client.health()
            result["influx"]["ping_ms"] = round((time.time() - t0) * 1000)
            result["influx"]["status"] = str(health.status)
            result["influx"]["version"] = getattr(health, "version", None)

            q_api = client.query_api()
            t0 = time.time()
            tbl_l = q_api.query(
                f'from(bucket:"{config.INFLUX_BUCKET}") |> range(start:-90d)'
                f' |> filter(fn:(r)=>r._measurement=="v") |> last() |> keep(columns:["_time"])',
                org=config.INFLUX_ORG,
            )
            result["influx"]["query_ms"] = round((time.time() - t0) * 1000)
            latest = None
            for tbl in tbl_l:
                for rec in tbl.records:
                    ts = rec.get_time()
                    if ts and (latest is None or ts > latest):
                        latest = ts
            result["influx"]["latest_record"] = latest.isoformat() if latest else None

            t0 = time.time()
            tbl_c = q_api.query(
                f'from(bucket:"{config.INFLUX_BUCKET}") |> range(start:-7d)'
                f' |> filter(fn:(r)=>r._measurement=="v") |> count() |> sum(column:"_value")',
                org=config.INFLUX_ORG,
            )
            result["influx"]["count_query_ms"] = round((time.time() - t0) * 1000)
            pts = 0
            for tbl in tbl_c:
                for rec in tbl.records:
                    v = rec.get_value()
                    if v:
                        pts += int(v)
            result["influx"]["points_7d"] = pts
            client.close()

            # Disk size via Prometheus /metrics endpoint
            import urllib.request as _ur
            try:
                _req = _ur.Request(
                    f"{config.INFLUX_URL}/metrics",
                    headers={"Authorization": f"Token {config.INFLUX_TOKEN}"},
                )
                with _ur.urlopen(_req, timeout=5) as _resp:
                    _metrics = _resp.read().decode("utf-8", errors="replace")
                _disk = 0
                for _line in _metrics.splitlines():
                    if not _line.startswith("#") and "disk_bytes" in _line:
                        _parts = _line.split()
                        if len(_parts) >= 2:
                            try:
                                _disk += float(_parts[-1])
                            except ValueError:
                                log.debug("influx metrics: non-numeric disk_bytes value %r — skipped", _parts[-1])
                result["influx"]["disk_bytes"] = int(_disk) if _disk else None
            except Exception:
                result["influx"]["disk_bytes"] = None
        except Exception as e:
            result["influx"]["status"] = "error"
            result["influx"]["error"] = str(e)

    return jsonify(result)
