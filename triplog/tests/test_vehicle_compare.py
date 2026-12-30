"""Two vehicles under the same conditions (vehicle_compare.py): the answer must
follow the cars, not the roads and seasons they happened to see."""

import random

import pytest

import vehicle_compare as vc


def _trips(a, b, c, n=300, v=(35, 115), t=(-3, 25), seed=1, noise=1.0):
    """Trips of a car with a known consumption: a + b*(v/100)^2*air + c*cold."""
    rnd, out = random.Random(seed), []
    for i in range(n):
        s, temp = rnd.uniform(*v), rnd.uniform(*t)
        cons = a + b * (s / 100) ** 2 * 293.15 / (273.15 + temp) + c * max(0, 15 - temp) + rnd.gauss(0, noise)
        km = rnd.uniform(20, 90)
        out.append({"id": i, "start": f"2026-{1 + i % 12:02d}-05T08:00:00", "end": "", "km": km, "kwh": cons * km / 100,
                    "cons": round(cons, 1), "v": round(s, 1), "temp": round(temp, 1), "stood_h": 0.5, "rain": 0,
                    "temp_src": "car", "soc_start": 80, "soc_end": 60})
    return out


def test_the_thirstier_car_is_found_although_its_plain_average_is_lower():
    """Car b uses 15 % less everywhere, but drives fast in winter; a potters in summer."""
    a = vc.side(_trips(14, 6, 0.3, v=(35, 90), t=(5, 25)), None)
    b = vc.side(_trips(14 * .85, 6 * .85, 0.3 * .85, v=(60, 118), t=(-5, 15), seed=2), None)
    plain = [sum(t["cons"] for t in s["points"]) / len(s["points"]) for s in (a, b)]
    assert plain[1] > plain[0] * 0.95                 # the averages say: about the same or worse
    r = vc.compare(a, b)
    assert r["ok"] and -18 < r["fair"]["pct"] < -12
    assert r["fair"]["low"] <= r["fair"]["pct"] <= r["fair"]["high"]
    assert r["measured"]["agree"] and r["measured"]["diff"] < 0


def test_the_same_car_twice_is_no_difference():
    r = vc.compare(vc.side(_trips(15, 5, 0.3), None), vc.side(_trips(15, 5, 0.3, seed=9), None))
    assert abs(r["fair"]["pct"]) < 1.5


def test_without_common_ground_there_is_no_answer():
    r = vc.compare(vc.side(_trips(15, 5, 0.3, v=(26, 45)), None), vc.side(_trips(15, 5, 0.3, v=(85, 120)), None))
    assert r["fair"] is None and r["ok"] is False


def test_too_few_trips_and_a_wrong_meter_are_told():
    few = vc.side(_trips(15, 5, 0.3, n=3), None)
    assert few["model"] is None and few["checks"][0]["key"] == "model" and not few["usable"]
    good = vc.side(_trips(15, 5, 0.3), None)
    mean = next(c for c in good["checks"] if c["key"] == "meter")["value"]
    assert good["usable"]
    assert not vc.side(_trips(15, 5, 0.3), mean * 0.8)["usable"]          # trips claim 25 % more than was charged
    assert vc.side(_trips(15, 5, 0.3), mean * 1.08)["usable"]             # the parked car drew a little


def test_values_outside_the_driven_range_are_marked():
    s = vc.side(_trips(15, 5, 0.3, v=(45, 95), t=(5, 20)), None)
    known = lambda v, t: s["sheet"][vc.SPEEDS.index(v)][vc.TEMPS.index(t)][1]
    assert known(60, 10) and not known(130, 10) and not known(60, -10)


@pytest.fixture
def client(app_module, db):
    db.execute("INSERT INTO vehicles (id, plate, device, name) VALUES (1, 'EV1', 'dev1', 'Eins')")
    db.execute("INSERT INTO vehicles (id, plate, device, name) VALUES (2, 'EV2', 'dev2', 'Zwei')")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) VALUES (1, 'a', 'x', 1, 1)")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) VALUES (2, 'b', 'x', 0, 1)")
    db.execute("INSERT INTO user_vehicle_access (user_id, vehicle_id) VALUES (2, 1)")
    for dev, f in (("dev1", 1.0), ("dev2", 0.8)):
        for i, t in enumerate(_trips(15 * f, 5 * f, 0.3 * f, n=120, seed=3)):
            h = t["km"] / t["v"]
            end = f"{8 + int(h):02d}:{int(h % 1 * 60):02d}:00"
            db.execute("INSERT INTO trips (device, start_time, end_time, distance_km, energy_kwh, temp_c, start_address, start_lat) "
                       "VALUES (?, ?, ?, ?, ?, ?, 'Geheimweg 1', 53.1)",
                       (dev, f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}T08:00:00", f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}T{end}",
                        t["km"], t["kwh"], t["temp"]))
    db.commit()
    import blueprints.compare as cmp
    cmp._cache.clear()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def login(uid):
        c = app_module.app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(uid)
        return c
    return login


def test_api_compares_and_keeps_to_the_users_vehicles(client):
    c = client(1)
    d = c.get("/api/compare?a=1&b=2").get_json()
    assert -24 < d["fair"]["pct"] < -16 and d["a"]["name"] == "Eins" and d["a"]["n"] > 80
    d = c.get("/api/compare?a=1&b=2&period=year").get_json()           # the trips are older than that
    assert d["fair"] is None and d["a"]["model"] is None
    assert c.get("/api/compare?a=1&b=1").status_code == 404
    assert client(2).get("/api/compare?a=1&b=2").status_code == 404    # not this user's car
    assert client(1).get("/compare").status_code == 200


def test_training_data_hold_the_trips_but_no_places(client):
    r = client(2).get("/api/model-training.csv?vehicle=1")
    text = r.get_data().decode("utf-8-sig")
    assert r.status_code == 200 and len(text.strip().splitlines()) == 121
    assert "Geheimweg" not in text and "EV1" not in text and "53,1" not in text and "dev1" not in text
    assert client(2).get("/api/model-training.csv?vehicle=2").status_code == 404
