"""Values from Home Assistant (blueprints/ha_link.py) and the direction per vehicle."""

import json
import time

import pytest


@pytest.fixture
def client(app_module, db, monkeypatch):
    db.execute("INSERT INTO vehicles (id, plate, name, device) VALUES (1, 'EV1', 'Eins', 'dev1'), (2, 'EV2', NULL, 'dev2')")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) VALUES (1, 'admin', 'x', 1, 1)")
    db.commit()
    from blueprints import ha_link
    c = type("C", (), {})()
    c.written, c.timer, c.live, c.err = [], [], [], None
    monkeypatch.setattr(ha_link, "_influx", lambda: "w")
    monkeypatch.setattr(ha_link, "influx_write_v", lambda w, d, v, ts: c.err or c.written.append((d, v, ts)))
    monkeypatch.setattr(ha_link, "reset_device_timer", c.timer.append)
    monkeypatch.setattr(ha_link, "sse_publish", lambda d, v: c.live.append((d, v)))
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as admin:
        with admin.session_transaction() as s:
            s["_user_id"], s["_fresh"] = "1", True
        c.admin, c.ha = admin, app_module.app.test_client()
        yield c


def _setup(c, receive=("dev1",), send=("dev2",)):
    r = c.admin.post("/api/admin/ha-export", json={"devices": list(send), "receive": list(receive), "action": "regenerate"})
    return {"Authorization": "Bearer " + r.get_json()["token"]}


def test_token_is_required(client):
    assert client.ha.get("/api/ha/targets").status_code == 503
    head = _setup(client)
    for h in ({}, {"Authorization": "Bearer falsch"}, {"Authorization": "Bearer fälsch"}):
        assert client.ha.get("/api/ha/targets", headers=h).status_code == 401
        r = client.ha.post("/api/ha/state", headers=h, json={"device": "dev1", "rows": []})
        assert r.status_code == 401 and r.get_json()["error"] == "unauthorized"
    r = client.ha.get("/api/ha/targets", headers=head).get_json()
    assert r["vehicles"] == [{"device": "dev1", "plate": "EV1", "name": "Eins", "model": ""}]


def test_one_direction_only(client):
    head = _setup(client, receive=["dev1"], send=["dev1", "dev2"])
    d = {v["device"]: v["direction"] for v in client.admin.get("/api/admin/ha-export").get_json()["vehicles"]}
    assert d == {"dev1": "receive", "dev2": "send"}
    now = int(time.time())
    r = client.ha.post("/api/ha/state", headers=head, json={"device": "dev2", "rows": [{"ts": now, "v": {"s": 50}}]})
    assert r.status_code == 403 and not client.written
    # A page from before the update does not know "receive": the setting stays.
    client.admin.post("/api/admin/ha-export", json={"devices": ["dev1"], "action": "save"})
    d = {v["device"]: v["direction"] for v in client.admin.get("/api/admin/ha-export").get_json()["vehicles"]}
    assert d == {"dev1": "receive", "dev2": "off"}


def test_values_are_checked_and_stored(client):
    head, now = _setup(client), int(time.time())
    rows = [{"ts": now - 20, "v": {"s": 55.55, "v": 48.26, "la": 50.1234567, "lo": 10.0, "pk": 0, "et": -3.4, "od": 12345.67}},
            {"ts": 5, "v": {"s": 1}}, "x", {"ts": now, "v": None}, {"ts": now - 12, "v": {"foo": 1}},
            {"ts": now - 10, "v": {"s": 101, "v": True, "la": 0, "lo": 0, "hk": "1", "pk": 1}}]
    r = client.ha.post("/api/ha/state", headers=head, json={"device": "dev1", "rows": rows})
    assert r.get_json() == {"ok": True, "stored": 2}
    dev, v, ts = client.written[0]
    assert (dev, ts) == ("dev1", now - 20)
    assert v["la"] == 50.123457 and v["v"] == 48.3 and v["et"] == -3 and v["od"] == 12345.7 and "pk" not in v
    assert client.written[1][1] == {"pk": True}
    assert client.timer == ["dev1"] and client.live == [("dev1", {"pk": True})]
    nan = '{"device": "dev1", "rows": [{"ts": %d, "v": {"s": NaN, "v": 1e999}}]}' % now
    assert client.ha.post("/api/ha/state", headers=head, data=nan).get_json()["stored"] == 0


def test_errors_let_the_sender_repeat(client):
    head, now = _setup(client), int(time.time())
    row = {"ts": now, "v": {"s": 50}}
    client.err = "influx down"
    assert client.ha.post("/api/ha/state", headers=head, json={"device": "dev1", "rows": [row]}).status_code == 503
    for bad in ([], {"device": "dev1"}, {"device": "dev1", "rows": [row] * 501}):
        assert client.ha.post("/api/ha/state", headers=head, data=json.dumps(bad)).status_code == 400
    assert not client.timer
