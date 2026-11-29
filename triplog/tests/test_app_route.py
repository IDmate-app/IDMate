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
