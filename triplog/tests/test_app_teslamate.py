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


@pytest.mark.parametrize("per_second", [1, 2, 3, 5, 10])
def test_many_messages_do_not_hold_back_the_drive(per_second):
    """TeslaMate passes on Tesla's stream: several messages a second and never a pause."""
    f, rows = tm.Feed(), []
    for k, v in (("state", "driving"), ("shift_state", "D"), ("battery_level", "80")):
        f.message(k, v, True, T0)
    for i in range(300 * per_second):
        t = T0 + i / per_second
        f.message("speed", str(50 + i % 7), False, t)
        f.message("location", json.dumps(_at(50 + i * 1e-5)), False, t)
        if i % per_second == per_second - 1 and (row := f.tick(t + 0.01)):
            rows.append((t, row))
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    assert len(rows) >= 95 and max(gaps) <= 3.1 and all("la" in r for _, r in rows)


def test_standing_still_changes_are_shown_not_stored():
    c, shown = Car(), []
    for i in range(60):
        c.say(outside_temp=5 + i // 20, power=-(i // 20))
        c.run(1)
        if v := c.f.live(c.t):
            shown.append(v)
    assert len(c.rows) == 1 and 3 <= len(shown) <= 31 and shown[-1]["et"] == 7 and shown[-1]["pk"] == 1
    c.run(5)
    c.f.live(c.t)                                            # the last change, then nothing new
    assert c.f.live(c.t + 60) is None


def test_poller_keeps_newer_shown_values(app_module):
    old = {"ext_temp": 7, "lat": 1, "speed": 0, "time": "2026-01-01T10:05:00Z",
           "field_times": {"ext_temp": "2026-01-01T10:05:00Z", "lat": "2026-01-01T10:05:00Z", "speed": "2026-01-01T10:00:00Z"}}
    fresh = {"ext_temp": 5, "lat": 2, "speed": 3, "soc": 50, "time": "2026-01-01T10:01:00Z",
             "field_times": dict.fromkeys(("ext_temp", "lat", "speed", "soc"), "2026-01-01T10:01:00Z")}
    m = app_module._merge_stored(old, fresh, True)
    assert (m["ext_temp"], m["lat"], m["speed"], m["soc"], m["time"]) == (7, 2, 3, 50, "2026-01-01T10:05:00Z")
    assert m["field_times"]["ext_temp"].startswith("2026-01-01T10:05") and m["field_times"]["speed"].startswith("2026-01-01T10:01")
    assert app_module._merge_stored(old, fresh, False)["ext_temp"] == 5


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


def test_tls_is_optional_and_checks_the_certificate(client, monkeypatch):
    import paho.mqtt.client as mqtt
    assert client.post("/api/admin/teslamate", json=GOOD).get_json()["tls"] is False and "tls" not in tm.link.started[-1]
    assert client.post("/api/admin/teslamate", json={**GOOD, "tls": True}).get_json()["tls"] is True
    calls = []
    monkeypatch.setattr(mqtt.Client, "tls_set", lambda self, *a, **k: calls.append((a, k)))
    monkeypatch.setattr(mqtt.Client, "connect_async", lambda self, *a, **k: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: None)
    for cfg in ({**tm.link.started[0]}, {**tm.link.started[-1]}):
        link = tm.Link(None)
        link.start(cfg)
        link._stop.set()
    assert calls == [((), {})]                               # only the second one, with the default check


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
