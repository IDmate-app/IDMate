"""Charge ownership, energy and invoice invariants across repeated worker runs."""
import io
from datetime import datetime, timedelta
from decimal import Decimal

import pytest


@pytest.fixture
def client(app_module, db, monkeypatch):
    import detector
    monkeypatch.setattr(detector, "get_influx", lambda *a, **k: None)
    db.execute("INSERT INTO vehicles (plate, device, battery_capacity_kwh) VALUES ('CAR','car',80)")
    db.execute("INSERT INTO users (username, password_hash, is_admin, active_vehicle_id) VALUES ('admin','-',1,1)")
    db.execute("INSERT INTO charge_locations (name,lat,lon,radius_m,is_home) VALUES ('Garage',51,11,100,1)")
    db.commit()
    monkeypatch.setitem(app_module.app.config, "TESTING", True)
    monkeypatch.setitem(app_module.app.config, "WTF_CSRF_ENABLED", False)
    with app_module.app.test_client() as c:
        with c.session_transaction() as session:
            session["_user_id"] = "1"
        yield c


def freeze(db, day):
    db.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('charge_billed_until',?)", (day,))
    db.commit()


def parked(db, i, *, home=True):
    """Two recent trips with a three-hour gap and a known battery gain."""
    start = (datetime.now() - timedelta(days=2+i%3)).replace(hour=8+i%16, minute=i, second=0, microsecond=0)
    for offset, before, after in ((-1, 50, 20), (3, 40+i, 35)):
        trip = start + timedelta(hours=offset)
        db.execute("""INSERT INTO trips
            (device,start_time,end_time,soc_start,soc_end,odo_start,odo_end,distance_km,end_lat,end_lon)
            VALUES ('car',?,?,?,?,600,665,65,?,11)""",
                   (trip.isoformat(), (trip + timedelta(hours=1)).isoformat(), before, after, 51 if home else 52))
    db.commit()
    return start


def detect(app, db):
    from blueprints.charges import detect_external_from_trips
    with app.app.test_request_context():
        return detect_external_from_trips(db)


def meter(db, start, kwh, plate="CAR", price=0.25):
    for i in range(4):
        db.execute("""INSERT INTO charge_readings
            (timestamp, vehicle_plate, meter_start, meter_end, kwh, tibber_price)
            VALUES (?,?,?,?,?,?)""",
                   ((start + timedelta(minutes=15*i)).isoformat(), plate,
                    200+i*kwh/4, 200+(i+1)*kwh/4, kwh/4, price))
    db.commit()


@pytest.mark.parametrize("i", range(30))
def test_late_wallbox_readings_replace_only_the_estimate(client, app_module, db, i):
    start = parked(db, i)
    assert detect(app_module, db) == 1
    estimate = db.execute("SELECT total_kwh FROM charge_sessions").fetchone()[0]
    assert estimate == pytest.approx((20+i)*0.8)
    expected = 17 + i*0.9
    meter(db, start + timedelta(minutes=30+i), expected)
    app_module.rebuild_charge_sessions(db, since=(start + timedelta(minutes=30+i)).isoformat())
    total, n = db.execute("SELECT SUM(total_kwh),COUNT(*) FROM charge_sessions").fetchone()
    assert total == pytest.approx(expected)
    assert n == 1
    assert detect(app_module, db) == 0


@pytest.mark.parametrize("plate", ["OFF", "unknown", ""])
@pytest.mark.parametrize("home", [True, False])
def test_unassigned_meter_only_blocks_home_estimates(client, app_module, db, plate, home):
    start = parked(db, 0, home=home)
    meter(db, start + timedelta(minutes=45), 18, plate)
    app_module.rebuild_charge_sessions(db)
    assert detect(app_module, db) == (0 if home else 1)


@pytest.mark.parametrize("i", range(30))
def test_receipts_win_regardless_of_insertion_order(client, app_module, db, i):
    start = parked(db, i, home=False)
    assert detect(app_module, db) == 1
    # Free charging (zero) is still a receipt. A missing cost may be an import.
    cost = None if i%3 == 0 else (0 if i%3 == 1 else 12+i/10)
    invoice = 18+i
    number = "TM-7" if i%3 == 0 else None
    db.execute("""INSERT INTO charge_sessions
        (vehicle_plate,is_external,start_time,end_time,total_kwh,cost_total,session_number)
        VALUES ('CAR',1,?,?,?,?,?)""",
               ((start+timedelta(minutes=10+i)).isoformat(), (start+timedelta(hours=1)).isoformat(),
                invoice, cost, number))
    db.commit()
    assert detect(app_module, db) == 0
    assert [tuple(r) for r in db.execute("SELECT total_kwh,cost_total,session_number FROM charge_sessions")] == [
        (invoice, cost, number)]


@pytest.mark.parametrize("locked", [True, False])
def test_overlapping_manual_entries_survive_detection(client, app_module, db, locked):
    start = parked(db, 1)
    if locked:
        assert detect(app_module, db) == 1
        freeze(db, start.date().isoformat())
    for i in (0, 5):
        db.execute("""INSERT INTO charge_sessions
            (vehicle_plate,is_external,start_time,end_time,total_kwh) VALUES ('CAR',1,?,?,12)""",
                   ((start+timedelta(minutes=i)).isoformat(), (start+timedelta(hours=2)).isoformat()))
    db.commit()
    before = db.execute("SELECT * FROM charge_sessions ORDER BY id").fetchall()
    assert detect(app_module, db) == 0
    assert db.execute("SELECT * FROM charge_sessions ORDER BY id").fetchall() == before


@pytest.mark.parametrize("i", range(30))
def test_csv_import_preserves_decimal_precision(client, db, i):
    # Independent integer Wh input, including a sub-kWh interval and trailing zeros.
    wh = 123 + 137*i
    kwh = Decimal(wh)/1000
    separator = "," if i%2 else "."
    value = f"{kwh:.3f}".replace(".", separator)
    end = "1." + f"{kwh+120:.3f}".replace(".", ",")
    day = 1+i
    csv = ("Datum,Auto,Zaehlerstand_Anfang,Zaehlerstand_Ende,Verbrauch_kWh,Tibber_Preis_kWh,"
           "Tibber_Grundgebuehr_15m,Odometer\n"
           f'2026-03-{day:02d}T12:15:00,CAR,"1.120,000","{end}","{value}","0,251","0,005",32000\n')
    resp = client.post("/api/charge/import", data={"file": (io.BytesIO(csv.encode()), "meter.csv")})
    assert resp.get_json()["imported"] == 1
    reading = db.execute("SELECT kwh,meter_start,meter_end,tibber_price,tibber_grundgebuehr FROM charge_readings").fetchone()
    assert tuple(reading) == (float(kwh), 1120, float(1120+kwh), 0.251, 0.005)
    row = db.execute("SELECT total_kwh, cost_pauschale FROM charge_sessions").fetchone()
    assert tuple(row) == (float(kwh), float(round(kwh * Decimal("0.34"), 4)))


@pytest.mark.parametrize("i", range(30))
def test_frozen_tariff_handles_rounding_and_real_price_changes(client, db, i):
    from blueprints.charge_statement import _billing
    freeze(db, "2026-03-31")
    kwh = Decimal(101 + 7*i)/1000
    for day, energy in ((1+i, kwh), (31, Decimal(25))):
        db.execute("""INSERT INTO charge_sessions
            (vehicle_plate,start_time,total_kwh,cost_pauschale) VALUES ('CAR',?,?,?)""",
                   (f"2026-03-{day:02d}T07:30:00", float(energy), float(round(energy*Decimal("0.34"), 4))))
    rows = [dict(r) for r in db.execute("SELECT * FROM charge_sessions ORDER BY id")]
    labels = {s["id"]: str(s["id"]) for s in rows}
    changed = [rows[0], dict(rows[1], cost_pauschale=10)]
    mixed, _ = _billing(db, "2026", "3", "CAR", changed, labels)
    assert mixed["mixed_rates"] and mixed["line_rates"][rows[1]["id"]] == 0.40
    billing, _ = _billing(db, "2026", "3", "CAR", rows, labels)
    assert list(billing["line_rates"].values()) == [0.34, 0.34]
    assert billing["flat_official"] and not billing["mixed_rates"]


@pytest.mark.parametrize("i", range(30))
def test_manual_energy_and_dependent_values_survive_rebuild(client, app_module, db, i):
    start = datetime(2026, 3, 1+i, 23, 30)
    original, corrected = 10 + i/2, 9 + i/4
    price = 0.25 if i%2 else None
    meter(db, start, original, price=price)
    app_module.rebuild_charge_sessions(db)
    sid = db.execute("SELECT id FROM charge_sessions").fetchone()[0]
    assert client.post(f"/api/charge/sessions/{sid}", json={"total_kwh": corrected, "odometer": 410+i}).status_code == 200
    for since in (start.isoformat(), None):
        app_module.rebuild_charge_sessions(db, since=since)
        row = db.execute("SELECT * FROM charge_sessions").fetchone()
        assert row["total_kwh"] == corrected
        assert row["odometer"] == 410+i
        assert row["avg_kw"] == corrected
        assert row["cost_pauschale"] == pytest.approx(corrected * 0.34)
        assert db.execute("SELECT SUM(kwh) FROM charge_readings").fetchone()[0] == original
        if price is None:
            assert row["cost_diff"] is row["cost_tibber"] is None
        else:
            assert row["cost_tibber"] == original * price
            assert row["cost_diff"] == pytest.approx(corrected * 0.34 - original * price)


@pytest.mark.parametrize("i", range(30))
def test_plate_references_and_trash_survive_rebuilds(client, app_module, db, i):
    import vehicle_trash
    meter(db, datetime(2026, 1, i+1, 16, 0), 5+i)
    app_module.rebuild_charge_sessions(db)
    db.execute("INSERT INTO user_notes (user_id,vehicle_plate) VALUES (1,'CAR')")
    db.execute("INSERT INTO bms_points (plate,created_at,disp_soc,can_soc) VALUES ('CAR','2026-01-01',30,28)")
    db.commit()
    plate = f"EV {100+i}"
    assert client.post("/api/vehicles/1", json={"plate": plate}).status_code == 200
    app_module.rebuild_charge_sessions(db)
    assert db.execute("SELECT SUM(total_kwh) FROM charge_sessions WHERE vehicle_plate=?", (plate,)).fetchone()[0] == 5+i
    assert [r[0] for r in db.execute("SELECT plate FROM vehicles")] == [plate]
    assert db.execute("SELECT plate FROM bms_points").fetchone()[0] == plate
    assert db.execute("SELECT vehicle_plate FROM user_notes").fetchone()[0] == plate
    assert client.delete("/api/vehicles/1").status_code == 200
    app_module.rebuild_charge_sessions(db)
    assert not db.execute("SELECT * FROM vehicles").fetchall()
    tid = db.execute("SELECT id FROM vehicle_trash").fetchone()[0]
    assert vehicle_trash.restore(db, tid) is None
    assert db.execute("SELECT plate FROM vehicles WHERE id=1").fetchone()[0] == plate


@pytest.mark.parametrize("i", range(30))
def test_trashed_vehicle_is_not_recreated_by_unrelated_readings(client, app_module, db, i):
    meter(db, datetime(2026, 1, i+1, 17), 5+i)
    app_module.rebuild_charge_sessions(db)
    assert client.delete("/api/vehicles/1").status_code == 200
    meter(db, datetime(2026, 3, i+1, 17), 8+i, "CAR2")
    app_module.rebuild_charge_sessions(db)
    assert [r[0] for r in db.execute("SELECT plate FROM vehicles")] == ["CAR2"]
    tid = db.execute("SELECT id FROM vehicle_trash").fetchone()[0]
    assert client.post(f"/api/vehicles/trash/{tid}/restore").status_code == 200
    assert tuple(db.execute("SELECT plate,device FROM vehicles WHERE id=1").fetchone()) == ("CAR", "car")


@pytest.mark.parametrize("plate,code", [(" ",400), (None,400), ("CAR2",409)])
def test_bad_plate_does_not_change_vehicle(client, db, plate, code):
    db.execute("INSERT INTO vehicles (plate) VALUES ('CAR2')")
    db.commit()
    assert client.post("/api/vehicles/1", json={"plate": plate, "name": "Changed"}).status_code == code
    assert tuple(db.execute("SELECT plate,name FROM vehicles WHERE id=1").fetchone()) == ("CAR", None)


@pytest.mark.parametrize("stamp", ["", None, "2026-03-30", "invalid"])
def test_external_needs_start_time(client, db, stamp):
    response = client.post("/api/charge/external", json={"vehicle_plate": "CAR", "kwh": 2, "timestamp": stamp})
    assert response.status_code == 400
    assert not db.execute("SELECT * FROM charge_sessions").fetchall()


@pytest.mark.parametrize("i", range(30))
def test_billed_data_locked_across_time_boundaries(client, app_module, db, i):
    # Late tail of the session is just inside the open month.
    start = datetime(2026, 1, 31, 23, 15+i)
    meter(db, start, 8+i)
    app_module.rebuild_charge_sessions(db)
    stamp = start.isoformat()
    db.execute("""INSERT INTO charge_sessions
        (start_time, vehicle_plate, is_external, session_number, total_kwh)
        VALUES (?, 'CAR', 1, 'TM-9', 11)""", (stamp,))
    freeze(db, "2026-01-31")
    def snapshot():
        return [db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                for table in ("charge_sessions", "charge_readings", "vehicles")]
    before = snapshot()
    routes = [
        ("POST", "charge/readings/4?rebuild=0", {"kwh": 7}),
        ("DELETE", "charge/readings/1", {}),
        ("PUT", "charge/readings", {"timestamp": stamp, "vehicle_plate": "CAR", "kwh": 3}),
        ("POST", "charge/sessions/1", {"total_kwh": 10}),
        ("POST", "charge/sessions/1/location", {"location_name": "Garage"}),
        ("POST", "charge/sessions/batch-location", {"ids": [1], "location_name": "Garage"}),
        ("POST", "charge/sessions/batch-vehicle", {"ids": [1], "vehicle_plate": "CAR"}),
        ("DELETE", "charge/sessions/2", {}),
        ("POST", "charge/external", {"timestamp": stamp, "vehicle_plate": "CAR", "kwh": 8}),
        ("POST", "vehicles/1", {"plate": "NEW"}),
        ("POST", "charges/delete-range", {"from": 1, "to": 4}),
        ("POST", "admin/teslamate/charges-reassign", {"from_plate": "CAR", "to_plate": "NEW"}),
    ]
    for method, route, payload in routes:
        response = client.open("/api/" + route, method=method, json=payload)
        assert response.status_code == 409 and response.get_json()["error"], route
        assert snapshot() == before
    for route in ("recalc", "rebuild", "readings/dedup", "readings/relink"):
        assert client.post("/api/charge/" + route).status_code == 200
        assert snapshot() == before


@pytest.mark.parametrize("i", range(30))
def test_teslamate_interval_overlaps_wallbox_but_not_adjacent_session(client, app_module, db, i):
    import import_job
    start = datetime(2026, 3, 1+i, 23, 30)
    meter(db, start, 8+i)
    app_module.rebuild_charge_sessions(db)
    sid = db.execute("SELECT id FROM charge_sessions").fetchone()[0]
    end = start + timedelta(hours=1)
    def duplicate(begin, stop):
        return import_job.find_duplicate_charge(db, "CAR", begin.isoformat(), stop.isoformat())
    assert duplicate(end, end + timedelta(hours=1)) is None
    assert duplicate(start - timedelta(minutes=45+i), start + timedelta(minutes=5)) == sid
    assert duplicate(start + timedelta(minutes=25+i), start + timedelta(hours=2)) == sid


def test_receipt_with_same_energy_as_estimate_is_not_skipped(client, app_module, db):
    t = parked(db, 0)
    assert detect(app_module, db) == 1
    receipt = {"vehicle_plate": "CAR", "kwh": 16, "cost_total": 7.89, "timestamp": t.isoformat()}
    assert client.post("/api/charge/external", json=receipt).status_code == 200
    assert client.post("/api/charge/external", json=receipt).get_json()["duplicate"]
    assert detect(app_module, db) == 0
    assert [r[0] for r in db.execute("SELECT cost_total FROM charge_sessions")] == [7.89]


def test_billed_trip_gap_never_generates_an_estimate(client, app_module, db):
    start = parked(db, 0)
    freeze(db, start.date().isoformat())
    assert detect(app_module, db) == 0
    assert not db.execute("SELECT 1 FROM charge_sessions").fetchone()


def test_small_billed_reading_preserves_the_official_tariff(client, db, app_module):
    from blueprints.charge_statement import _billing
    for day, energy in ((3, 0.303), (5, 40)):
        db.execute("INSERT INTO charge_readings (timestamp, vehicle_plate, kwh) VALUES (?, 'CAR', ?)",
                   (f"2026-03-{day:02d}T16:00:00", energy))
    app_module.rebuild_charge_sessions(db)
    freeze(db, "2026-03-31")
    rows = [dict(r) for r in db.execute("SELECT * FROM charge_sessions")]
    amounts = [r["cost_pauschale"] for r in rows]
    billing, _ = _billing(db, "2026", "3", "CAR", rows, {r["id"]: str(r["id"]) for r in rows})
    assert billing["flat_official"] and not billing["mixed_rates"]
    assert list(billing["line_rates"].values()) == pytest.approx([0.34, 0.34])
    assert [r["cost_pauschale"] for r in rows] == amounts


def test_locked_duplicate_is_reported_without_repair(client, app_module, db):
    t = parked(db, 3)
    detect(app_module, db)
    meter(db, t + timedelta(minutes=45), 21)
    # Represent a pre-existing duplicate with one linked meter and one estimate.
    mid = db.execute("""INSERT INTO charge_sessions
        (vehicle_plate,start_time,end_time,total_kwh,location_name)
        VALUES ('CAR',?,?,21,'Garage')""", ((t + timedelta(minutes=45)).isoformat(),
                                           (t + timedelta(minutes=105)).isoformat())).lastrowid
    db.execute("UPDATE charge_readings SET session_id=?", (mid,))
    freeze(db, (t + timedelta(days=1)).date().isoformat())
    before = db.execute("SELECT * FROM charge_sessions ORDER BY id").fetchall()
    app_module.rebuild_charge_sessions(db)
    detect(app_module, db)
    body = client.get("/api/charge/gaps").get_json()
    assert len(body["billed_overlaps"]) == 1
    conflict = body["billed_overlaps"][0]
    assert (conflict["plate"], conflict["other_id"], conflict["other_kwh"]) == ("CAR", mid, 21)
    assert db.execute("SELECT * FROM charge_sessions ORDER BY id").fetchall() == before


def test_freeze_protects_bill_method_and_home_classification(client, db):
    db.execute("""INSERT INTO charge_sessions (vehicle_plate,is_external,start_time,total_kwh,location_name)
        VALUES ('CAR',1,'2026-01-17T17:00:00',16,'Garage')""")
    freeze(db, "2026-01-31")
    bill = {"ym": "2026-01", "amount": "40", "kwh": "120"}
    assert client.post("/api/charge/electricity-bill", json=bill).status_code == 409
    assert client.post("/api/charge/electricity-bill", json=dict(bill, ym="2026-02")).status_code == 200
    assert client.post("/api/charge/billing-method", json={"year": 2026, "method": "actual"}).status_code == 409
    assert client.post("/api/charge/billing-method", json={"year": 2027, "method": "actual"}).status_code == 200
    assert client.post("/api/charge/locations/1", json={"is_home": False}).status_code == 409
    assert client.post("/api/charge/locations/1", json={"name": "Moved"}).status_code == 409
    assert client.delete("/api/charge/locations/1").status_code == 409
    assert tuple(db.execute("SELECT name,is_home FROM charge_locations").fetchone()) == ("Garage", 1)


def test_frozen_meter_repairs_and_imports_do_not_change_any_row(client, db, monkeypatch):
    import config
    import detector
    for _ in range(2):
        db.execute("""INSERT INTO charge_readings (timestamp, vehicle_plate, meter_start, meter_end, kwh, session_id)
                      VALUES ('2026-03-26T14:00:00','CAR',51,52,1,71)""")
    freeze(db, "2026-03-31")
    before = db.execute("SELECT * FROM charge_readings").fetchall()
    assert client.post("/api/charge/readings/dedup").status_code == 409
    assert client.post("/api/charge/readings/relink").get_json()["blocked"]
    monkeypatch.setattr(config, "CHARGE_WEBHOOK_TOKEN", "test-token")
    assert client.post("/api/charge/reading", json={"timestamp": "2026-03-31T12:15:00Z", "vehicle": "CAR", "kwh": 2},
                       headers={"Authorization": "Bearer test-token"}).status_code == 409
    csv = b"Datum,Auto,Verbrauch_kWh\n2026-03-04T10:00:00,CAR,2.50\n"
    body = client.post("/api/charge/import", data={"file": (io.BytesIO(csv), "meter.csv")}).get_json()
    assert body["skipped"] == 1 and body["errors"]
    detector.cleanup_db(db)
    assert db.execute("SELECT * FROM charge_readings").fetchall() == before


def test_manual_estimate_correction_and_location_survive_meter(client, app_module, db):
    start = parked(db, 2)
    assert detect(app_module, db) == 1
    sid = db.execute("SELECT id FROM charge_sessions").fetchone()[0]
    assert client.post(f"/api/charge/sessions/{sid}", json={"total_kwh": 21}).status_code == 200
    assert client.post(f"/api/charge/sessions/{sid}/location", json={"location_name": "Park"}).status_code == 200
    meter(db, start + timedelta(minutes=30), 19)
    app_module.rebuild_charge_sessions(db)
    detect(app_module, db)
    row = db.execute("SELECT total_kwh,location_name FROM charge_sessions WHERE id=?", (sid,)).fetchone()
    assert tuple(row) == (21, "Park")


def test_rename_keeps_split_undo_and_bridge_links(client, app_module, db):
    meter(db, datetime(2026, 3, 5, 10), 8)
    app_module.rebuild_charge_sessions(db)
    r = client.post("/api/charge/sessions/1/split", json={"at": ["2026-03-05T10:30:00"]})
    assert r.status_code == 200
    db.execute("""INSERT INTO charge_session_bridges (vehicle_plate,from_ts,to_ts,label)
        VALUES ('CAR','2026-01-01','2026-02-01','old')""")
    db.commit()
    assert client.post("/api/vehicles/1", json={"plate": "NEW"}).status_code == 200
    assert client.post("/api/charge/sessions/1/unsplit").status_code == 200
    for table in ("charge_session_bridges", "charge_readings", "charge_sessions"):
        assert [r[0] for r in db.execute(f"SELECT DISTINCT vehicle_plate FROM {table}")] == ["NEW"]
