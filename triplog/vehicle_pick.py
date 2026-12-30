"""Which vehicle a download or a comparison is about."""

from flask import request
from flask_login import current_user


def visible(db):
    """The vehicles the signed-in user may see, with a device (= with trips)."""
    from app import allowed_vehicle_ids
    allowed = allowed_vehicle_ids(db, current_user)
    return [dict(v) for v in db.execute(
        "SELECT * FROM vehicles WHERE device IS NOT NULL AND device != '' ORDER BY id")
        if allowed is None or v["id"] in allowed]


def requested(db, key="vehicle"):
    """?vehicle=<id or plate> when the user may see it, else None; without the
    parameter the active vehicle, as everywhere."""
    from app import active_vehicle, allowed_vehicle_ids
    want = (request.args.get(key) or "").strip()
    if not want:
        return active_vehicle(db)
    allowed = allowed_vehicle_ids(db, current_user)
    v = db.execute("SELECT * FROM vehicles WHERE plate = ? OR id = ?",
                   (want, int(want) if want.isdigit() else -1)).fetchone()
    return dict(v) if v and (allowed is None or v["id"] in allowed) else None
