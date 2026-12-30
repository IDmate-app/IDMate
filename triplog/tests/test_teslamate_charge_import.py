"""Charge import from TeslaMate: what counts as an already known session."""
import sqlite3

import import_job
import pytest


@pytest.fixture
def db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE charge_sessions (id INTEGER PRIMARY KEY, vehicle_plate TEXT, "
                "start_time TEXT, session_number TEXT)")
    yield con
    con.close()


def add(db, start, number, plate="AB C 1"):
    return db.execute("INSERT INTO charge_sessions (vehicle_plate, start_time, session_number) "
                      "VALUES (?, ?, ?)", (plate, start, number)).lastrowid


def find(db, start, plate="AB C 1"):
    return import_job.find_duplicate_charge(db, plate, start)


@pytest.mark.parametrize("number", ["TM-10", "TM-r10"])
def test_resumed_charge_is_not_a_duplicate_of_the_first_part(db, number):
    sid = add(db, "2025-01-05T11:00:00", number)
    assert find(db, "2025-01-05T11:01:14") is None
    assert find(db, "2025-01-05T11:00:00") == sid


@pytest.mark.parametrize("number", ["12", None])
def test_own_session_matches_within_15_minutes(db, number):
    sid = add(db, "2025-01-05T11:00:00", number)
    assert find(db, "2025-01-05T11:14:00") == sid
    assert find(db, "2025-01-05T11:16:00") is None


def test_other_vehicle_and_missing_values(db):
    add(db, "2025-01-05T11:00:00", "12")
    assert find(db, "2025-01-05T11:00:00", "XY Z 9") is None
    assert find(db, None) is None
