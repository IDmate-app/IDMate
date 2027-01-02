"""Settings → Interfaces → Mate as a second source: administrators only, secrets only on request."""
import json

import config
import pytest
import two_vehicles as tv


@pytest.fixture
def world(app_module, db, monkeypatch, tmp_path):
    tv.offline(monkeypatch)
    tv.fill(db)
    monkeypatch.setattr(config, "MQTT_TLS_HOST", "mqtt.example.net")
    monkeypatch.setattr(config, "MQTT_AES_KEY", "ab" * 32)
    monkeypatch.setattr(config, "MQTT_CA_FILE", str(tmp_path / "ca.crt"))
    monkeypatch.setenv("MQTT_USERS", "app:one,mate:se:cret")
    return lambda user=tv.ADMIN: tv.client(app_module, user)


def _assign(c, db, device=tv.DEV1, account="mate"):
    vid = db.execute("SELECT id FROM vehicles WHERE device = ?", (device,)).fetchone()[0]
    return c.post(f"/api/admin/second-source/{account}", base_url=tv.BASE, json={"vehicle_id": vid}).status_code


def test_state_and_code(world, db, tmp_path):
    import mqtt_cert
    c = world()
    assert c.post("/api/admin/second-source/mate/qr", base_url=tv.BASE, json={}).status_code == 404      # nobody's yet
    assert _assign(c, db) == 200
    r = c.get("/api/admin/second-source", base_url=tv.BASE)
    s = r.get_json()["senders"][0]
    assert s["missing"] == [] and s["vehicle_id"] and s["last_at"] is None and "cret" not in r.get_data(as_text=True)
    code = json.loads(c.post("/api/admin/second-source/mate/qr", base_url=tv.BASE, json={}).get_json()["text"])
    assert code == {"t": "idmate-send", "v": 1, "host": "mqtt.example.net", "port": config.MQTT_TLS_PORT, "user": "mate",
                    "pass": "se:cret", "key": "ab" * 32}
    mqtt_cert.create(["mqtt.example.net"], str(tmp_path))
    o = c.post("/api/admin/second-source/mate/qr", base_url=tv.BASE, json={}).get_json()
    assert len(json.loads(o["text"])["ca"]) == 64 and len(o["qr"]) > 500


def test_several_senders_for_one_vehicle_in_their_order(world, db, monkeypatch):
    import second_source
    monkeypatch.setenv("MQTT_USERS", f"app:one,zoe:a,mate:b,{tv.DEV1}:c")
    c = world()
    assert _assign(c, db, account="zoe") == 200 and _assign(c, db) == 200 and _assign(c, db, account="zoe") == 200
    assert list(second_source.senders(db).items()) == [("zoe", tv.DEV1), ("mate", tv.DEV1)]
    assert _assign(c, db, account=tv.DEV1) == 404 and _assign(c, db, account="app") == 404 and _assign(c, db, account="else") == 404
    assert [s["account"] for s in c.get("/api/admin/second-source", base_url=tv.BASE).get_json()["senders"]] == ["zoe", "mate"]
    db.execute("UPDATE vehicles SET device = 'new' WHERE device = ?", (tv.DEV1,))
    db.commit()
    assert second_source.senders(db) == {"zoe": "new", "mate": "new"}                   # follows the vehicle
    assert c.post("/api/admin/second-source/zoe", base_url=tv.BASE, json={"vehicle_id": None}).status_code == 200
    assert second_source.senders(db) == {"mate": "new"}


def test_what_is_missing_is_named(world, db, monkeypatch):
    c = world()
    assert _assign(c, db) == 200
    monkeypatch.setenv("MQTT_USERS", "mate:first-one-is-idmate-itself")
    monkeypatch.setattr(config, "MQTT_TLS_HOST", "")
    assert c.get("/api/admin/second-source", base_url=tv.BASE).get_json()["senders"][0]["missing"] == ["host", "account"]
    assert c.post("/api/admin/second-source/mate/qr", base_url=tv.BASE, json={}).status_code == 404


def test_only_for_administrators(world):
    for user in (tv.DRIVER, tv.FAMILY):
        c = world(user)
        assert c.get("/api/admin/second-source", base_url=tv.BASE).status_code in (302, 403)
        for path in ("mate", "mate/qr"):
            assert c.post(f"/api/admin/second-source/{path}", base_url=tv.BASE, json={}).status_code in (302, 403)
