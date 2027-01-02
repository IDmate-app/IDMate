"""Values from requests: colours, positions, dates and device tags are checked before they are stored or queried."""
import pytest
import two_vehicles as tv
from input_checks import BadValue, day, device_tag, flux_str

NO_COLOR = 'red"x'
NO_DAY = '2026-07-01T00:00:00Z) extra("'


@pytest.mark.parametrize("path,body,table,column", [
    ("/api/locations", {"name": "L", "lat": 48.1, "lon": 11.5}, "locations", "color"),
    ("/api/locations", {"name": "L", "lat": 48.1, "lon": 11.5}, "locations", "icon_color"),
    ("/api/charge/locations", {"name": "L", "lat": 48.1, "lon": 11.5}, "charge_locations", "color"),
    ("/api/operators", {"name": "L"}, "operators", "color"),
    ("/api/purpose-meta", {"name": "L"}, "purpose_meta", "color"),
])
def test_colours_are_stored_as_hex_only(app_module, db, monkeypatch, path, body, table, column):
    tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.ADMIN)

    def stored():
        return db.execute(f"SELECT {column} FROM {table} WHERE name = 'L'").fetchone()[0]

    r = c.post(path, json=dict(body, **{column: NO_COLOR}), base_url=tv.BASE)
    assert r.status_code == 200 and '"' not in stored()
    row_id = (r.get_json() or {}).get("id")
    again = path if table == "purpose_meta" else f"{path}/{row_id}"
    for value, want in (("#12ABef", "#12abef"), (NO_COLOR, None)):
        assert c.post(again, json=dict(body, **{column: value}), base_url=tv.BASE).status_code == 200
        assert stored() == want if want else '"' not in stored()


@pytest.mark.parametrize("field,value", [("lat", "north"), ("lat", 91), ("lon", "nan"), ("radius_m", "<b>"), ("radius_m", 0)])
def test_positions_are_numbers(app_module, db, monkeypatch, field, value):
    tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.ADMIN)
    for path in ("/api/locations", "/api/charge/locations"):
        body = {"name": "L", "lat": 48.1, "lon": 11.5, field: value}
        assert c.post(path, json=body, base_url=tv.BASE).status_code == 400, path
        ok = c.post(path, json={"name": "L", "lat": 48.1, "lon": 11.5}, base_url=tv.BASE).get_json()["id"]
        assert c.post(f"{path}/{ok}", json={field: value}, base_url=tv.BASE).status_code == 400, path


def test_day_takes_only_dates():
    assert day("2026-02-28") == "2026-02-28" and day(" 2026-02-28 ") == "2026-02-28"
    for value in (None, "", "2026-02-30", "2026-2-3", "20260228", "2026-02-28T10:00", NO_DAY, 5):
        assert day(value) == ""


def test_flux_str_keeps_the_value_inside_the_quotes():
    assert flux_str("dev-one") == '"dev-one"' and flux_str(None) == '""'
    assert flux_str('a"b') == '"a\\"b"' and flux_str("a\\") == '"a\\\\"' and flux_str("${x}\n") == '"\\${x}\\n"'


def test_device_tag_keeps_what_is_stored():
    for tag in ("id7", "ID.7 Tourer", "stick_01", "a:b@c", "Büro-Auto"):
        assert device_tag(f" {tag} ") == tag
    assert device_tag("") is None and device_tag(None) is None
    assert device_tag('old"tag', 'old"tag') == 'old"tag'
    for tag in ('x"', "(none)", "a\\b", "${x}", "a/b", "x" * 65):
        with pytest.raises(BadValue):
            device_tag(tag)


@pytest.mark.parametrize("url", ["/api/trip-coords", "/api/battery-history", "/api/efficiency-data"])
def test_range_in_the_address_is_a_date(app_module, db, monkeypatch, url):
    flux = tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.DRIVER)
    assert c.get(url, base_url=tv.BASE, query_string={"from": NO_DAY, "to": "2026-07-31"}).status_code == 200
    assert flux.queries and not [q for q in flux.queries if "extra(" in q]


def test_range_kept_in_the_session_is_a_date(app_module, db, monkeypatch):
    flux = tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.DRIVER)
    assert c.post("/api/daterange", json={"from": NO_DAY, "to": "2026-07-31"}, base_url=tv.BASE).status_code == 400
    with c.session_transaction(base_url=tv.BASE) as s:       # set before the check existed
        s["date_from"], s["date_to"] = NO_DAY, "2026-07-31"
    c.get("/api/battery-history", base_url=tv.BASE)
    assert flux.queries and not [q for q in flux.queries if "extra(" in q]
    assert c.post("/api/daterange", json={"from": "2026-07-01", "to": ""}, base_url=tv.BASE).status_code == 200
    assert c.get("/api/daterange", base_url=tv.BASE).get_json() == {"from": "2026-07-01", "to": ""}


def test_device_tag_of_a_vehicle(app_module, db, monkeypatch):
    flux = tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.ADMIN)
    assert c.post("/api/vehicles/1", json={"device": 'x"y'}, base_url=tv.BASE).status_code == 400
    assert c.post("/api/vehicles", json={"plate": "N-E 1", "device": 'x"y'}, base_url=tv.BASE).status_code == 400
    db.execute("UPDATE vehicles SET device = 'old\"tag' WHERE id = 1")
    db.commit()
    assert c.post("/api/vehicles/1", json={"device": 'old"tag', "name": "A"}, base_url=tv.BASE).status_code == 200
    c.get("/api/trail", base_url=tv.BASE)
    assert [q for q in flux.queries if r'r.d == "old\"tag"' in q]


def test_no_query_places_a_device_tag_without_quoting():
    import glob
    import os
    root = os.path.join(os.path.dirname(__file__), "..")
    for path in glob.glob(os.path.join(root, "*.py")) + glob.glob(os.path.join(root, "blueprints", "*.py")):
        with open(path, encoding="utf-8") as f:
            assert 'r.d == "{' not in f.read(), path
