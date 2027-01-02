"""Reject malformed API values before they can change stored state."""
import io
from unittest.mock import Mock

import pytest

import two_vehicles as tv

AT = "2027-01-03T10:00:00"


@pytest.fixture
def client(app_module, db, monkeypatch):
    tv.offline(monkeypatch)
    tv.fill(db)
    # Import geocoding runs after the response. It must not outlive this test database.
    monkeypatch.setattr("blueprints.trips.threading", Mock())
    monkeypatch.setattr(app_module.config, "CHARGE_WEBHOOK_TOKEN", "test-token")
    monkeypatch.setattr(app_module.config, "ENABLE_DEBUG", True)
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    return tv.client(app_module, tv.ADMIN)


@pytest.mark.parametrize("endpoint", [
    "daterange", "user/default-vehicle", "user/active-vehicle", "notes", "notes/1",
    "analysis/purpose-groups", "locations", "locations/1", "locations/suggestions/dismiss",
    "locations/suggestions/restore", "route-rules", "vehicles", "vehicles/1", "operators", "operators/1",
    "charge/locations", "charge/locations/1", "charge/tariffs", "charge/readings/101", "charge/sessions/103",
    "charge/sessions/103/location", "charge/sessions/batch-location", "charge/sessions/batch-vehicle",
    "charge/sessions/merge", "charge/sessions/101/split", "charge/billed-until", "charge/session-start",
    "charge/rebuild", "charge/external", "charge/electricity-bill", "charge/billing-method",
    "trips/101", "trips/batch", "trips/merge", "trips/delete-range", "trips/101/split", "journeys",
    "journeys/1", "journeys/1/shares", "profile/preferences", "admin/diagnostics/ack", "exports/package",
    "route/send", "route/prefs", "admin/users", "settings", "purpose-meta", "preset-values",
])
def test_mutations_require_a_json_object(client, endpoint):
    method = "PUT" if endpoint == "notes/1" else "POST"
    r = client.open("/api/" + endpoint, method=method, base_url=tv.BASE, json=[1])
    assert r.status_code == 400


@pytest.mark.parametrize("payload", ["null", "true", "42", '"word"', "[]", "{"])
def test_bad_body_does_not_clear_cutoff(client, db, payload):
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('charge_billed_until','2026-03-31')")
    db.commit()
    r = client.post("/api/charge/billed-until", base_url=tv.BASE, data=payload, content_type="application/json")
    assert r.status_code == 400
    assert db.execute("SELECT value FROM settings WHERE key='charge_billed_until'").fetchone()[0] == "2026-03-31"


@pytest.mark.parametrize("endpoint, body", [
    ("user/default-vehicle", {"vehicle_id": "car"}),
    ("user/active-vehicle", {"vehicle_id": {}}),
    ("locations/suggestions/dismiss", {"lat": "north", "lon": 12}),
    ("locations/suggestions/restore", {"lat": 49, "lon": "inf"}),
    ("charge/tariffs", {"valid_from": "2027-01-01", "pauschale_kwh": "invalid"}),
    ("charge/locations", {"name": "X", "lat": 48, "lon": 12, "operator_id": "invalid"}),
    ("charge/locations/1", {"operator_id": "invalid"}),
    ("charge/readings/109", {"meter_end": "invalid"}),
    ("charge/readings/109", {"kwh": "NaN"}),
    ("charge/sessions/103", {"odometer": "invalid"}),
    ("charge/sessions/103", {"cost_total": "inf"}),
    ("charge/external", {"timestamp": AT, "vehicle_plate": tv.PLATE1, "kwh": "bad"}),
    ("charge/external", {"timestamp": AT, "vehicle_plate": {"id": 1}, "kwh": 2}),
    ("charge/external", {"timestamp": AT, "vehicle_plate": tv.PLATE1, "kwh": "NaN"}),
    ("charge/session-start", {"value": "invalid"}),
    ("charge/session-start", {"value": 1.5}),
    ("charge/session-start", {"value": 2**64}),
    ("charge/session-start", {"value": True}),
    ("vehicles", {"plate": "TEST", "battery_capacity_kwh": "Infinity"}),
    ("vehicles/1", {"battery_capacity_kwh": "NaN"}),
    ("trips/batch", {"ids": [{"id": 101}], "purpose": "Trip"}),
    ("trips/merge", {"ids": [101, {}]}),
    ("route/send", {"id": {"id": 8}}),
    ("admin/diagnostics/ack", {"key": "sample", "id": {}}),
    ("admin/diagnostics/trip/101", {"odo_start": "NaN"}),
    ("admin/diagnostics/trip/101", {"odo_end": "inf"}),
    ("purpose-meta", {"name": "Sample", "is_main": "invalid"}),
    ("purpose-meta", {"name": "Sample", "is_private": "invalid"}),
    ("charge/sessions/batch-vehicle", {"ids": [{}], "vehicle_plate": tv.PLATE1}),
    ("trips/delete-range", {"from": {}, "to": 2}),
    ("charges/delete-range", {"from": {}, "to": 2}),
    ("admin/gaps", {"vehicle": tv.PLATE1, "from_km": 10, "to_km": 20,
                    "start_time": AT, "end_time": "2027-01-03T11:00:00", "splits": [{"km": "nan"}]}),
    ("charge/readings/109", {"timestamp": "2027-02-31T12:00:00"}),
    ("charge/sessions/103", {"start_time": "2027-02-31T12:00:00"}),
    ("charge/sessions/103", {"start_time": "20270103T120000"}),
    ("charge/sessions/103", {"start_time": "2027-01-03!12:00:00"}),
    ("journeys/1", {"date_from": "2027-02-31"}),
    ("journeys", {"title": "Short", "date_from": "2027-02-31", "date_to": "2027-03-15"}),
    ("charge/tariffs", {"valid_from": "2027-02-31", "pauschale_kwh": .4}),
    ("charge/external", {"timestamp": AT, "vehicle_plate": tv.PLATE1, "kwh": 2, "soc_start": "NaN"}),
    ("charge/external", {"timestamp": AT, "vehicle_plate": tv.PLATE1, "kwh": 2, "soc_end": "inf"}),
    ("charge/sessions/101/split", {"at": 3}),
    ("charge/rebuild", {"since": {"day": 7}}),
    ("route-rules", {"from_location_id": {"id": 2}, "purpose": "Home"}),
    ("journeys/1", {"excluded_ids": [{}]}),
    ("journeys/1", {"trip_ids": [{}]}),
    ("admin/gaps", {"vehicle": tv.PLATE1, "splits": [1]}),
    ("admin/gaps", {"vehicle": tv.PLATE1, "prev": {"id": {"id": 1}}, "splits": [{"km": 2}]}),
    ("admin/gaps", {"vehicle": tv.PLATE1, "splits": [{"km": 2}], "charges": ["invalid"]}),
])
def test_bad_numbers_and_ids(client, endpoint, body):
    assert client.post("/api/" + endpoint, json=body, base_url=tv.BASE).status_code == 400


@pytest.mark.parametrize("field, value", [
    ("kwh", "NaN"), ("kwh", float("nan")), ("kwh", "inf"), ("kwh", "invalid"),
    ("meter_start", []), ("meter_end", "inf"), ("odometer", "NaN"), ("tibber_price", "NaN"),
    ("tibber_grundgebuehr", "invalid"), ("soc", "nan"),
])
def test_bad_values_are_never_saved_as_readings(client, db, field, value):
    count = db.execute("SELECT COUNT(*) FROM charge_readings").fetchone()[0]
    body = {"kwh": 2, "timestamp": AT, "vehicle": tv.PLATE1, "vehicle_plate": tv.PLATE1, field: value}
    put = client.put("/api/charge/readings", json=body, base_url=tv.BASE)
    hook = client.post("/api/charge/reading", json=body, base_url=tv.BASE,
                       headers={"Authorization": "Bearer test-token"})
    assert (put.status_code, hook.status_code) == (400, 400)
    assert db.execute("SELECT COUNT(*) FROM charge_readings").fetchone()[0] == count


def test_bad_body_still_requires_authorization(client, app_module):
    assert client.post("/api/charge/reading", json=["oops"], base_url=tv.BASE).status_code == 401
    driver = tv.client(app_module, tv.DRIVER)
    assert driver.post("/api/charge/session-start", json=["oops"], base_url=tv.BASE).status_code == 403
    assert driver.post("/api/trips/201", json=["oops"], base_url=tv.BASE).status_code == 404


@pytest.mark.parametrize("url", ["/trips", "/trips/visits", "/charges"])
def test_invalid_date_preserves_previous_picker(client, url):
    period = {"from": "2026-07-01", "to": "2026-07-31"}
    assert client.post("/api/daterange", json=period, base_url=tv.BASE).status_code == 200
    assert client.get(url + "?from=2026-02-31&to=2026-07-11", base_url=tv.BASE).status_code == 400
    assert client.get("/api/daterange", base_url=tv.BASE).get_json() == period
    assert client.get(url, base_url=tv.BASE).status_code == 200


@pytest.mark.parametrize("url", [
    "/charges/print?year=2027&month=13", "/charges/print?year=2027&month=invalid",
    "/charges/print?year=invalid&month=1", "/debug?hours=oops", "/api/admin/scan-debug?hours=oops",
    "/api/charge/gaps?min_kwh=NaN", "/api/admin/gaps?min_km=NaN",
    "/api/admin/diagnostics/log?limit=invalid", "/debug?from=2027-02-30",
])
def test_numeric_query_fields(client, url):
    assert client.get(url, base_url=tv.BASE).status_code == 400


@pytest.mark.parametrize("url, csv", [
    ("/api/import", "Datum,Uhrzeit Start,Uhrzeit Ende,Außen Temp\n03.01.2027,10:00,11:00,5\n"),
    ("/api/charge/import", "Datum,Auto,Verbrauch_kWh,Notiz\n2027-01-03T12:15:00,AB-C 11,2,Größe\n"),
])
def test_excel_csv(client, url, csv, monkeypatch):
    monkeypatch.setattr("threading.Thread", Mock())
    def upload(raw):
        return client.post(url, data={"file": (io.BytesIO(raw), "test.csv")}, base_url=tv.BASE)

    r = upload(csv.encode("cp1252"))
    assert r.status_code == 200 and r.get_json()["imported"] == 1
    assert upload(csv.encode("utf-8-sig")).get_json()["imported"] == 0


@pytest.mark.parametrize("url", ["/api/import", "/api/charge/import"])
def test_undecodable_csv(client, url):
    r = client.post(url, data={"file": (io.BytesIO(b"\x81"), "test.csv")}, base_url=tv.BASE)
    assert r.status_code == 400
    assert "UTF-8" in r.get_json()["error"] and "1252" in r.get_json()["error"]


@pytest.mark.parametrize("extra", ["<ele/>", "<speed/>", "<time/>"])
def test_gpx_accepts_blank_optional_fields(client, db, extra):
    data = f"""<gpx><trk><trkseg><trkpt lat="47.8" lon="11.1">{extra}</trkpt>
        <trkpt lat="47.9" lon="11.2"><time>2027-01-03T12:30:00Z</time></trkpt></trkseg></trk></gpx>"""
    r = client.post("/api/gpx-import", base_url=tv.BASE,
                    data={"vehicle": tv.PLATE1, "file": (io.BytesIO(data.encode()), "trip.gpx")})
    assert r.status_code == 200 and r.get_json()["imported"] == 1
    assert db.execute("SELECT elevation, speed FROM gpx_waypoints WHERE seq=0").fetchone()[:] == (None, None)


@pytest.mark.parametrize("bad", ["NaN", "north", "1e999", "91"])
def test_bad_trip_csv_measurement_rolls_back_the_whole_file(client, db, bad):
    csv = f"Datum,Uhrzeit Start,Uhrzeit Ende,Start LAT\n03.01.2027,10:00,11:00,48.1\n04.01.2027,10:00,11:00,{bad}\n"
    trips = db.execute("SELECT COUNT(*) FROM trips").fetchone()[0]
    r = client.post("/api/import", base_url=tv.BASE, data={"file": (io.BytesIO(csv.encode()), "trips.csv")})
    assert r.status_code == 400
    assert db.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == trips


@pytest.mark.parametrize("bad", ['lon="11"', 'lat="nan" lon="11"', 'lat="49" lon="181"'])
def test_bad_gpx_points_cannot_create_a_trip(client, db, bad):
    data = f'<gpx><trk><trkseg><trkpt {bad}/><trkpt lat="47" lon="11"/></trkseg></trk></gpx>'
    r = client.post("/api/gpx-import", base_url=tv.BASE,
                    data={"vehicle": tv.PLATE1, "file": (io.BytesIO(data.encode()), "points.gpx")})
    assert r.status_code == 400
    assert not db.execute("SELECT id FROM trips WHERE is_gpx=1").fetchone()


@pytest.mark.parametrize("body", [
    {}, {"wrong": ""}, {"value": None}, {"value": []}, {"value": 20270101}, {"value": " "},
    {"value": "2027-02-29"}, {"value": "2027-01-01 ignored"}, {"value": "9999-12-31"},
])
def test_billing_cutoff_only_changes_for_an_explicit_date_or_clear(client, db, body):
    path = "/api/charge/billed-until"
    def post(data):
        return client.post(path, base_url=tv.BASE, json=data)
    def cutoff():
        return db.execute("SELECT value FROM settings WHERE key='charge_billed_until'").fetchone()[0]
    assert post({"value": "2026-11-30"}).status_code == 200 and cutoff() == "2026-11-30"
    assert post(body).status_code == 400
    assert cutoff() == "2026-11-30"
    assert post({"value": ""}).status_code == 200 and cutoff() == ""


def test_invalid_day_from_an_old_session_does_not_break_visits(client):
    from datetime import datetime
    with client.session_transaction(base_url=tv.BASE) as state:
        state.update(date_from="0001-01-01", date_to="9999-12-31", date_set_at=datetime.now().isoformat())
    assert client.get("/trips/visits", base_url=tv.BASE).status_code == 200
    assert client.get("/api/daterange", base_url=tv.BASE).get_json()["from"] != "0001-01-01"


def test_invalid_charge_csv_date_is_reported_without_writing(client, db):
    count = db.execute("SELECT COUNT(*) FROM charge_readings").fetchone()[0]
    csv = b"Datum,Auto,Verbrauch_kWh\n2027-02-30T12:15:00,AB-C 11,2\n"
    r = client.post("/api/charge/import", base_url=tv.BASE, data={"file": (io.BytesIO(csv), "charge.csv")})
    assert r.status_code == 200 and r.get_json()["errors"] and r.get_json()["imported"] == 0
    assert db.execute("SELECT COUNT(*) FROM charge_readings").fetchone()[0] == count


@pytest.mark.parametrize("operation", [
    "day-compare", "charges-list", "charges-import/start", "import/start",
])
@pytest.mark.parametrize("data", [
    {"car_id": float("inf")}, {"car_id": 1, "plate": {"id": 7}},
])
def test_bad_import_arguments(client, monkeypatch, operation, data):
    from blueprints import admin
    monkeypatch.setattr(admin.teslamate_import, "is_configured", lambda: True)
    response = client.post("/api/admin/teslamate/" + operation, base_url=tv.BASE, json=data)
    assert response.status_code == 400


@pytest.mark.parametrize("path, data", [
    ("user/2fa/disable", {"user_id": float("inf")}),
    ("admin/charge-efficiency", {"percent": 10**400}),
    ("journeys/available-trips?journey=18446744073709551616", None),
])
def test_out_of_range_numbers(client, path, data):
    response = client.open("/api/" + path, method="GET" if data is None else "POST",
                           base_url=tv.BASE, json=data)
    assert response.status_code == 400


@pytest.mark.parametrize("lat, lon, expected", [
    ("NaN", "0", 400), ("0", "inf", 400), ("91", "0", 400),
    ("0", "-181", 400), ("-90", "180", 200),
])
def test_coordinate_limits_before_lookup(client, monkeypatch, lat, lon, expected):
    from blueprints import admin
    lookup = Mock(return_value=("Test", "AT"))
    monkeypatch.setattr(admin.geo, "reverse_geocode", lookup)
    response = client.get("/api/reverse-geocode", base_url=tv.BASE, query_string={"lat": lat, "lon": lon})
    assert response.status_code == expected
    if expected == 200:
        lookup.assert_called_once_with(float(lat), float(lon))
    else:
        lookup.assert_not_called()
