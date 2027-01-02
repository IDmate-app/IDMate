"""Trip tags (purpose, destination, visit reason): which ones a user is offered and which ones a user may change."""
import access

# Where a place carries the tag.
_PLACE_COLUMNS = {"purpose": ("default_purpose",), "destination": ("name", "default_destination"), "visit_reason": ("default_reason",)}


def used_by_others(db, field, name):
    """Is the tag on trips of vehicles the user may not see, or on a place?"""
    places = " OR ".join(f"{c} = ?" for c in _PLACE_COLUMNS[field])
    if db.execute(f"SELECT 1 FROM locations WHERE {places} LIMIT 1", (name,) * len(_PLACE_COLUMNS[field])).fetchone():
        return True
    devices = access.allowed_devices(db)
    if devices is None:
        return False
    own, params = access.where_in("COALESCE(device, '')", devices)
    return db.execute(f"SELECT 1 FROM trips WHERE {field} = ? AND NOT ({own}) LIMIT 1", [name, *params]).fetchone() is not None


def in_use(db, field, name):
    """Is the tag on any trip or place? Then nobody becomes its owner by adding it again."""
    return bool(db.execute(f"SELECT 1 FROM trips WHERE {field} = ? LIMIT 1", (name,)).fetchone()) or used_by_others(db, field, name)


def owner(db, field, name):
    if field == "purpose":
        row = db.execute("SELECT created_by FROM purpose_meta WHERE name = ?", (name,)).fetchone()
    else:
        row = db.execute("SELECT created_by FROM preset_values WHERE field = ? AND value = ?", (field, name)).fetchone()
    return row["created_by"] if row else None


def refusal(db, user, field, name):
    """None when *user* may rename, merge or delete the tag, else the key of the message. Administrators always;
    everybody else the own tags, and a user with assigned vehicles only while no other vehicle and no place uses it."""
    if user.is_admin:
        return None
    if owner(db, field, name) != user.id:
        return "admin_err_only_own_tags"
    if not access.sees_all(db) and used_by_others(db, field, name):
        return "admin_err_tag_in_use"
    return None


def offered(db, user):
    """{field: names} a user with assigned vehicles is offered: used on the own vehicles, assigned to the user or
    (purpose) the default. None = the whole catalogue."""
    devices = access.allowed_devices(db)
    if devices is None:
        return None
    own, params = access.where_in("device", devices)
    out = {}
    for field in _PLACE_COLUMNS:
        out[field] = {r[0] for r in db.execute(f"SELECT DISTINCT {field} FROM trips WHERE {own} AND COALESCE({field}, '') != ''", params)}
    out["purpose"] |= {r[0] for r in db.execute(
        "SELECT name FROM purpose_meta WHERE is_main = 1 OR created_by = ? UNION SELECT name FROM purpose_visibility WHERE user_id = ?",
        (user.id, user.id))}
    for field in ("destination", "visit_reason"):
        out[field] |= {r[0] for r in db.execute(
            "SELECT value FROM preset_values WHERE field = ? AND (created_by = ? OR id IN "
            "(SELECT value_id FROM preset_value_visibility WHERE user_id = ?))", (field, user.id, user.id))}
    return out
