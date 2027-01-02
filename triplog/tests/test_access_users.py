"""Which vehicles a user may see: "all vehicles" is a mark of its own, no assignment means no vehicle."""

import pytest

import migrations
import two_vehicles as tv


@pytest.fixture
def two(app_module, db, monkeypatch):
    influx = tv.offline(monkeypatch)
    tv.fill(db)
    return app_module, db, influx


def _plates(app_module, user):
    return [v["plate"] for v in tv.client(app_module, user).get("/api/vehicles", base_url=tv.BASE).get_json()]


def test_migration_marks_users_without_assignment(app_module, db, tmp_path):
    """Nobody gains or loses a vehicle by the update, and running it twice changes nothing."""
    import logging
    import two_vehicles
    two_vehicles.fill(db)
    db.execute("ALTER TABLE users DROP COLUMN all_vehicles")
    db.commit()
    log = logging.getLogger("test")
    migrations.m094_users_all_vehicles(db, log)
    db.commit()
    assert dict(db.execute("SELECT username, all_vehicles FROM users").fetchall()) == {"admin": 1, "driver": 0, "family": 1}
    db.execute("DELETE FROM user_vehicle_access")
    migrations.m094_users_all_vehicles(db, log)
    db.commit()
    assert dict(db.execute("SELECT username, all_vehicles FROM users").fetchall())["driver"] == 0


def test_new_user_starts_without_a_vehicle(two):
    app_module, db, influx = two
    admin = tv.client(app_module, tv.ADMIN)
    assert admin.post("/api/admin/users", base_url=tv.BASE, json={"username": "new", "password": "Sup3r!secret"}).status_code == 200
    uid = db.execute("SELECT id FROM users WHERE username = 'new'").fetchone()[0]
    listed = [u for u in admin.get("/api/admin/users", base_url=tv.BASE).get_json() if u["id"] == uid][0]
    assert listed["all_vehicles"] == 0 and listed["vehicle_ids"] == []
    c = app_module.app.test_client()
    c.post("/login", base_url=tv.BASE, data={"username": "new", "password": "Sup3r!secret"})
    assert c.get("/api/vehicles", base_url=tv.BASE).get_json() == []
    db.execute("INSERT INTO settings (key, value) VALUES ('language', 'EN')")
    db.commit()
    for url in ("/", "/trips?from=2026-07-01&to=2026-07-31", "/charges?from=2026-07-01&to=2026-07-31", "/journeys", "/analysis", "/api/charge/stats",
                "/charges/statement?year=2026&month=07", "/charges/print?year=2026&month=07", "/api/stats", "/api/trail", "/api/vehicle-state",
                "/exports", "/compare", "/route", "/admin", "/api/admin/values", "/api/fahrtenbuch/options"):
        r = c.get(url, base_url=tv.BASE)
        assert r.status_code < 500 and not tv.marks_in(r) and "own-car" not in r.get_data(as_text=True), url
    assert "No vehicle has been assigned" in c.get("/", base_url=tv.BASE).get_data(as_text=True)
    assert not any(tv.DEV1 in q or tv.DEV2 in q for q in influx.queries)
    assert c.post("/api/journeys", base_url=tv.BASE, json={"title": "x", "date_from": "2026-07-01", "date_to": "2026-07-02"}).status_code == 403


def test_assignment_and_all_vehicles(two):
    app_module, db, _ = two
    admin = tv.client(app_module, tv.ADMIN)

    def put(**body):
        return admin.post(f"/api/admin/users/{tv.DRIVER}/vehicles", base_url=tv.BASE, json=body).get_json()
    assert put(vehicle_ids=[2]) == {"ok": True, "vehicle_ids": [2], "all_vehicles": False}
    assert _plates(app_module, tv.DRIVER) == [tv.PLATE2]
    put(vehicle_ids=[])
    assert _plates(app_module, tv.DRIVER) == []
    put(vehicle_ids=[], all_vehicles=True)
    assert _plates(app_module, tv.DRIVER) == [tv.PLATE1, tv.PLATE2]


def test_deleting_the_last_assigned_vehicle_opens_nothing(two):
    app_module, db, _ = two
    assert tv.client(app_module, tv.ADMIN).delete("/api/vehicles/1", base_url=tv.BASE).status_code == 200
    assert _plates(app_module, tv.DRIVER) == []
    trash = db.execute("SELECT id FROM vehicle_trash").fetchone()[0]
    assert tv.client(app_module, tv.ADMIN).post(f"/api/vehicles/trash/{trash}/restore", base_url=tv.BASE).status_code == 200
    assert _plates(app_module, tv.DRIVER) == [tv.PLATE1]


def test_vehicle_without_device_does_not_show_the_default_device(two, monkeypatch):
    import config
    app_module, db, influx = two
    monkeypatch.setattr(config, "INFLUX_DEVICE", tv.DEV2)
    db.execute("UPDATE vehicles SET device = NULL WHERE id = 1")
    db.commit()
    c = tv.client(app_module, tv.DRIVER)
    for url in ("/trips?from=2026-07-01&to=2026-07-31", "/api/trail", "/api/vehicle-state", "/", "/analysis"):
        assert not tv.marks_in(c.get(url, base_url=tv.BASE)), url
    assert not any(tv.DEV2 in q for q in influx.queries)
