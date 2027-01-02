"""One charge that holds several plug-ins (charge_parts.py): split by hand, undo,
and the odometer as a reason for a new charge when no trip was recorded."""

import pytest


@pytest.fixture
def client(app_module, db):
    db.execute("INSERT INTO users (id, username, password_hash, is_admin) VALUES (1, 'admin', 'x', 1), (2, 'gast', 'x', 0)")
    db.execute("INSERT INTO vehicles (id, plate, device) VALUES (1, 'EV1', '')")
    db.commit()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as c:
        with c.session_transaction() as s:
            s["_user_id"] = "1"
        yield c


def _add(db, ts, km, meter, n=4, kwh=2.5):
    """n readings from ts on; returns the meter value after them."""
    day, hour = ts.split("T")
    for i in range(n):
        db.execute("INSERT INTO charge_readings (timestamp, vehicle_plate, meter_start, meter_end, kwh, odometer, "
                   "tibber_price, tibber_grundgebuehr) VALUES (?, 'EV1', ?, ?, ?, ?, 0.25, 0.003)",
                   (f"{day}T{hour}:{i * 15:02d}:00", meter, meter + kwh, kwh, km))
        meter += kwh
    db.commit()
    return meter


def _rows(db):
    return [dict(r) for r in db.execute("SELECT * FROM charge_sessions ORDER BY datetime(start_time)")]


@pytest.fixture
def merged(client, db, app_module):
    """An old charge over three days as it stands in the log: one row,
    another car charged in between (meter 1010 -> 1030)."""
    _add(db, "2026-03-20T01", 900, 990)
    app_module.rebuild_charge_sessions(db)
    db.execute("INSERT INTO charge_session_bridges (vehicle_plate, from_ts, to_ts, label, numbers) "
               "VALUES ('EV1', '2026-03-30T00', '2026-04-02T00', '2', '[]')")
    _add(db, "2026-03-30T01", 1000, 1000)
    _add(db, "2026-03-31T01", 1200, 1030)
    _add(db, "2026-04-01T01", 1450, 1040)
    app_module.rebuild_charge_sessions(db)
    db.execute("DELETE FROM charge_session_bridges")
    db.execute("UPDATE charge_sessions SET soc_start = 20, soc_end = 80, note = 'N', manual_fields = 'soc_end', "
               "location_name = 'Home' WHERE session_number = '2'")
    db.commit()
    s = _rows(db)
    assert [(x["session_number"], x["total_kwh"], x["odometer"]) for x in s] == [("1", 10.0, 900), ("2", 30.0, 1450)]
    return s[1]["id"]


def test_page_suggests_the_places_and_split_keeps_the_sums(client, db, app_module, merged):
    before = _rows(db)
    html = client.get(f"/charges/{merged}").get_data(as_text=True)
    assert html.count('class="split-at"') == 2 and html.count("checked>") == 2
    assert "30.03. 01:00 – 30.03. 02:00 · 10.00 kWh · 1000 km" in html and "Pause 23 h 0 min" in html

    at = ["2026-03-31T01:00:00", "2026-04-01T01:00:00"]
    res = client.post(f"/api/charge/sessions/{merged}/split", json={"at": at})
    assert res.status_code == 200, res.get_data(as_text=True)
    s = _rows(db)
    assert [x["session_number"] for x in s] == ["1", "2a", "2b", "2c"] and s[1]["id"] == merged
    assert [(x["meter_start"], x["meter_end"], x["odometer"]) for x in s[1:]] == \
        [(1000, 1010, 1000), (1030, 1040, 1200), (1040, 1050, 1450)]
    for col in ("total_kwh", "cost_tibber", "cost_pauschale", "cost_diff"):
        assert sum(x[col] for x in s) == pytest.approx(sum(x[col] for x in before)), col
    # km to the next charge, also of the charge before; details stay at their end
    assert [x["distance"] for x in s] == [100, 200, 250, None]
    assert [(x["soc_start"], x["soc_end"], x["manual_fields"], x["note"]) for x in s[1:]] == \
        [(20, None, None, "N"), (None, None, None, None), (None, 80, "soc_end", None)]
    assert {x["location_name"] for x in s[1:]} == {"Home"} and {x["duration_minutes"] for x in s[1:]} == {60}

    # a part cannot be split or merged, only joined again: everything as before
    assert client.post(f"/api/charge/sessions/{merged}/split", json={"at": at}).status_code == 409
    assert "Teilung aufheben" in client.get(f"/charges/{s[2]['id']}").get_data(as_text=True)
    assert client.post(f"/api/charge/sessions/{s[3]['id']}/unsplit", json={}).get_json() == {"ok": True, "id": merged}
    assert _rows(db) == before
    assert db.execute("SELECT COUNT(DISTINCT session_id), COUNT(*) FROM charge_readings").fetchone()[:] == (2, 16)
    assert db.execute("SELECT COUNT(*) FROM charge_splits").fetchone()[0] == 0


def test_split_survives_a_rebuild(client, db, app_module):
    """Not billed yet: a pause of 45 minutes is one charge until it is split."""
    m = _add(db, "2026-05-01T01", None, 0)
    _add(db, "2026-05-01T02", None, m, n=1)
    _add(db, "2026-05-01T04", None, m + 2.5)
    app_module.rebuild_charge_sessions(db)
    sid = _rows(db)[0]["id"]
    assert len(_rows(db)) == 1
    assert 'checked>' not in client.get(f"/charges/{sid}").get_data(as_text=True)
    client.post(f"/api/charge/sessions/{sid}/split", json={"at": ["2026-05-01T04:00:00"]})
    want = [("1a", 12.5), ("1b", 10.0)]
    assert [(x["session_number"], x["total_kwh"]) for x in _rows(db)] == want
    app_module.rebuild_charge_sessions(db)
    app_module.rebuild_charge_sessions(db, since="2026-05-01T04:00:00")
    assert [(x["session_number"], x["total_kwh"]) for x in _rows(db)] == want
    ids = [x["id"] for x in _rows(db)]
    assert client.post("/api/charge/sessions/merge", json={"ids": ids}).status_code == 409
    # the next charge gets a plain number again
    _add(db, "2026-05-09T04", None, 50)
    app_module.rebuild_charge_sessions(db)
    assert [x["session_number"] for x in _rows(db)] == ["1a", "1b", "2"]
    client.post(f"/api/charge/sessions/{_rows(db)[1]['id']}/unsplit", json={})
    app_module.rebuild_charge_sessions(db)
    assert [(x["session_number"], x["total_kwh"]) for x in _rows(db)] == [("1", 22.5), ("2", 10.0)]


def test_what_cannot_be_split(client, db, app_module, merged):
    url = f"/api/charge/sessions/{merged}/split"
    assert client.post(url, json={"at": []}).status_code == 409
    assert client.post(url, json={"at": ["2026-03-31T01:07:00"]}).status_code == 409       # no reading there
    assert client.post(url, json={"at": ["2026-03-30T01:00:00"]}).status_code == 409       # only the start
    assert len(_rows(db)) == 2 and db.execute("SELECT COUNT(*) FROM charge_splits").fetchone()[0] == 0
    # kWh without readings would get lost
    db.execute("UPDATE charge_sessions SET total_kwh = 85 WHERE id = ?", (merged,))
    db.commit()
    r = client.post(url, json={"at": ["2026-03-31T01:00:00"]})
    assert r.status_code == 409 and "Einzelmessungen" in r.get_json()["error"]
    db.execute("UPDATE charge_sessions SET total_kwh = 30 WHERE id = ?", (merged,))
    db.commit()
    client.post(url, json={"at": ["2026-03-31T01:00:00"]})
    s = _rows(db)
    db.execute("DELETE FROM charge_sessions WHERE id = ?", (s[2]["id"],))
    db.commit()
    r = client.post(f"/api/charge/sessions/{merged}/unsplit", json={})
    assert r.status_code == 409 and "gelöscht" in r.get_json()["error"]
    with client.session_transaction() as sess:
        sess["_user_id"] = "2"
    assert client.post(url, json={"at": ["2026-03-31T01:00:00"]}).status_code == 403


def test_new_odometer_after_a_pause_is_a_new_charge(client, db, app_module):
    m = _add(db, "2026-06-01T01", 5000, 0)
    m = _add(db, "2026-06-01T04", 5000, m)           # pause of the tariff: stays
    _add(db, "2026-06-01T09", 5120, m)               # driven, no trip recorded
    app_module.rebuild_charge_sessions(db)
    assert [(x["total_kwh"], x["odometer"]) for x in _rows(db)] == [(20.0, 5000), (10.0, 5120)]


def test_a_lower_odometer_in_between_does_not_split(client, db, app_module):
    """A reading entered later with an old value, stamped into the middle."""
    m = _add(db, "2026-06-01T01", 5120, 0)
    m = _add(db, "2026-06-01T04", 5000, m, n=1)
    _add(db, "2026-06-01T06", 5120, m)
    app_module.rebuild_charge_sessions(db)
    s = _rows(db)
    assert [(x["total_kwh"], x["odometer"]) for x in s] == [(22.5, 5120)]
    html = client.get(f"/charges/{s[0]['id']}").get_data(as_text=True)
    assert html.count('class="split-at"') == 2 and "checked>" not in html and "2.50 kWh · 5000 km" in html


def test_a_late_odometer_does_not_split(client, db, app_module):
    """The car came home with 5120 km, the first readings still carry 5000."""
    db.execute("UPDATE vehicles SET device = 'dev1' WHERE id = 1")
    db.execute("INSERT INTO trips (device, start_time, end_time, odo_start, odo_end, distance_km) "
               "VALUES ('dev1', '2026-05-31T22:00:00', '2026-05-31T23:30:00', 5000, 5120, 120)")
    m = _add(db, "2026-06-01T00", 5000, 0)
    _add(db, "2026-06-01T04", 5120, m)
    app_module.rebuild_charge_sessions(db)
    assert [(x["total_kwh"], x["odometer"]) for x in _rows(db)] == [(20.0, 5120)]

def test_billed_charge_cannot_be_split_or_rejoined(client, db, merged):
    at = {"at": ["2026-04-01T01:00:00"]}
    split = f"/api/charge/sessions/{merged}/split"

    def lock():
        db.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('charge_billed_until','2026-03-31')")
        db.commit()

    lock()
    before = _rows(db)
    assert client.post(split, json=at).status_code == 409
    assert _rows(db) == before
    db.execute("DELETE FROM settings WHERE key='charge_billed_until'")
    db.commit()
    assert client.post(split, json=at).status_code == 200
    parts = _rows(db)
    lock()
    # The second part is open, but undo would rewrite the first one.
    assert client.post(f"/api/charge/sessions/{parts[-1]['id']}/unsplit", json={}).status_code == 409
    assert _rows(db) == parts
