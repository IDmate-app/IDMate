"""Resolve charge overlaps without discarding invoices, imports or hand edits."""
import logging

import charge_guard

log = logging.getLogger(__name__)


def estimated(row):
    """Only untouched estimates may be replaced by better evidence.

    New rows carry an explicit marker. Older versions only stored the exact
    translated SoC note. Require both SoC values to match it, too.
    """
    if not row["is_external"] or row["cost_total"] is not None or row["session_number"] or row["operator"]:
        return False
    marks = set((row["manual_fields"] or "").split(",")) - {"", "refined"}
    if marks:
        return marks == {"estimated"}
    if not row["note"] or row["soc_start"] is None or row["soc_end"] is None:
        return False
    from app import _translations
    return any(t.get("charge_auto_detected_note", "").format(
        f'{row["soc_start"]:.0f}', f'{row["soc_end"]:.0f}') == row["note"] for t in _translations.values())


def pending_meter(db, start, end):
    """A home charge may still await its vehicle assignment."""
    if db.execute("""
        SELECT 1 FROM charge_sessions
        WHERE is_external=0 AND upper(trim(vehicle_plate)) IN ('OFF','UNKNOWN','')
          AND datetime(start_time)<datetime(?) AND datetime(end_time)>datetime(?)
        LIMIT 1""", (end, start)).fetchone():
        return True
    return db.execute("""
        SELECT 1 FROM charge_readings
        WHERE upper(trim(vehicle_plate)) IN ('OFF','UNKNOWN','') AND kwh > 0
          AND datetime(timestamp) < datetime(?) AND datetime(timestamp, '+15 minutes') > datetime(?)
        LIMIT 1""", (end, start)).fetchone() is not None


def reconcile(db, since=None):
    """Remove only superseded estimates. Own readings and imported or entered
    rows take precedence, regardless of insertion order. Adjacent windows
    don't overlap. An invoice with just a start is a point in the window.
    """
    cutoff = charge_guard.floor(db)
    candidates = db.execute("""
        SELECT a.* FROM charge_sessions a
        WHERE a.is_external=1 AND a.cost_total IS NULL AND a.session_number IS NULL
          AND a.operator IS NULL AND a.end_time IS NOT NULL
          AND (? IS NULL OR datetime(a.end_time) > datetime(?))
          AND NOT EXISTS (SELECT 1 FROM charge_readings WHERE session_id=a.id)
        ORDER BY a.id""", (since, since)).fetchall()
    removed = 0
    for row in candidates:
        if not estimated(row):
            continue
        others = db.execute("""
            SELECT * FROM charge_sessions
            WHERE vehicle_plate=? AND id<>? AND datetime(start_time)<datetime(?)
              AND (datetime(end_time)>datetime(?) OR
                   (datetime(start_time)>=datetime(?) AND (end_time IS NULL OR start_time=end_time)))
            """, (row["vehicle_plate"], row["id"], row["end_time"], row["start_time"], row["start_time"]))
        if not any(not estimated(other) or other["id"] < row["id"] for other in others):
            continue
        if charge_guard.before(cutoff, row["start_time"]):
            log.warning("Charge estimate %s overlaps a session in the billed period, left unchanged", row["id"])
            continue
        db.execute("DELETE FROM charge_sessions WHERE id=?", (row["id"],))
        removed += 1
    return removed


# Mark even an edit that leaves neither cost nor an operator (e.g. location).
MARK_EDITED = """manual_fields = CASE
    WHEN is_external=1 AND instr(',' || coalesce(manual_fields,'') || ',', ',edited,')=0
    THEN trim(coalesce(manual_fields,'') || ',edited', ',')
    ELSE manual_fields END"""


def billed_overlaps(db, boundary, date_from, date_to):
    """Read-only review of possible duplicates. Never repair a billed row."""
    if not boundary:
        return []
    rows = db.execute("""
        SELECT a.id, b.id AS other_id, a.vehicle_plate AS plate, a.start_time AS time,
               a.total_kwh AS kwh, b.total_kwh AS other_kwh
        FROM charge_sessions a JOIN charge_sessions b ON b.vehicle_plate=a.vehicle_plate
         AND (b.is_external=0 OR a.id < b.id)
         AND datetime(b.start_time)<datetime(a.end_time)
         AND (datetime(b.end_time)>datetime(a.start_time) OR
              (datetime(b.start_time)>=datetime(a.start_time) AND (b.end_time IS NULL OR b.start_time=b.end_time)))
        WHERE a.is_external=1
          AND (datetime(a.start_time)<datetime(?) OR datetime(b.start_time)<datetime(?))
          AND (?='' OR date(a.start_time)>=date(?)) AND (?='' OR date(a.start_time)<=date(?))
        ORDER BY datetime(a.start_time), a.id, b.id""",
        (boundary, boundary, date_from or "", date_from, date_to or "", date_to))
    return [dict(row) for row in rows]
