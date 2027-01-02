"""One inclusive billing cutoff for charge sessions, readings and imports."""
from datetime import datetime, timedelta

import config


def floor(db):
    """First local instant still open for edits, or None without a cutoff."""
    row = db.execute("SELECT value FROM settings WHERE key='charge_billed_until'").fetchone()
    if not row or not row[0]:
        return None
    try:
        day = datetime.fromisoformat(str(row[0])[:10]).date() + timedelta(days=1)
    except (ValueError, OverflowError):
        return None
    return day.isoformat() + "T00:00:00"


def before(boundary, timestamp):
    if not boundary or not timestamp:
        return False
    try:
        dt = datetime.fromisoformat(str(timestamp).strip())
        if dt.tzinfo:
            dt = dt.astimezone(config.LOCAL_TZ).replace(tzinfo=None)
        return dt.isoformat() < boundary
    except (ValueError, OverflowError):
        return str(timestamp).strip()[:10] < boundary[:10]


def locked(db, *timestamps):
    boundary = floor(db)
    return any(before(boundary, ts) for ts in timestamps)


def _contains_locked(db, ids, query):
    boundary = floor(db)
    if not boundary:
        return False
    ids = list(ids)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        rows = db.execute(query + " IN (" + ",".join("?" * len(part)) + ")", part)
        if any(before(boundary, ts) for row in rows for ts in row):
            return True
    return False


def sessions_locked(db, ids):
    return _contains_locked(db, ids, "SELECT start_time FROM charge_sessions WHERE id")


def readings_locked(db, ids):
    # A billed session can carry readings beyond midnight. Check ownership
    # as well as the reading itself, even when the editor defers the rebuild.
    return _contains_locked(db, ids, "SELECT r.timestamp, s.start_time FROM charge_readings r "
                            "LEFT JOIN charge_sessions s ON s.id=r.session_id WHERE r.id")


def conflict(db):
    """Close the request's connection without committing a partial batch."""
    boundary = floor(db)
    db.close()
    return conflict_response(boundary)


def conflict_response(boundary):
    from app import _translations, get_language
    from flask import jsonify
    t = _translations.get(get_language(), _translations["DE"])
    return jsonify({"ok": False, "error": t["charges_merge_billed"], "billed_floor": boundary,
                    "blocked": True, "frozen": True}), 409


def location_locked(db, *names):
    """Changing the name/home flag can silently reclassify a billed charge."""
    boundary = floor(db)
    if not boundary:
        return False
    return any(db.execute(
        "SELECT 1 FROM charge_sessions WHERE location_name=? AND datetime(start_time)<datetime(?) LIMIT 1",
        (name, boundary)).fetchone() for name in names if name)
