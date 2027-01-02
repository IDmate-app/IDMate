"""Who may see and change which vehicle.

One check for all routes: app.require_login calls check_request() before every view. For a user who is restricted to
certain vehicles it looks up the vehicle behind every record the request names (ids, plates in the address or in the
body) and answers like for a record that does not exist. Lists are filtered where they are read, with
allowed_vehicle_ids / allowed_plates / allowed_devices.

A new route with an id or a plate in its address is covered by VIEW_ARGS. A route that names a vehicle or records in
the body or the query belongs into FIELDS, one for administrators gets @admin_required, everything else into FREE with
the reason (tests/test_access_routes.py fails until one of these is done)."""
from flask import current_app, jsonify, redirect, request, url_for
from flask_login import current_user

# Device tag of "no vehicle": never a tag of a stick (see input_checks.device_tag), so every query with it stays empty.
NO_DEVICE = "(none)"

# What a name in the address stands for.
VIEW_ARGS = {"trip_id": "trip", "session_id": "session", "reading_id": "reading", "journey_id": "journey",
             "vehicle_id": "vehicle", "plate": "plate"}

# Records named in the body (JSON) or in the query: endpoint -> {field: kind}.
FIELDS = {
    "set_default_vehicle": {"vehicle_id": "vehicle"},
    "trips.batch_update": {"ids": "trip"},
    "trips.merge_trips": {"ids": "trip"},
    "charges.batch_update_charge_session_location": {"ids": "session"},
    "charges.merge_charge_sessions": {"ids": "session"},
    "charges.charge_external": {"vehicle_plate": "text"},
    "journeys.journey_available_trips": {"journey": "journey"},
}

# Changing routes that need no check here, with the reason.
FREE = {
    "auth.logout": "end the current session only",
    "auth.login": "sign-in", "auth.login_totp": "sign-in", "auth.setup": "first start", "auth.setup_2fa": "first start, own account",
    "auth.disable_2fa": "own account, others only for administrators",
    "passkeys.login_begin": "sign-in", "passkeys.login_finish": "sign-in", "passkeys.register_begin": "own account",
    "passkeys.register_finish": "own account", "passkeys.delete_passkey": "own account",
    "profile.change_own_password": "own account", "profile.end_other_sessions": "own account",
    "profile.save_profile_preferences": "own account",
    "profile.upload_user_avatar": "own account", "profile.delete_user_avatar": "own account",
    "add_note": "own notes", "update_note": "own notes", "delete_note": "own notes",
    "set_daterange": "own session", "set_active_vehicle": "checked there",
    "save_purpose_groups": "active vehicle", "ferries_start": "active vehicle", "stick_update_refresh": "public version list",
    "bms.bms_add": "active vehicle", "bms.bms_delete": "active vehicle",
    "route.plan": "active vehicle", "route.plan_way": "active vehicle", "route.prefs_save": "active vehicle",
    "route.send": "active vehicle", "exports.package_start": "vehicle_pick.requested",
    "journeys.create_journey": "active vehicle", "charges.charge_external_beleg": "reads the uploaded file only",
    "create_location": "shared places: adding is for everyone", "create_charge_location": "shared places: adding is for everyone",
    "create_operator": "shared places: adding is for everyone",
    "dismiss_location_suggestion": "suggestions of the active vehicle", "restore_location_suggestion": "suggestions of the active vehicle",
    "admin.add_preset_value": "own tags", "admin.update_purpose_meta": "own tags, checked there",
    "admin.admin_rename": "own tags, checked there", "admin.admin_merge": "own tags, checked there",
    "admin.admin_delete_value": "own tags, checked there",
    "charges.charge_webhook": "token of Home Assistant", "ha_link.ha_state": "token of Home Assistant",
    "readapi.logbook_edit": "key of one vehicle", "readapi.places": "key of one vehicle", "readapi.route_plan_taken": "key of one vehicle",
    "share.gast_code": "guest link",
}

# Shared places: everybody may add one, changing and deleting touches the trips and charges of all vehicles.
ALL_VEHICLES_ONLY = frozenset({
    "update_location", "delete_location", "update_charge_location", "delete_charge_location",
    "upload_charge_location_icon", "delete_charge_location_icon", "update_operator", "delete_operator",
    "upload_operator_icon", "delete_operator_icon",
})

# Pages that send a visitor back to the list when the record is missing.
_LISTS = {"trips.trip_detail": "trips.trips_list", "charges.charge_detail": "charges.charges_list",
          "journeys.journey_detail": "journeys.journeys_list"}


def allowed_vehicle_ids(db, user):
    """The set of vehicle ids *user* may see, None = all. Administrators and users marked "all vehicles" see all,
    everybody else exactly the assigned ones, which may be none."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if getattr(user, "display_vehicle_id", None) is not None:
        return {user.display_vehicle_id}       # display session: exactly its vehicle
    if getattr(user, "is_admin", False):
        return None
    row = db.execute("SELECT all_vehicles FROM users WHERE id = ?", (user.id,)).fetchone()
    if row and row[0]:
        return None
    return {r[0] for r in db.execute("SELECT vehicle_id FROM user_vehicle_access WHERE user_id = ?", (user.id,))}


def _column(db, column):
    allowed = allowed_vehicle_ids(db, current_user)
    if allowed is None:
        return None
    return {r[1] for r in db.execute(f"SELECT id, {column} FROM vehicles") if r[0] in allowed and r[1]}


def allowed_plates(db):
    """Plates of the vehicles the signed-in user may see, None = all."""
    return _column(db, "plate")


def allowed_devices(db):
    """Device tags of the vehicles the signed-in user may see, None = all."""
    return _column(db, "device")


def sees_all(db):
    return allowed_vehicle_ids(db, current_user) is None


def where_in(column, values):
    """(SQL, parameters) that keep the rows with one of *values* in *column*; None = every row."""
    if values is None:
        return "1=1", []
    values = sorted(values)
    return (f"{column} IN ({','.join('?' * len(values))})", values) if values else ("0=1", [])


_OWNER = {
    "trip": "SELECT v.id FROM trips x JOIN vehicles v ON v.device = x.device WHERE x.id = ?",
    "journey": "SELECT v.id FROM journeys x JOIN vehicles v ON v.device = x.device WHERE x.id = ?",
    "session": "SELECT v.id FROM charge_sessions x JOIN vehicles v ON v.plate = x.vehicle_plate WHERE x.id = ?",
    "reading": "SELECT v.id FROM charge_readings x JOIN vehicles v ON v.plate = x.vehicle_plate WHERE x.id = ?",
    "vehicle": "SELECT id FROM vehicles WHERE id = ?",
    "plate": "SELECT id FROM vehicles WHERE plate = ?",
}


def may_see(db, kind, value, allowed):
    """Does this record belong to one of the allowed vehicles? A missing one does not."""
    if allowed is None:
        return True
    if kind == "text":                          # plate or name of a vehicle, as typed
        from app import resolve_vehicle_plate
        kind, value = "plate", resolve_vehicle_plate(db, str(value))
    if kind != "plate":
        try:
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            return False
        if abs(value) > 2 ** 62:
            return False
    return any(r[0] in allowed for r in db.execute(_OWNER[kind], (value,)))


def _named():
    """(kind, value) of every record this request names."""
    for name, value in (request.view_args or {}).items():
        if name in VIEW_ARGS:
            yield VIEW_ARGS[name], value
    fields = FIELDS.get(request.endpoint)
    if not fields:
        return
    source = request.args if request.method == "GET" else request.get_json(force=True, silent=True)
    for name, kind in fields.items():
        value = source.get(name) if isinstance(source, dict) else None
        if value in (None, ""):
            continue                            # the route itself says what is missing
        if name.endswith("ids"):
            yield from ((kind, v) for v in (value if isinstance(value, list) else [None]))
        else:
            yield kind, value


def not_found():
    if request.endpoint in _LISTS:
        return redirect(url_for(_LISTS[request.endpoint]))
    from app import _translations, get_language
    return jsonify({"error": _translations.get(get_language(), _translations["DE"])["err_not_found"]}), 404


def check_request():
    """None, or the answer for a request that touches a vehicle the user may not see."""
    places = request.endpoint in ALL_VEHICLES_ONLY
    if not places and request.endpoint not in FIELDS and not set(request.view_args or ()) & set(VIEW_ARGS):
        return None
    if getattr(current_app.view_functions.get(request.endpoint), "admin_only", False):
        return None                             # answers 403 itself, whatever the record
    from app import _translations, get_db, get_language
    db = get_db()
    try:
        allowed = allowed_vehicle_ids(db, current_user)
        if allowed is None:
            return None
        if places:
            t = _translations.get(get_language(), _translations["DE"])
            return jsonify({"error": t["err_all_vehicles_required"]}), 403
        if all(may_see(db, kind, value, allowed) for kind, value in _named()):
            return None
    finally:
        db.close()
    return not_found()
