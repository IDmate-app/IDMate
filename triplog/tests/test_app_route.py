"""Route planner (L-017): the route tab plans on the server (routeplan, mocked
here), keeps the plan, sends it to the car; the display app fetches what was
sent through the read API and marks it taken."""
import json
import time

import pytest

CANNED = {
    "route": {"points": [[52.0, 13.0], [52.5, 13.0], [53.0, 13.0]], "distance_m": 111000.0, "duration_s": 3600.0},
    "stops": [{"name": "IONITY", "operator": "IONITY GmbH", "network": "ionity", "kw": 350, "points": 6,
               "lat": 52.5, "lon": 13.0, "at_m": 55000.0, "arrive_pct": 12.0, "leave_pct": 60.0, "charge_min": 18.0,
               "eta_s": 1800.0, "leg_kmh": 140}],
    "arrive_pct": 30.0, "drive_min": 60.0, "charge_min": 18.0, "trip_min": 80.0,
    "speed": {"kmh": [140, 130], "faster": None, "weighed": []}, "notes": [], "short_pct": 0.0,
    "stations": [{"name": "OK", "network": "ok", "kw": 150, "points": 4, "lat": 52.6, "lon": 13.0, "off_m": 900}],
}

# the routes to choose from: kind, metres, seconds; and the minutes each takes with its charging stops
WAYS = [("best", 100000.0, 3600.0), ("fast", 120000.0, 3300.0), ("short", 95000.0, 4200.0)]
TRIP_MIN = {"best": 80.0, "fast": 62.0, "short": 90.0}
TRIP = {"from": {"lat": 52.0, "lon": 13.0, "name": "Start"}, "to": {"lat": 53.0, "lon": 13.0, "name": "Ziel"}, "soc": 80}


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
    import routeplan

    def choose(start, dest, **kw):
        calls.append((start, dest, kw))
        return [(k, dict(CANNED["route"], distance_m=m, duration_s=s)) for k, m, s in WAYS]

    def plan_trip(start, dest, **kw):
        calls.append((start, dest, kw))
        if kw["skip"] and kw["skip"][0] == (1.0, 1.0):
            raise ValueError("no way")
        return dict(CANNED, route=dict(CANNED["route"], distance_m=kw["base"]["distance_m"]), trip_min=TRIP_MIN[kw["kind"]])
    monkeypatch.setattr(routeplan, "choose", choose)
    monkeypatch.setattr(routeplan, "plan_trip", plan_trip)
    from blueprints import route
    route._trips.clear()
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
    r = adm.post("/api/route/plan", json=dict(TRIP, settings={"at_destination": 20}))
    assert r.status_code == 200, r.get_data(as_text=True)
    j = r.get_json()
    assert j["id"] and j["plan"]["stops"][0]["kw"] == 350 and j["request"]["rules"]["at_destination"] == 20.0
    start, dest, kw = calls[1]
    assert start == (52.0, 13.0) and dest == (53.0, 13.0) and kw["soc_percent"] == 80.0
    assert kw["valhalla_url"] == "http://valhalla.test" and kw["kind"] == "best" and kw["now"] is None

    # the stations are for the page's map only, not kept with the plan
    assert j["plan"]["stations"][0]["name"] == "OK"
    assert "stations" not in json.loads(db.execute("SELECT result FROM route_plans").fetchone()[0])
    c = app_module.app.test_client()
    # nothing sent yet: empty
    assert c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"] == {}
    assert adm.post("/api/route/send", json={"id": j["id"]}).get_json()["ok"] is True
    d = c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"]
    assert d["id"] == j["id"] and d["to"]["name"] == "Ziel" and d["kind"] == "best"
    assert d["stops"][0]["leave_pct"] == 60.0 and d["speed"] == [140, 130]
    assert d["line"][0] == [52.0, 13.0] and d["line"][-1] == [53.0, 13.0]
    assert c.post(f"/api/v1/route-plan/{d['id']}/taken", headers=_hdr(tok)).get_json()["ok"] is True
    assert c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"] == {}


def test_routes_to_choose_from_and_the_chosen_one_sent(env):
    """L-036: up to three routes as in Mate; the page has the others planned after the first and sends the chosen one."""
    app_module, db, adm, tok, calls = env
    j = adm.post("/api/route/plan", json=TRIP).get_json()
    assert [(c["kind"], c["roles"], c["planned"]) for c in j["choices"]] == [
        ("best", ["best"], True), ("fast", ["fastest"], False), ("short", ["shortest"], False)]
    assert all(c["line"][0] == [52.0, 13.0] for c in j["choices"])
    url = "/api/route/plan/%d/way/" % j["id"]
    # one not planned yet cannot be sent
    assert adm.post("/api/route/send", json={"id": j["id"], "way": 1}).status_code == 410
    d = adm.post(url + "1", json={}).get_json()
    assert d["n"] == 1 and d["plan"]["trip_min"] == 62.0 and calls[-1][2]["kind"] == "fast"
    # all planned: named by the time with the stops - the quickest one is now the best, too
    d = adm.post(url + "2", json={}).get_json()
    assert [c["roles"] for c in d["choices"]] == [[], ["best", "fastest"], ["shortest"]]
    # the one without a name left is far slower on the same road: no longer shown
    assert [c["idle"] for c in d["choices"]] == [True, False, False] and not any(c["idle"] for c in j["choices"])
    # another charger for a stop, one left out
    n = len(calls)
    adm.post(url + "1", json={"take": [{"lat": 52.6, "lon": 13.0}], "skip": [{"lat": 52.5, "lon": 13.0}, {"lat": "x"}]})
    assert len(calls) == n + 1 and calls[-1][2]["take"] == [(52.6, 13.0)] and calls[-1][2]["skip"] == [(52.5, 13.0)]
    # a change that cannot be planned leaves the route as it was
    assert adm.post(url + "1", json={"skip": [{"lat": 1, "lon": 1}]}).status_code == 502
    assert adm.post(url + "7", json={}).status_code == 404
    assert adm.post("/api/route/send", json={"id": j["id"], "way": 1}).get_json()["ok"] is True
    got = app_module.app.test_client().get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"]
    assert got["kind"] == "fast" and got["trip_min"] == 62.0
    # no longer kept (a restart): said, not sent wrong
    from blueprints import route
    route._trips.clear()
    assert adm.post(url + "0", json={}).status_code == 410
    assert adm.post("/api/route/send", json={"id": j["id"], "way": 0}).status_code == 410
    assert adm.post("/api/route/send", json={"id": 999, "way": 0}).status_code == 404


def test_levels_favourites_and_the_rest_reach_the_planner(env):
    app_module, db, adm, tok, calls = env
    via = [{"lat": 52.3, "lon": 13.1, "name": "Halt"}, {"lat": None, "lon": 1}] + [{"lat": 52.4, "lon": 13.1}] * 20
    j = adm.post("/api/route/plan", json=dict(TRIP, soc=33, via=via, settings={
        "at_destination": 30, "at_charger": 5, "charge_up_to": 90, "min_kw": 150, "min_minutes": 10, "favorites": ["tesla", "ionity", "nope"],
        "off": ["tesla"], "stations": "only", "avoid": ["tolls", "nope"], "style": "efficient", "kmh": 130})).get_json()
    for kw in (calls[0][2], calls[1][2]):
        assert kw["avoid"] == ["tolls"] and kw["via"][0] == (52.3, 13.1) and len(kw["via"]) == 7
    kw = calls[1][2]
    assert kw["soc_percent"] == 33.0 and kw["style"] == "efficient" and kw["speed_kmh"] == 130
    assert kw["rules"] == {"at_charger": 5.0, "at_destination": 30.0, "charge_up_to": 90.0, "min_minutes": 10.0, "min_kw": 150,
                           "preferred": ["ionity"], "only": True}
    adm.post("/api/route/send", json={"id": j["id"]})
    d = app_module.app.test_client().get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"]
    assert d["via"][0] == {"lat": 52.3, "lon": 13.1, "name": "Halt"} and d["avoid"] == ["tolls"] and d["style"] == "efficient"
    assert d["kmh"] == 130 and d["rules"]["preferred"] == ["ionity"] and "depart" not in d
    # any operator: the favourites do not count
    adm.post("/api/route/plan", json=dict(TRIP, settings={"favorites": ["ionity"], "stations": "all"}))
    assert calls[-1][2]["rules"]["preferred"] == [] and calls[-1][2]["rules"]["only"] is False
    adm.post("/api/route/plan", json=dict(TRIP, settings={"favorites": ["ionity"], "stations": "prefer"}))
    assert calls[-1][2]["rules"]["preferred"] == ["ionity"] and calls[-1][2]["rules"]["only"] is False


def test_a_later_start_keeps_the_plan_for_the_car_until_then(env):
    app_module, db, adm, tok, calls = env
    at = time.time() + 3 * 86400
    j = adm.post("/api/route/plan", json=dict(TRIP, depart=at)).get_json()
    assert abs(calls[1][2]["now"] - at) < 1 and j["request"]["depart"].endswith("Z")
    adm.post("/api/route/send", json={"id": j["id"]})
    c = app_module.app.test_client()

    def sent(hours_ago, depart):
        row = json.loads(db.execute("SELECT request FROM route_plans WHERE id = ?", (j["id"],)).fetchone()[0])
        stamp = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s))
        db.execute("UPDATE route_plans SET sent_at = ?, request = ? WHERE id = ?",
                   (stamp(time.time() - hours_ago * 3600), json.dumps(dict(row, depart=depart and stamp(depart))), j["id"]))
        db.commit()
        return c.get("/api/v1/route-plan", headers=_hdr(tok)).get_json()["data"]
    assert sent(40, at)["depart"] and sent(40, None) == {} and sent(23, None)["id"] == j["id"]
    assert sent(60, time.time() - 25 * 3600) == {}
    # one in the past is now
    adm.post("/api/route/plan", json=dict(TRIP, depart=time.time() - 500))
    assert calls[-1][2]["now"] is None
    adm.post("/api/route/plan", json=dict(TRIP, depart="soon"))
    assert calls[-1][2]["now"] is None


def test_what_the_page_is_set_to_is_kept_per_vehicle(env):
    app_module, db, adm, tok, calls = env
    import route_prefs
    vid = db.execute("SELECT id FROM vehicles").fetchone()[0]
    assert route_prefs.load(db, vid) == route_prefs.DEFAULTS
    p = adm.post("/api/route/prefs", json={"at_destination": 400, "at_charger": "x", "favorites": ["ionity", "x"], "stations": "prefer",
                                           "avoid": ["ferries"], "style": "wild", "kmh": 133, "min_kw": True, "weather": False}).get_json()["prefs"]
    assert p == dict(route_prefs.DEFAULTS, at_destination=100, favorites=["ionity"], stations="prefer", avoid=["ferries"], weather=False)
    assert route_prefs.load(db, vid) == p
    # a plan with nothing said goes by it
    adm.post("/api/route/plan", json=TRIP)
    assert calls[-1][2]["rules"]["at_destination"] == 100.0 and calls[-1][2]["use_weather"] is False
    assert '"favorites": ["ionity"]' in adm.get("/route").get_data(as_text=True)
    # nonsense in the database does no harm
    db.execute("UPDATE route_prefs SET data = 'x'")
    db.commit()
    assert route_prefs.load(db, vid) == route_prefs.DEFAULTS


def test_networks_charged_at_most_come_first(env):
    app_module, db, adm, tok, calls = env
    import route_prefs
    db.execute("INSERT INTO charge_locations (name, operator, lat, lon) VALUES ('Rastplatz', 'enbw', 52.0, 13.0)")
    for name, ext, n in (("Rastplatz", 1, 3), ("IONITY Irgendwo", 1, 2), ("Garage", 0, 9), ("Unbekannt", 1, 5)):
        for _ in range(n):
            db.execute("INSERT INTO charge_sessions (vehicle_plate, location_name, is_external) VALUES ('A-1', ?, ?)", (name, ext))
    db.commit()
    nets = route_prefs.networks(db)
    assert [(n["id"], n["used"]) for n in nets[:3]] == [("enbw", 3), ("ionity", 2), (nets[2]["id"], 0)]
    assert len(nets) == len(route_prefs.IDS)
    # not charged at yet: the Danish ones by their size, then the others by name
    rest = [n for n in nets if not n["used"]]
    assert [n["id"] for n in rest if n["danish"]] == list(route_prefs.DANISH) and [n["danish"] for n in rest] == sorted((n["danish"] for n in rest), reverse=True)
    assert [n["name"].casefold() for n in rest if not n["danish"]] == sorted(n["name"].casefold() for n in rest if not n["danish"])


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
    assert 'id="mateCats"' in html and "Daheim" in html and "Hauptstr. 1" in html and "<b>" not in html.split('id="routeData"')[1].split("</script>")[0]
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


def _answers(monkeypatch, body):
    """Every request of the place search answered with [body]; the addresses asked for."""
    import io

    from blueprints import route
    asked = []

    def urlopen(req, timeout=None):
        asked.append(req.full_url)
        return io.BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(route.urllib.request, "urlopen", urlopen)
    return asked


def test_a_house_found_is_shown_by_its_street(env, monkeypatch):
    """I-024: Nominatim gives a house no name, or its number as the name - the field showed "5a" alone."""
    app_module, db, adm, tok, calls = env
    import config
    monkeypatch.setattr(config, "GEOCODE_URL", "http://geo.test/reverse")
    monkeypatch.setattr(config, "PHOTON_URL", "")
    home = {"house_number": "5a", "road": "Musterstraße", "town": "Musterstadt", "state": "Land", "postcode": "12345", "country": "Deutschland"}
    at = {"lat": "52.1", "lon": "13.1"}
    asked = _answers(monkeypatch, [
        {**at, "name": "", "display_name": "5a, Musterstraße, Musterstadt, Land, 12345, Deutschland", "address": home},
        {**at, "name": "5a", "display_name": "5a, Musterstraße, Musterstadt, Land, 12345, Deutschland", "address": home},
        {**at, "name": "Musterstraße", "display_name": "Musterstraße, Musterstadt", "address": {k: v for k, v in home.items() if k != "house_number"}},
        {**at, "name": "Bäcker", "display_name": "Bäcker, 5a, Musterstraße, Musterstadt", "address": home},
        {**at, "name": "Musterstadt", "display_name": "Musterstadt, Kreis, Land, Deutschland", "address": {"town": "Musterstadt", "state": "Land"}},
        {**at, "name": "", "display_name": "7, Dorf, Gemeinde", "address": {"house_number": "7", "village": "Dorf", "postcode": "12346"}},
        {**at, "name": "", "display_name": "Irgendwo, Land"}])
    items = adm.get("/api/route/search?q=Musterstr 5a").get_json()["items"]
    assert asked == ["http://geo.test/search?q=Musterstr+5a&format=jsonv2&limit=8&addressdetails=1"]
    assert [(i["name"], i["detail"]) for i in items] == [
        ("Musterstraße 5a, 12345 Musterstadt", "Land, Deutschland"), ("Musterstraße 5a, 12345 Musterstadt", "Land, Deutschland"),
        ("Musterstraße, 12345 Musterstadt", "Land, Deutschland"), ("Bäcker", "Musterstraße 5a, 12345 Musterstadt"),
        ("Musterstadt", "Musterstadt, Kreis, Land, Deutschland"), ("Dorf 7, 12346 Dorf", ""), ("Irgendwo, Land", "")]
    assert items[0]["lat"] == 52.1

    monkeypatch.setattr(config, "PHOTON_URL", "http://photon.test")
    at = {"geometry": {"coordinates": [13.1, 52.1]}}
    _answers(monkeypatch, {"features": [
        {**at, "properties": {"housenumber": "5a", "street": "Musterstraße", "postcode": "12345", "city": "Musterstadt", "state": "Land"}},
        {**at, "properties": {"housenumber": "7", "locality": "Dorf", "postcode": "12346", "city": "Gemeinde"}},
        {**at, "properties": {"name": "Bäcker", "housenumber": "5a", "street": "Musterstraße", "postcode": "12345", "city": "Musterstadt"}},
        {**at, "properties": {"name": "Musterstadt", "state": "Land", "country": "Deutschland"}}]})
    items = adm.get("/api/route/search?q=Musterstr 5a").get_json()["items"]
    assert [(i["name"], i["detail"]) for i in items] == [
        ("Musterstraße 5a, 12345 Musterstadt", "Land"), ("Dorf 7, 12346 Gemeinde", ""),
        ("Bäcker", "Musterstraße 5a, 12345 Musterstadt"), ("Musterstadt", "Land, Deutschland")]
    assert (items[0]["lat"], items[0]["lon"]) == (52.1, 13.1)
