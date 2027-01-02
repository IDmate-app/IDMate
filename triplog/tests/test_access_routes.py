"""Every route has an owner: administrators only, checked against the visible vehicles, or open on purpose."""
import pytest

import access
import two_vehicles as tv

CHANGING = {"POST", "PUT", "PATCH", "DELETE"}

# Reading routes with a parameter that stands for no vehicle.
READS = {
    "static": "files of the app", "media_file": "icons and pictures", "roundtrip_tile": "map",
    "share.gast_seite": "guest link", "share.gast_daten": "guest link", "share.gast_kachel": "guest link",
    "readapi.trip_route": "key of one vehicle",
}


def _checked(rule):
    return bool(rule.arguments & set(access.VIEW_ARGS)) or rule.endpoint in access.FIELDS or rule.endpoint in access.ALL_VEHICLES_ONLY


def _admin_only(app_module, endpoint):
    return getattr(app_module.app.view_functions[endpoint], "admin_only", False)


def test_every_changing_route_is_covered(app_module, db):
    """Fails for a new route until it gets @admin_required, a check in access.py or an entry with a reason in access.FREE."""
    missing = sorted(f"{r.endpoint} {r.rule}" for r in app_module.app.url_map.iter_rules()
                     if r.methods & CHANGING and not (_admin_only(app_module, r.endpoint) or _checked(r) or r.endpoint in access.FREE))
    assert not missing


def test_every_reading_route_with_a_parameter_is_covered(app_module, db):
    missing = sorted(f"{r.endpoint} {r.rule}" for r in app_module.app.url_map.iter_rules()
                     if r.arguments and not r.methods & CHANGING
                     and not (_admin_only(app_module, r.endpoint) or _checked(r) or r.endpoint in READS))
    assert not missing


def test_lists_name_existing_routes(app_module, db):
    known = {r.endpoint for r in app_module.app.url_map.iter_rules()}
    assert not (set(access.FREE) | set(access.FIELDS) | access.ALL_VEHICLES_ONLY | set(READS)) - known
    assert not set(access.FREE) & (set(access.FIELDS) | access.ALL_VEHICLES_ONLY)


def test_administration_refuses_normal_users(app_module, db, monkeypatch):
    """Everything marked for administrators, called with the own vehicle, answers 403."""
    tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.DRIVER)
    args = {"vehicle_id": 1, "plate": tv.PLATE1, "trip_id": 101, "session_id": 101, "reading_id": 101}
    urls = app_module.app.url_map.bind("localhost")
    wrong = []
    for r in app_module.app.url_map.iter_rules():
        if _admin_only(app_module, r.endpoint):
            url = urls.build(r.endpoint, {a: args.get(a, 1) for a in r.arguments})
            for method in r.methods - {"HEAD", "OPTIONS"}:
                status = c.open(url, method=method, base_url=tv.BASE, json={}).status_code
                if status != 403:
                    wrong.append((method, url, status))
    assert not wrong


@pytest.mark.parametrize("method,url", [
    ("POST", "/api/vehicles"), ("POST", "/api/vehicles/1"), ("DELETE", "/api/vehicles/1"), ("GET", "/api/vehicles/trash"),
    ("POST", "/api/vehicles/trash/1/restore"), ("GET", "/api/vehicles/available-filters"), ("GET", "/api/vehicles/capacity-estimates"),
    ("POST", "/api/charge/session-start"), ("POST", "/api/charge/billed-until"), ("POST", "/api/charge/recalc"),
    ("POST", "/api/charge/detect-external"), ("POST", "/api/charge/import"), ("PUT", "/api/charge/readings"),
    ("POST", "/api/charge/readings/101"), ("DELETE", "/api/charge/readings/101"), ("GET", "/api/charge/readings/unassigned"),
    ("GET", "/api/charge/gaps"), ("GET", "/api/charge/meter-gaps"), ("GET", "/api/charge/sessions/list"), ("GET", "/api/route-rules"),
    ("POST", "/api/charge/sessions/batch-vehicle"), ("POST", "/api/geocode-missing"), ("GET", "/api/geocode-status")])
def test_what_only_the_administration_offers(app_module, db, monkeypatch, method, url):
    tv.offline(monkeypatch)
    tv.fill(db)
    for user in (tv.DRIVER, tv.FAMILY):
        assert tv.client(app_module, user).open(url, method=method, base_url=tv.BASE, json={}).status_code == 403


@pytest.mark.parametrize("kind,path,body", [
    ("locations", "/api/locations", {"name": "Somewhere", "lat": 47.0, "lon": 10.0}),
    ("charge_locations", "/api/charge/locations", {"name": "Somewhere", "lat": 47.0, "lon": 10.0}),
    ("operators", "/api/operators", {"name": "Somebody"})])
def test_shared_places(app_module, db, monkeypatch, kind, path, body):
    """Everybody may add a place; changing and deleting needs all vehicles."""
    tv.offline(monkeypatch)
    tv.fill(db)
    c = tv.client(app_module, tv.DRIVER)
    assert c.post(path, base_url=tv.BASE, json=body).status_code == 200
    pid = db.execute(f"SELECT MAX(id) FROM {kind}").fetchone()[0]
    assert c.post(f"{path}/{pid}", base_url=tv.BASE, json={**body, "name": "Other"}).status_code == 403
    assert c.delete(f"{path}/{pid}", base_url=tv.BASE).status_code == 403
    assert db.execute(f"SELECT name FROM {kind} WHERE id = ?", (pid,)).fetchone()[0] == body["name"]
    c = tv.client(app_module, tv.FAMILY)
    assert c.post(f"{path}/{pid}", base_url=tv.BASE, json={**body, "name": "Other"}).status_code == 200
    assert c.delete(f"{path}/{pid}", base_url=tv.BASE).status_code == 200
