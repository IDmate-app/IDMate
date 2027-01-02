"""Preservation of trip data on merge, split, import and rescan."""

import io
from datetime import datetime
from unittest.mock import MagicMock

import pytest

import detector
import fahrtenbuch


@pytest.fixture
def admin(app_module, db, monkeypatch):
    db.execute("INSERT INTO vehicles (id,plate,device,battery_capacity_kwh) VALUES (1,'EV1','car',80)")
    db.execute("INSERT INTO users (id,username,password_hash,is_admin,active_vehicle_id) VALUES (1,'test','x',1,1)")
    db.commit()
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as client:
        with client.session_transaction() as s:
            s["_user_id"] = "1"
        yield client


def trip(hour, note=""):
    return dict(device="car", start_time=f"2026-07-14T{hour:02d}:00:00", end_time=f"2026-07-14T{hour:02d}:45:00",
                note=note, start_lat=50, start_lon=9, end_lat=50.1, end_lon=9.1, kw_start=None, kw_end=None,
                odo_start=1000, odo_end=1020, distance_km=20, energy_kwh=4, consumption=20, soc_start=80, soc_end=75)


def insert(db, row):
    db.execute(f"INSERT INTO trips ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", list(row.values()))
    db.commit()


def test_gpx_merge_and_split_preserve_route_and_notes(admin, db):
    for i, hour in enumerate((10, 12), 1):
        insert(db, dict(trip(hour, f"Note {i}"), is_gpx=1))
        for seq, minute in enumerate((0, 15, 30, 45)):
            db.execute("INSERT INTO gpx_waypoints(trip_id,seq,timestamp,lat,lon) VALUES (?,?,?,?,?)",
                       (i, seq, f"2026-07-14T{hour-2:02d}:{minute:02d}:00Z", 50 + .01 * seq, 9))
    db.commit()
    assert admin.post("/api/trips/merge", json={"ids": [2, 1]}).status_code == 200
    merged, = db.execute("SELECT * FROM trips")
    assert merged["is_gpx"] and merged["note"] == "Note 1\nNote 2"
    path = f"/api/trips/{merged['id']}"
    assert len(admin.get(path + "/route").json["points"]) == 8
    assert admin.post(path + "/split", json={"at": "2026-07-14T08:30:00Z"}).status_code == 200
    a, b = db.execute("SELECT * FROM trips ORDER BY start_time")
    assert a["end_time"] == b["start_time"] == "2026-07-14T10:30:00"
    assert [r[0] for r in db.execute("SELECT count(*) FROM gpx_waypoints GROUP BY trip_id ORDER BY trip_id")] == [3, 5]


def test_charge_during_break_blocks_merge_only_for_its_vehicle(admin, db):
    insert(db, trip(8, "one"))
    insert(db, trip(10, "two"))
    db.execute("INSERT INTO charge_sessions(vehicle_plate,start_time,end_time,total_kwh) "
               "VALUES ('EV1','2026-07-14T09:00:00','2026-07-14T09:30:00',5)")
    db.commit()
    assert admin.post("/api/trips/merge", json={"ids": [1, 2]}).status_code == 409
    assert [r[0] for r in db.execute("SELECT note FROM trips ORDER BY id")] == ["one", "two"]
    db.execute("UPDATE charge_sessions SET vehicle_plate='EV2'")
    db.commit()
    assert admin.post("/api/trips/merge", json={"ids": [1, 2]}).status_code == 200


def test_private_gap_does_not_disclose_places_or_notes(admin, db):
    db.execute("INSERT OR REPLACE INTO purpose_meta (name, is_private) VALUES ('Privat',1)")
    for hour, odo in [(8, 1000), (10, 1020), (12, 1052)]:
        insert(db, dict(trip(hour, "secret"), purpose="Privat", start_address="secret", odo_start=odo, odo_end=odo+20))
    report = fahrtenbuch.monat_daten(db, "car", 2026, 7)
    assert [r["art"] for r in report["rows"]] == ["privat", "luecke", "privat"]
    assert report["summen"]["luecken"] == 12 and report["summen"]["privat"] == 60
    assert "secret" not in str(report["rows"])


def test_midnight_and_invalid_csv_rows(admin, db):
    content = b"Datum,Uhrzeit Start,Uhrzeit Ende\n31.12.2025,23:45,00:15\n"

    def upload(data):
        return admin.post("/api/import", data={"file": (io.BytesIO(data), "trips.csv")})

    bad = upload(content + b"02.01.2026,03:00,25:00\n")
    assert bad.status_code == 400 and "3" in bad.json["error"]
    assert not db.execute("SELECT 1 FROM trips").fetchone()
    assert upload(content).json["imported"] == 1
    assert upload(content).json["skipped"] == 1
    assert db.execute("SELECT end_time FROM trips").fetchone()[0] == "2026-01-01T00:15:00"
    # a trip within one minute is short, not wrong
    assert upload(content + b"02.01.2026,03:00,03:00\n").json == {"ok": True, "imported": 1, "skipped": 1}


def test_odd_kilometre_between_private_trips_stays_one_line(admin, db):
    db.execute("INSERT OR REPLACE INTO purpose_meta (name, is_private) VALUES ('Privat',1)")
    for hour, odo in [(8, 1000), (10, 1021)]:
        insert(db, dict(trip(hour), purpose="Privat", odo_start=odo, odo_end=odo + 20))
    rows = fahrtenbuch.monat_daten(db, "car", 2026, 7)["rows"]
    assert [(r["art"], r["odo_start"], r["odo_end"]) for r in rows] == [("privat", 1000, 1041)]


@pytest.mark.parametrize("day,hours", [("2026-03-29", 23), ("2026-10-25", 25)])
def test_rescan_and_gpx_use_same_local_day(admin, monkeypatch, day, hours):
    client = MagicMock()
    api = client.query_api.return_value
    api.query.return_value = []
    monkeypatch.setattr(detector, "get_influx", lambda: client)
    assert admin.post("/api/admin/rescan", json={"date_from": day, "date_to": day}).status_code == 200
    admin.get(f"/export/gpx?from={day}&to={day}")
    ranges = [call.args[0].split("range(start: ")[1].split(")")[0] for call in api.query.call_args_list]
    assert len(ranges) == 2 and ranges[0] == ranges[1]
    begin, end = [datetime.fromisoformat(x.replace("Z", "+00:00")) for x in ranges[0].split(", stop: ")]
    assert (end - begin).total_seconds() == 3600 * hours


def test_rescan_skips_overlap_and_rolls_back_both_tables(admin, db, monkeypatch):
    insert(db, trip(8, "keep"))
    saved = dict(db.execute("SELECT * FROM trips").fetchone())
    monkeypatch.setattr(detector, "get_influx", MagicMock())
    monkeypatch.setattr(detector, "query_drive_data", MagicMock(return_value=[{}]))
    monkeypatch.setattr(detector, "expand_rows", lambda rows: rows)
    monkeypatch.setattr(detector, "detect_trips", lambda *a, **k: [
        dict(trip(8), end_time="2026-07-14T09:00:00"), trip(12)])
    charge = dict(device="car", start_time="2026-07-14T10:00:00", end_time="2026-07-14T10:30:00",
                  lat=50, lon=9, type="ac", soc_start=75, soc_end=80, energy_kwh=4, max_power_kw=11)
    monkeypatch.setattr(detector, "detect_charges", lambda *a, **k: [charge])
    url = "/api/admin/rescan"
    dates = {"date_from": "2026-07-14", "date_to": "2026-07-14"}
    db.execute("CREATE TRIGGER fail_write BEFORE INSERT ON charges BEGIN SELECT RAISE(ABORT, 'test'); END")
    db.commit()
    assert admin.post(url, json=dates).status_code == 500
    assert [dict(r) for r in db.execute("SELECT * FROM trips")] == [saved]
    assert not db.execute("SELECT * FROM charges").fetchone()
    db.execute("DROP TRIGGER fail_write")
    db.commit()
    for expected in [1, 0]:
        result = admin.post(url, json=dates).json
        assert result["trips_found"] == result["charges_found"] == expected
        assert result["deleted_trips"] == result["deleted_charges"] == 0
        assert dict(db.execute("SELECT * FROM trips WHERE id=1").fetchone()) == saved


@pytest.mark.parametrize("lat,lon,valid", [(0, 9, True), (51, 0, True), (0, 0, False)])
def test_single_zero_coordinate_is_valid(admin, db, app_module, lat, lon, valid):
    db.execute("INSERT INTO locations(name, lat, lon, radius_m) VALUES ('A', ?, ?, 200)", (lat, lon))
    assert bool(app_module.match_location(db, lat, lon)) == valid
    assert bool(detector.matching_locations(lat, lon, db=db)) == valid


def test_gpx_merge_orders_instants_across_offsets(admin, db):
    for hour in (10, 11):
        insert(db, dict(trip(hour), is_gpx=1))
    db.executemany("INSERT INTO gpx_waypoints(trip_id,seq,timestamp,lat,lon) VALUES (?,?,?,?,9)",
                   [(1, 0, "2026-07-14T10:00:00+02:00", 50),
                    (1, 1, "2026-07-14T10:45:00+02:00", 51),
                    (2, 0, "2026-07-14T09:00:00Z", 52),
                    (2, 1, "2026-07-14T09:45:00Z", 53)])
    db.commit()
    assert admin.post("/api/trips/merge", json={"ids": [2, 1]}).status_code == 200
    assert [r[0] for r in db.execute("SELECT lat FROM gpx_waypoints ORDER BY seq")] == [50, 51, 52, 53]


@pytest.mark.parametrize("source", ["wallbox", "car"])
def test_charge_during_break_with_mixed_timestamp_formats(admin, db, source):
    insert(db, trip(8))
    insert(db, dict(trip(10), start_time="2026-07-14 10:00:00"))
    if source == "wallbox":
        db.execute("INSERT INTO charge_sessions(vehicle_plate,start_time,end_time,total_kwh) "
                   "VALUES ('EV1','2026-07-14T08:45:00','2026-07-14T10:00:00',5)")
    else:
        db.execute("INSERT INTO charges(device,start_time,end_time,energy_kwh) "
                   "VALUES ('car','2026-07-14T08:45:00','2026-07-14T10:00:00',5)")
    db.commit()
    assert admin.post("/api/trips/merge", json={"ids": [2, 1]}).status_code == 409
    assert db.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 2


@pytest.mark.parametrize("lat,lon,valid", [(0, 9, True), (51, 0, True), (0, 0, False)])
def test_charge_rebuild_and_map_accept_a_single_zero(admin, db, app_module, lat, lon, valid):
    db.execute("INSERT INTO charge_locations(name,lat,lon,radius_m) VALUES ('Station',?,?,200)", (lat, lon))
    db.execute("INSERT INTO charge_sessions(vehicle_plate,start_time,end_time,total_kwh,is_external,lat,lon) "
               "VALUES ('EV1','2026-03-10T09:00:00','2026-03-10T10:00:00',14,1,?,?)", (lat, lon))
    db.commit()
    app_module.rebuild_charge_sessions(db)
    assert bool(db.execute("SELECT location_name FROM charge_sessions").fetchone()[0]) == valid
    html = admin.get("/charges/1").get_data(as_text=True)
    assert ('id="detailMap"' in html) == valid


def test_split_edges_and_deletions_survive_a_rescan(admin, db, monkeypatch):
    monkeypatch.setattr(detector, "get_influx", lambda *a, **k: None)
    original = trip(10)
    insert(db, dict(original, manual_fields="start"))
    result = admin.post("/api/trips/1/split", json={"at": "2026-07-14T10:15:00"})
    assert result.status_code == 200
    parts = result.json["ids"]
    for _ in range(2):
        detector.save_trips(db, [dict(original)])
    rows = db.execute("SELECT distance_km, manual_fields FROM trips ORDER BY start_time").fetchall()
    assert len(rows) == 2 and sum(r[0] for r in rows) == 20
    assert rows[0][1] == "end,start" and rows[1][1] == "start"
    assert admin.post("/api/trips/merge", json={"ids": parts}).status_code == 200
    merged, = db.execute("SELECT id, manual_fields FROM trips")
    assert merged["manual_fields"] == "start"
    assert admin.delete(f"/api/trips/{merged['id']}").status_code == 200
    detector.save_trips(db, [dict(original)])
    assert db.execute("SELECT count(*) FROM trips").fetchone()[0] == 0
    assert detector.save_trips(db, [dict(original)], insert_only=True) == 1
    assert db.execute("SELECT distance_km FROM trips").fetchone()[0] == 20
    assert db.execute("SELECT count(*) FROM deleted_trip_windows").fetchone()[0] == 0


def test_deleting_trip_of_inactive_vehicle_keeps_the_track(admin, db):
    db.execute("INSERT INTO vehicles (plate,device) VALUES ('EV2','second')")
    insert(db, dict(trip(9), device="second", is_gpx=1))
    db.execute("INSERT INTO gpx_waypoints(trip_id,seq,timestamp,lat,lon) VALUES (1,0,'2026-07-14T08:00:00Z',50,9)")
    db.commit()
    assert admin.delete("/api/trips/1").status_code == 404
    assert db.execute("SELECT count(*) FROM gpx_waypoints WHERE trip_id=1").fetchone()[0] == 1


def test_repeated_csv_with_minute_resolution_and_meter_intervals(admin, db, monkeypatch):
    monkeypatch.setattr(detector, "get_influx", lambda *a, **k: None)
    monkeypatch.setattr("geocoder.geocode_trips", lambda *a, **k: 0)
    insert(db, dict(trip(10), start_time="2026-07-14T10:00:27"))
    trips = ("created,Datum,Uhrzeit Start,Uhrzeit Ende,Start LAT,Start LON,Ende LAT,Ende LON,Start ODO,Ende ODO,Start SOC,Ende SOC,Aussen Temp\n"
             ",14.07.2026,10:00,10:45,,,,,1000,1020,,,\n")
    meter = ("Datum,Auto,Zaehlerstand_Anfang,Zaehlerstand_Ende,Verbrauch_kWh,Tibber_Preis_kWh,Tibber_Grundgebuehr_15m,Odometer\n"
             "2026-10-25T02:00:00,EV1,1,3,2,,,\n2026-10-25T02:00:00,EV1,3,5,2,,,\n"
             "2026-10-25T03:00:00,EV1,2,4,2,,,\n")
    for _ in range(2):
        for url, text in (("/api/import", trips), ("/api/charge/import", meter)):
            assert admin.post(url, data={"file": (io.BytesIO(text.encode()), "data.csv")}).status_code == 200
    assert db.execute("SELECT SUM(distance_km) FROM trips").fetchone()[0] == 20
    assert db.execute("SELECT SUM(kwh) FROM charge_readings").fetchone()[0] == 4
