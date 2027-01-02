"""Stop and immediately restart a slow import without leaking its progress."""
import threading

import pytest

import import_job as job


@pytest.mark.parametrize("charges", [False, True])
def test_restart_during_remote_fetch(db, monkeypatch, charges):
    waiting, release = threading.Event(), threading.Event()
    fetched = []

    def slow(car, *days):
        fetched.append((car, days[0]))
        if car == 1:
            waiting.set()
            assert release.wait(5)
        return []

    monkeypatch.setattr(job.tm, "fetch_positions_day_filtered", slow)
    monkeypatch.setattr(job.tm, "fetch_charges_list", slow)
    monkeypatch.setattr(job, "_existing_timestamps_for_day", lambda *a: [])
    monkeypatch.setattr(job.geo, "extend_backfill_window", lambda: None)
    monkeypatch.setattr(job.detector, "run_once", lambda **k: None)
    start, stop, status = ((job.start_charges, job.stop_charges, job.get_charges_status)
                           if charges else (job.start, job.stop, job.get_status))
    try:
        assert start(1, "2027-01-03", "2027-01-03", "a")["ok"]
        assert waiting.wait(5)
        assert stop()["ok"]
        assert start(2, "2027-01-04", "2027-01-04", "b")["ok"]
    finally:
        release.set()
    worker = job._thread_chg if charges else job._thread
    worker.join(8)
    assert not worker.is_alive()
    assert fetched == [(1, "2027-01-03"), (2, "2027-01-04")]
    state = status()
    assert state["car_id"] == 2 and state["status"] == job.S_DONE
    if not charges:
        assert state["done_days"] == 1 and state["last_day"] == "2027-01-04"
