"""Route planner (L-017): the route tab plans on the server (routeplan, mocked
here), keeps the plan, sends it to the car; the display app fetches what was
sent through the read API and marks it taken."""
import sys
import types

import pytest

CANNED = {
    "route": {"points": [[52.0, 13.0], [52.5, 13.0], [53.0, 13.0]], "distance_m": 111000.0, "duration_s": 3600.0},
    "stops": [{"name": "IONITY", "operator": "IONITY GmbH", "network": "ionity", "kw": 350, "points": 6,
               "lat": 52.5, "lon": 13.0, "at_m": 55000.0, "arrive_pct": 12.0, "leave_pct": 60.0, "charge_min": 18.0,
               "eta_s": 1800.0, "leg_kmh": 140}],
    "arrive_pct": 30.0, "drive_min": 60.0, "charge_min": 18.0, "trip_min": 80.0,
    "speed": {"kmh": [140, 130], "faster": None, "weighed": []}, "notes": [], "short_pct": 0.0,
}


@pytest.fixture
def env(app_module, db, monkeypatch):
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    app_module._login_attempts.clear()
    db.execute("INSERT INTO vehicles (name, plate, device) VALUES ('Auto1', 'A-1', 'dev1')")
    db.execute("INSERT INTO users (username, password_hash, is_admin) VALUES ('admin', ?, 1)",
               (app_module.generate_password_hash("Sup3r!secret"),))
    db.commit()
    vid = db.execute("SELECT id FROM vehicles").fetchone()[0]
    calls = []
    stub = types.ModuleType("routeplan")

    def plan_trip(start, dest, **kw):
        calls.append((start, dest, kw))
        return dict(CANNED)
    stub.plan_trip = plan_trip
    monkeypatch.setitem(sys.modules, "routeplan", stub)
    import config
    monkeypatch.setattr(config, "VALHALLA_URL", "http://valhalla.test")
    adm = app_module.app.test_client()
    adm.post("/login", data={"username": "admin", "password": "Sup3r!secret"})
    adm.post("/api/admin/read-api", json={"enabled": True})
    tok = adm.post(f"/api/admin/read-api/{vid}/key", json={}).get_json()["token"]
    yield app_module, db, adm, tok, calls
    app_module._login_attempts.clear()


def _hdr(token):
    return {"Authorization": f"Bearer {token}"}


def test_the_tab_and_the_page(env):
    app_module, db, adm, tok, calls = env
    r = adm.get("/route")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'href="/route"' in html and "routeMap" in html


def test_plan_send_fetch_take(env):
    app_module, db, adm, tok, calls = env
    r = adm.post("/api/route/plan", json={"from": {"lat": 52.0, "lon": 13.0, "name": "Start"},
                                         "to": {"lat": 53.0, "lon": 13.0, "name": "Ziel"}, "soc": 80, "at_destination": 20})
    assert r.status_code == 200, r.get_data(as_text=True)
    j = r.get_json()
    assert j["id"] and j["stops"][0]["kw"] == 350 and j["request"]["rules"]["at_destination"] == 20.0
    start, dest, kw = calls[0]
    assert start == (52.0, 13.0) and dest == (53.0, 13.0) and kw["soc_percent"] == 80.0
    assert kw["valhalla_url"] == "http://valhalla.test"

    c = app_module.app.test_client()
    # nothing sent yet: empty
    assert c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"] == {}
    assert adm.post("/api/route/send", json={"id": j["id"]}).get_json()["ok"] is True
    d = c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"]
    assert d["id"] == j["id"] and d["to"]["name"] == "Ziel"
    assert d["stops"][0]["leave_pct"] == 60.0 and d["speed"] == [140, 130]
    assert d["line"][0] == [52.0, 13.0] and d["line"][-1] == [53.0, 13.0]
    assert c.post(f"/api/v1/route-plan/{d['id']}/taken", headers=_hdr(tok)).get_json()["ok"] is True
    assert c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"] == {}


def test_plan_needs_places_and_a_level(env):
    app_module, db, adm, tok, calls = env
    assert adm.post("/api/route/plan", json={"to": {"lat": 53.0, "lon": 13.0}}).status_code == 400  # no start: car unknown
    r = adm.post("/api/route/plan", json={"from": {"lat": 52.0, "lon": 13.0}, "to": {"lat": 53.0, "lon": 13.0}})
    assert r.status_code == 400 and r.get_json()["error"] == "no_soc"


def test_mate_places_sent_and_offered(env):
    """L-018: Mate sends its places through the read API; the route tab offers them (home first, then pinned, used)."""
    app_module, db, adm, tok, calls = env
    c = app_module.app.test_client()
    assert c.post("/api/v1/places", json={"places": []}).status_code == 401          # without the token
    assert c.post("/api/v1/places", headers=_hdr(tok), json={"nope": 1}).status_code == 400
    body = {"categories": [{"id": "w", "name": "Arbeit"}, {"id": "p", "name": "Privat"}, {"id": "e", "name": "Leer"}],
            "places": [{"name": "Bäcker", "address": "Hauptstr. 1", "lat": 52.1, "lon": 13.1, "category": "p", "uses": 9},
                       {"name": "Büro", "lat": 52.2, "lon": 13.2, "category": "w", "pinned": True},
                       {"name": "Daheim", "address": "Weg 2", "lat": 52.3, "lon": 13.3, "category": "p", "home": True},
                       {"name": "Kaputt", "lat": 123, "lon": 13.0, "category": "p"},
                       {"name": "", "lat": 52.0, "lon": 13.0},
                       {"name": "X" * 300, "address": "<b>", "lat": 52.4, "lon": 13.4, "category": "p", "uses": "viel"}]}
    r = c.post("/api/v1/places", headers=_hdr(tok), json=body)
    assert r.status_code == 200 and r.get_json() == {"ok": True, "places": 4}
    assert "places" in c.get("/api/v1/capabilities", headers=_hdr(tok)).get_json()["data"]
    from blueprints.route import mate_places
    vid = db.execute("SELECT id FROM vehicles").fetchone()[0]
    m = mate_places(db, vid)
    assert [p["name"] for p in m["places"]][:3] == ["Daheim", "Büro", "Bäcker"]
    assert len(m["places"][3]["name"]) == 100 and m["places"][3]["uses"] == 0
    assert [cat["name"] for cat in m["categories"]] == ["Arbeit", "Privat"]          # the empty list is left out
    html = adm.get("/route").get_data(as_text=True)
    assert 'id="mateCats"' in html and "Daheim" in html and "Hauptstr. 1" in html and "<b>" not in html.split("const MATE")[1][:2000]
    # a new list replaces the old one; an empty one clears it
    c.post("/api/v1/places", headers=_hdr(tok), json={"places": [{"name": "Neu", "lat": 50.0, "lon": 8.0}]})
    assert [p["name"] for p in mate_places(db, vid)["places"]] == ["Neu"]
    c.post("/api/v1/places", headers=_hdr(tok), json={"places": []})
    assert 'id="mateCats"' not in adm.get("/route").get_data(as_text=True)


def test_reverse_names_the_pressed_point(env, monkeypatch):
    """L-018: a point pressed long on the map gets the address as its name."""
    app_module, db, adm, tok, calls = env
    import config
    import geocoder
    monkeypatch.setattr(config, "GEOCODE_URL", "http://geo.test/reverse")
    monkeypatch.setattr(geocoder, "reverse_geocode", lambda lat, lon: ("DE - 12345 Stadt - Straße 1", "DE"))
    assert adm.get("/api/route/reverse?lat=52.1&lon=13.1").get_json() == {"name": "Straße 1, 12345 Stadt"}
    assert adm.get("/api/route/reverse?lat=x&lon=13.1").status_code == 400

    def broken(lat, lon):
        raise OSError("down")
    monkeypatch.setattr(geocoder, "reverse_geocode", broken)
    assert adm.get("/api/route/reverse?lat=52.1&lon=13.1").get_json() == {"name": ""}
