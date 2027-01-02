"""A user with assigned vehicles sees and changes only these, on every route that takes an id, a plate or a vehicle."""
import io

import pytest

import two_vehicles as tv

RANGE = "from=2026-07-01&to=2026-07-31"
CSV = ("Datum,Auto,Zaehlerstand_Anfang,Zaehlerstand_Ende,Verbrauch_kWh,Tibber_Preis_kWh,Tibber_Grundgebuehr_15m,Odometer\n"
       f"2026-07-20 10:00:00,{tv.PLATE2},\"5000\",\"5010\",\"10\",,,\n")

# {v} vehicle id, {p} plate, {o} first record id of the vehicle
OF_VEHICLE = [
    "/charges/{o}", "/api/charge/sessions/{o}/readings", "/api/charge/sessions/{o}/curve", "/trips/{o}", "/api/trips/{o}/route",
    "/api/trips/{o}/chart-data", "/api/trips/{o}/split-points", "/journeys/{v}", "/api/journeys/{v}/trips", "/api/journeys/{v}/route",
    "/api/journeys/{v}/chart-data", "/api/journeys/{v}/shares", "/journeys/{v}/thumb.webp", "/api/journeys/{v}/gpx",
    "/api/journeys/available-trips?journey={v}&" + RANGE, "/api/vehicles/{p}/capacity-detail",
]
PAGES = [
    f"/charges?vehicle={tv.PLATE2}&{RANGE}", f"/charges?{RANGE}", f"/charges/export/csv?vehicle={tv.PLATE2}&{RANGE}",
    f"/charges/export/all?vehicle={tv.PLATE2}", "/charges/print?year=2026&month=07&readings=1", "/charges/statement?year=2026&month=07",
    "/api/vehicles", "/api/vehicle-report?plate=" + tv.PLATE2, "/api/compare?a=1&b=2", "/compare", "/exports", "/api/bms-learn/export?vehicle=2",
    "/api/model-data?vehicle=2", "/api/model-training.csv?vehicle=2", f"/export/csv?vehicle=2&{RANGE}", f"/export/gpx?vehicle=2&{RANGE}",
    f"/trips/logbook.pdf?vehicle=2&{RANGE}", "/api/admin/values", f"/trips?{RANGE}", "/trips/visits", "/journeys", "/analysis", "/api/stats",
    "/api/charge/stats", "/api/between-charges", "/api/fahrtenbuch/options", "/api/battery-history", "/api/efficiency-data",
    "/api/trip-coords", "/api/visited-countries", "/admin", "/route", "/", "/api/locations", "/api/charge/locations", "/api/operators",
]
CHANGES = [
    ("POST", "/api/trips/201", {"note": "changed"}), ("POST", "/api/trips/batch", {"ids": [201, 202], "purpose": "changed"}),
    ("POST", "/api/trips/batch", {"ids": [101, 201], "purpose": "changed"}), ("POST", "/api/trips/201/retag", {}),
    ("POST", "/api/trips/201/clear-address", {"which": "start"}), ("POST", "/api/trips/merge", {"ids": [201, 202]}),
    ("DELETE", "/api/trips/201", None), ("POST", "/api/trips/201/split", {"points": ["2026-07-01T08:30:00"]}),
    ("PUT", "/api/charge/readings", {"timestamp": "2026-07-20T10:00:00", "vehicle_plate": tv.PLATE2, "kwh": 1}),
    ("POST", "/api/charge/readings/201", {"kwh": 99}), ("DELETE", "/api/charge/readings/201", None),
    ("POST", "/api/charge/sessions/203", {"note": "changed"}), ("POST", "/api/charge/sessions/201/location", {"location_name": "changed"}),
    ("POST", "/api/charge/sessions/batch-location", {"ids": [201], "location_name": "changed"}),
    ("POST", "/api/charge/sessions/merge", {"ids": [201, 202]}), ("POST", "/api/charge/sessions/201/unmerge", {}),
    ("POST", "/api/charge/sessions/batch-vehicle", {"ids": [201], "vehicle_plate": tv.PLATE1}),
    ("POST", "/api/charge/sessions/batch-vehicle", {"ids": [101], "vehicle_plate": tv.PLATE2}),
    ("DELETE", "/api/charge/sessions/203", None), ("POST", "/api/charge/import", "csv"),
    ("POST", "/api/charge/external", {"vehicle_plate": tv.PLATE2, "kwh": 5, "timestamp": "2026-07-20 10:00", "end_time": "2026-07-20 11:00"}),
    ("POST", "/api/charge/external", {"vehicle_plate": "Name other-car", "kwh": 5, "timestamp": "2026-07-20 10:00", "end_time": "2026-07-20 11:00"}),
    ("POST", "/api/charge/sessions/201/split", {}), ("POST", "/api/charge/sessions/201/unsplit", {}),
    ("POST", "/api/journeys/2", {"title": "changed"}), ("DELETE", "/api/journeys/2", None), ("DELETE", "/api/journeys/2/trips/201", None),
    ("POST", "/api/journeys/2/trips/restore", {}), ("POST", "/api/journeys/2/shares", {"name": "changed"}),
    ("POST", "/api/journeys/2/shares/2/reset", {}), ("POST", "/api/journeys/2/shares/2/devices/2/block", {}),
    ("DELETE", "/api/journeys/2/shares/2", None), ("POST", "/api/vehicles/2", {"name": "changed"}), ("DELETE", "/api/vehicles/2", None),
    ("POST", "/api/vehicles/%s/batteries" % tv.PLATE2, {"valid_from": "2026-07-01", "kwh": 50}),
    ("POST", "/api/vehicles/%s/efficiency" % tv.PLATE2, {}),
]


@pytest.fixture
def two(app_module, db, monkeypatch):
    influx = tv.offline(monkeypatch)
    tv.fill(db)
    db.execute("INSERT INTO charge_session_bridges (vehicle_plate, from_ts, to_ts, label, numbers) VALUES (?, '2026-07-01T10:00:00', "
               "'2026-07-01T11:00:00', '201', '[\"201\"]')", (tv.PLATE2,))
    db.execute("INSERT INTO journey_trip_excluded (journey_id, trip_id) VALUES (2, 202)")
    db.execute("DELETE FROM journey_trips WHERE trip_id = 202")
    db.commit()
    return app_module, db, influx


def _of(url, vehicle):
    return url.format(v=vehicle, o=vehicle * 100 + 1, p=tv.PLATE2 if vehicle == 2 else tv.PLATE1)


@pytest.mark.parametrize("url", OF_VEHICLE)
def test_other_vehicle_answers_like_a_missing_record(two, url):
    app_module, db, influx = two
    c = tv.client(app_module, tv.DRIVER)
    other = c.get(_of(url, 2), base_url=tv.BASE)
    assert other.status_code in (302, 404) and not tv.marks_in(other)
    assert not any(tv.DEV2 in q for q in influx.queries)
    if "{p}" not in url:
        missing = c.get(url.format(v=99, o=9999), base_url=tv.BASE)
        assert (other.status_code, other.get_data()) == (missing.status_code, missing.get_data())


@pytest.mark.parametrize("who,vehicle", [(tv.DRIVER, 1), (tv.FAMILY, 2), (tv.ADMIN, 2)])
@pytest.mark.parametrize("url", OF_VEHICLE)
def test_own_vehicle_and_all_vehicles_still_open(two, url, who, vehicle):
    app_module, db, _ = two
    r = tv.client(app_module, who).get(_of(url, vehicle), base_url=tv.BASE)
    assert r.status_code == 200


@pytest.mark.parametrize("url", PAGES)
def test_lists_show_only_the_own_vehicle(two, url):
    app_module, db, influx = two
    db.execute("INSERT INTO preset_values (field, value, created_by) VALUES ('destination', 'Target other-car', 1)")
    db.commit()
    r = tv.client(app_module, tv.DRIVER).get(url, base_url=tv.BASE)
    assert r.status_code < 500 and not tv.marks_in(r)
    assert not any(tv.DEV2 in q for q in influx.queries)


@pytest.mark.parametrize("method,url,body", CHANGES, ids=[f"{i} {c[0]} {c[1]}" for i, c in enumerate(CHANGES)])
def test_other_vehicle_cannot_be_changed(two, method, url, body):
    app_module, db, _ = two
    if url.endswith("/trips/merge"):        # without a charge between the trips nothing else stands in the way
        db.execute("DELETE FROM charge_sessions WHERE vehicle_plate = ?", (tv.PLATE2,))
        db.commit()
    before = tv.rows_of(db)
    c = tv.client(app_module, tv.DRIVER)
    if body == "csv":
        r = c.post(url, base_url=tv.BASE, data={"file": (io.BytesIO(CSV.encode()), "x.csv")}, content_type="multipart/form-data")
    else:
        r = c.open(url, method=method, base_url=tv.BASE, json=body)
    assert r.status_code in (403, 404) and not tv.marks_in(r)
    assert tv.rows_of(db) == before


def test_ids_that_are_no_list_are_refused(two):
    app_module, db, _ = two
    before = tv.rows_of(db)
    r = tv.client(app_module, tv.DRIVER).post("/api/trips/batch", base_url=tv.BASE, json={"ids": "201", "purpose": "changed"})
    assert r.status_code == 404 and tv.rows_of(db) == before


def test_own_records_can_be_changed(two):
    app_module, db, _ = two
    c = tv.client(app_module, tv.DRIVER)
    for url, body in (("/api/trips/101", {"note": "new"}), ("/api/trips/batch", {"ids": [101, 102], "purpose": "new"}),
                      ("/api/charge/sessions/103", {"note": "new"}), ("/api/journeys/1", {"title": "new"}),
                      ("/api/charge/external", {"vehicle_plate": "Name own-car", "kwh": 5, "timestamp": "2026-07-20 10:00", "end_time": "2026-07-20 11:00"}),
                      ("/api/user/active-vehicle", {"vehicle_id": 1}), ("/api/user/default-vehicle", {"vehicle_id": 1}), ("/api/user/default-vehicle", {"vehicle_id": None})):
        assert c.post(url, base_url=tv.BASE, json=body).status_code == 200, url
    assert db.execute("SELECT COUNT(*) FROM charge_sessions WHERE is_external = 1 AND vehicle_plate = ?", (tv.PLATE1,)).fetchone()[0] == 2


def test_statement_names_no_other_vehicle(two):
    """The shared meter is still checked, the other car appears as "another vehicle" only."""
    app_module, db, _ = two
    db.execute("INSERT INTO settings (key, value) VALUES ('language', 'EN')")
    db.commit()
    url = "/charges/print?year=2026&month=07"
    mine = tv.client(app_module, tv.DRIVER).get(url, base_url=tv.BASE).get_data(as_text=True)
    assert "concern another vehicle" in mine and "201" not in mine
    assert "201, 202" in tv.client(app_module, tv.ADMIN).get(url, base_url=tv.BASE).get_data(as_text=True)


def test_default_vehicle_must_be_visible(two):
    app_module, db, _ = two
    assert tv.client(app_module, tv.DRIVER).post("/api/user/default-vehicle", base_url=tv.BASE, json={"vehicle_id": 2}).status_code == 404


def test_settings_keep_the_statement_texts_for_administrators(two):
    app_module, db, _ = two
    db.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [("map_style", "osm_de"), ("invoice_sender", "some sender"), ("pg:dev-two", "{}")])
    db.commit()
    assert tv.client(app_module, tv.DRIVER).get("/api/settings", base_url=tv.BASE).get_json() == {"map_style": "osm_de"}
    assert "invoice_sender" in tv.client(app_module, tv.ADMIN).get("/api/settings", base_url=tv.BASE).get_json()


def test_display_session_gets_the_places_of_the_map_only(two):
    """The map of a display reads the visible places; the hidden tagging fences stay out, whatever the address asks."""
    app_module, db, _ = two
    db.execute("INSERT INTO locations (name, lat, lon, keep_address) VALUES ('Shown', 48.3, 11.3, 0), ('Hidden fence', 48.4, 11.4, 1)")
    db.execute("INSERT INTO settings (key, value) VALUES ('read_api_enabled', '1')")
    db.execute("INSERT INTO read_api_keys (vehicle_id, token_hash, created_at) VALUES (1, 'x', '2026-07-01')")
    db.commit()
    for url in ("/api/locations", "/api/locations?all=1"):
        r = tv.client(app_module, "display:1").get(url, base_url=tv.BASE)
        assert [p["name"] for p in r.get_json()] == ["Shown"]
    assert len(tv.client(app_module, tv.DRIVER).get("/api/locations?all=1", base_url=tv.BASE).get_json()) == 2
