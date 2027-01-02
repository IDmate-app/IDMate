"""Move a vehicle's plate-based references in the caller's transaction."""
import json

import charge_guard
import vehicle_trash


def rename(db, vehicle_id, old, new):
    """Return a conflict message key, or None after updating the references."""
    reserved = vehicle_trash.reserved_plates(db)
    if new.casefold() in reserved or db.execute(
            "SELECT 1 FROM vehicles WHERE id<>? AND plate=? COLLATE NOCASE", (vehicle_id, new)).fetchone():
        return "err_plate_exists"
    # Never join a vehicle to another one's orphaned history.
    if any(db.execute(f"SELECT 1 FROM {table} WHERE vehicle_plate=? LIMIT 1", (new,)).fetchone()
           for table in ("charge_sessions", "charge_readings")):
        return "err_plate_exists"
    boundary = charge_guard.floor(db)
    if boundary:
        stamps = db.execute("SELECT start_time FROM charge_sessions WHERE vehicle_plate=? "
                            "UNION ALL SELECT timestamp FROM charge_readings WHERE vehicle_plate=?", (old, old))
        if any(charge_guard.before(boundary, r[0]) for r in stamps):
            return "charges_merge_billed"

    # Undoing a split restores the whole original session from this snapshot.
    for row in db.execute("SELECT id,original FROM charge_splits WHERE vehicle_plate=? "
                          "AND original IS NOT NULL", (old,)).fetchall():
        snapshot = json.loads(row["original"])
        snapshot["vehicle_plate"] = new
        db.execute("UPDATE charge_splits SET original=? WHERE id=?", (json.dumps(snapshot), row["id"]))
    for table in ("charge_sessions", "charge_readings", "charge_session_bridges", "charge_splits", "user_notes"):
        db.execute(f"UPDATE {table} SET vehicle_plate=? WHERE vehicle_plate=?", (new, old))
    db.execute("UPDATE bms_points SET plate=? WHERE plate=?", (new, old))
    return None
