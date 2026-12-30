"""Values straight from TeslaMate (teslamate_mqtt.py, blueprints/teslamate_admin.py)."""

import json
import time

import pytest

import teslamate_mqtt as tm

T0 = 1_800_000_000.0


class Car:
    def __init__(self):
        self.f, self.t, self.rows = tm.Feed(), T0, []
        for k, v in (("state", "online"), ("battery_level", "80"), ("speed", ""), ("odometer", "1000.4"),
                     ("outside_temp", "3.5"), ("rated_battery_range_km", "401"), ("shift_state", "P"),
                     ("location", '{"latitude": 50.0, "longitude": 10.0}')):
            self.f.message(k, v, True, self.t)

    def say(self, **kv):
        for k, v in kv.items():
            self.f.message(k, json.dumps(v) if isinstance(v, dict) else str(v), False, self.t)

    def run(self, seconds):
        for _ in range(seconds):
            self.t += 1
            row = self.f.tick(self.t)
            if row:
                self.rows.append((self.t - T0, row))


def _at(lat):
    return {"latitude": lat, "longitude": 10.0}


def test_retained_values_alone_store_nothing():
    c = Car()
    c.run(120)
    assert c.rows == []


def test_summary_shows_which_car_arrives():
    c = Car()
    c.f.message("display_name", "Mein Auto", True, T0)
    assert c.f.summary() == {"name": "Mein Auto", "soc": 80, "km": 1000.4, "position": True}
    c.run(10)
    assert c.rows == []                                      # a name is no value to store
    assert tm.Feed().summary() == {"name": "", "soc": None, "km": None, "position": False}
    assert tm.Link(None).received() is None


def test_drive_stop_and_charge():
    c = Car()
    c.say(state="driving", shift_state="D", speed=50, power=12, location=_at(50.001), vin="X")
    c.run(3)
    assert c.rows[0][1] == {"s": 80, "v": 50, "p": 12, "od": 1000.4, "et": 3.5, "r": 401, "pk": 0, "la": 50.001, "lo": 10.0}
    for i in range(10):                                      # every 2.5 s: every change is kept
        c.say(location=_at(50.002 + i / 1e3))
        c.run(3)
    assert len(c.rows) == 11
    c.say(speed=0)
    c.run(130)                                               # traffic light: a point a minute, not parked
    assert len(c.rows) == 14 and all(r["v"] == 0 and r["pk"] == 0 for _, r in c.rows[11:])
    n = len(c.rows)
    c.say(state="online", shift_state="P", speed="")
    c.run(300)
    assert [r["pk"] for _, r in c.rows[n:]] == [1, 1, 1] and c.rows[-1][1]["v"] == 0
    c.say(inside_temp=21)
    c.run(5)
    assert len(c.rows) == n + 3                              # asleep or parked: temperatures alone are nothing
    c.say(state="charging", battery_level=81)
    c.run(5)
    assert len(c.rows) == n + 4 and c.rows[-1][1]["s"] == 81


def test_silence_ends_the_drive():
    c = Car()
    c.say(state="driving", shift_state="D", speed=90)
    c.run(3600)
    assert len(c.rows) == 1 + 9 and c.rows[-1][0] < 700


def test_frozen_position_is_left_out():
    c = Car()
    for i in range(20):
        c.say(state="driving", shift_state="D", speed=60, location=_at(50.0 if i % 5 == 4 else 51 + i / 1e3))
        c.run(5)
    without = [i for i, (_, r) in enumerate(c.rows) if "la" not in r]
    assert len(c.rows) == 20 and without == [4, 9, 14, 19]


def test_old_teslamate_with_single_topics_and_nonsense():
    c = tm.Feed()
    for k, v in (("latitude", "50.1"), ("longitude", "10.2"), ("speed", "30"), ("battery_level", "nil"),
                 ("location", "nil"), ("power", "NaN")):
        c.message(k, v, False, T0)
    row = c.tick(T0 + 2)
    assert row == {"v": 30, "pk": 0, "la": 50.1, "lo": 10.2}


class FakeLink(tm.Link):
    def __init__(self):
        super().__init__(None)
        self.started = []

    def start(self, cfg):
        self.started.append(cfg)
        self.cfg = cfg


@pytest.fixture
def client(app_module, db, monkeypatch):
    db.execute("INSERT INTO vehicles (id, plate, name, device) VALUES (1, 'EV1', 'Eins', 'dev1')")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) "
               "VALUES (1, 'admin', 'x', 1, 1), (2, 'gast', 'x', 0, 1)")
    db.commit()
    monkeypatch.setattr(tm, "link", FakeLink())
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as c:
        _login(c, "1")
        yield c


def _login(c, uid):
    with c.session_transaction() as s:
        s["_user_id"], s["_fresh"] = uid, True


GOOD = {"device": "dev1", "host": "mqtt://192.0.2.5/", "port": "1883", "user": "u", "password": "geheim", "car": "1"}


def test_settings_keep_the_password_secret(client, db):
    r = client.post("/api/admin/teslamate", json=GOOD)
    assert r.status_code == 200 and r.get_json()["has_password"] and b"geheim" not in r.data
    assert tm.link.started[-1] == {"device": "dev1", "host": "192.0.2.5", "port": 1883, "user": "u", "password": "geheim", "car": 1}
    assert b"geheim" not in client.get("/api/admin/teslamate").data
    assert "teslamate_mqtt" not in client.get("/api/settings").get_data(as_text=True)
    client.post("/api/admin/teslamate", json={**GOOD, "password": "", "car": 2})
    assert tm.link.started[-1]["password"] == "geheim" and tm.link.started[-1]["car"] == 2
    client.post("/api/admin/teslamate", json={**GOOD, "password": "", "host": "evil.example"})
    assert tm.link.started[-1]["password"] == ""             # another broker does not get it
    client.post("/api/admin/teslamate", json={**GOOD, "device": "", "host": ""})
    assert tm.link.started[-1] is None
    for bad in ({"port": "x"}, {"port": 70000}, {"car": 0}, {"host": ""}, {"host": "a b"}, {"device": "nix"}):
        assert client.post("/api/admin/teslamate", json={**GOOD, **bad}).status_code == 400
    _login(client, "2")
    assert client.get("/api/admin/teslamate").status_code in (302, 401, 403)


def test_other_sources_wait_while_teslamate_delivers(client, monkeypatch):
    from blueprints import ha_link
    written = []
    monkeypatch.setattr(ha_link, "_influx", lambda: "w")
    monkeypatch.setattr(ha_link, "influx_write_v", lambda w, d, v, ts: written.append(d))
    tok = client.post("/api/admin/ha-export", json={"receive": ["dev1"], "action": "regenerate"}).get_json()["token"]
    client.post("/api/admin/teslamate", json=GOOD)

    def send():
        client.post("/api/ha/state", headers={"Authorization": "Bearer " + tok},
                    json={"device": "dev1", "rows": [{"ts": int(time.time()), "v": {"s": 50}}]})
        return len(written)
    assert send() == 1                                       # TeslaMate silent: Home Assistant counts
    tm.link.last_message = time.time()
    assert send() == 1 and tm.feeds("dev1") and not tm.feeds("dev2")
    tm.link.last_message -= 700
    assert send() == 2
