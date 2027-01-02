"""Trip tags: everybody manages the own ones, a shared one belongs to the administrators."""
import pytest

import two_vehicles as tv


@pytest.fixture
def two(app_module, db, monkeypatch):
    tv.offline(monkeypatch)
    tv.fill(db)
    return app_module, db


def _delete(c, field, name):
    return c.post("/api/admin/delete-value", base_url=tv.BASE, json={"field": field, "name": name, "confirm": name})


def test_purpose_of_somebody_else_stays_as_it_is(two):
    app_module, db = two
    db.execute("INSERT INTO purpose_meta (name, color, is_private, is_main, sort_order, created_by) VALUES ('Business', '#112233', 0, 1, 1, 1)")
    db.commit()
    c = tv.client(app_module, tv.DRIVER)
    body = {"name": "Business", "color": "#ffffff", "is_private": 1}
    c.post("/api/purpose-meta", base_url=tv.BASE, json=body)
    assert c.post("/api/purpose-meta", base_url=tv.BASE, json=body).status_code == 403
    row = db.execute("SELECT color, is_private, is_main, created_by FROM purpose_meta WHERE name = 'Business'").fetchone()
    assert tuple(row) == ("#112233", 0, 1, 1)


def test_default_purpose_is_set_by_administrators(two):
    app_module, db = two
    db.execute("INSERT INTO purpose_meta (name, is_main) VALUES ('Business', 1)")
    db.commit()
    body = {"name": "Club", "color": "#112233", "is_main": 1}
    assert tv.client(app_module, tv.DRIVER).post("/api/purpose-meta", base_url=tv.BASE, json=body).status_code == 200
    assert [r[0] for r in db.execute("SELECT name FROM purpose_meta WHERE is_main = 1")] == ["Business"]
    assert tv.client(app_module, tv.ADMIN).post("/api/purpose-meta", base_url=tv.BASE, json=body).status_code == 200
    assert [r[0] for r in db.execute("SELECT name FROM purpose_meta WHERE is_main = 1")] == ["Club"]


@pytest.mark.parametrize("user", [tv.DRIVER, tv.FAMILY])
def test_adding_a_used_value_makes_nobody_its_owner(two, user):
    app_module, db = two
    db.execute("INSERT INTO locations (name, lat, lon) VALUES ('Shared place', 48.3, 11.3)")
    db.execute("UPDATE trips SET destination = 'Shared place' WHERE id = 201")
    db.commit()
    c = tv.client(app_module, user)
    assert c.post("/api/preset-values", base_url=tv.BASE, json={"field": "destination", "value": "Shared place"}).status_code == 200
    assert _delete(c, "destination", "Shared place").status_code == 403
    assert db.execute("SELECT COUNT(*) FROM locations WHERE name = 'Shared place'").fetchone()[0] == 1
    assert db.execute("SELECT destination FROM trips WHERE id = 201").fetchone()[0] == "Shared place"


def test_own_value_until_others_use_it(two):
    app_module, db = two
    c = tv.client(app_module, tv.DRIVER)
    c.post("/api/preset-values", base_url=tv.BASE, json={"field": "visit_reason", "value": "Training"})
    c.post("/api/trips/101", base_url=tv.BASE, json={"visit_reason": "Training"})
    db.execute("UPDATE trips SET visit_reason = 'Training' WHERE id = 201")
    db.commit()
    assert _delete(c, "visit_reason", "Training").status_code == 403
    db.execute("UPDATE trips SET visit_reason = '' WHERE id = 201")
    db.commit()
    assert _delete(c, "visit_reason", "Training").status_code == 200


def test_offered_values_come_from_the_own_vehicle(two):
    app_module, db = two
    db.execute("INSERT INTO purpose_meta (name, is_main) VALUES ('Business', 1), ('Hobby', 0)")
    db.execute("INSERT INTO preset_values (field, value) VALUES ('destination', 'Elsewhere')")
    db.commit()
    v = tv.client(app_module, tv.DRIVER).get("/api/admin/values", base_url=tv.BASE).get_json()
    assert [d["name"] for d in v["destinations"]] == ["Target own-car"] and [p["name"] for p in v["purpose_meta"]] == ["Business"]
    v = tv.client(app_module, tv.ADMIN).get("/api/admin/values", base_url=tv.BASE).get_json()
    assert {d["name"] for d in v["destinations"]} == {"Target own-car", "Target other-car", "Elsewhere"}
