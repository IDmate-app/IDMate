"""routeplan.plan_trip from start to destination with a stand-in for every server: the map server's
/route, /height, /trace_attributes and /sources_to_targets and Open-Meteo, answered from JSON
made here. A made-up motorway along the equator with made-up chargers; no network."""

import json
import math
import threading
import time
import urllib.parse

import pytest

import routeplan
from routeplan import polyline, speed
from routeplan.chargers import Charger, ChargerIndex, distance_m
from routeplan.limits import UNLIMITED

URL = "http://valhalla.test"
KM = 600
START = (0.0, 0.0)
DEST = (0.0, KM / 111.32)
CAR = {"capacity_wh": 77_000, "outside_c": 10.0, "gtx": False, "recent_factor": 1.0}
RULES = {"at_charger": 10.0, "at_destination": 15.0, "charge_up_to": 80.0, "min_kw": 100}


def lon(km):
    return km / 111.32


def chargers():
    """A fast charger every 40 km, every third a little off the road, of a few networks."""
    nets = ["IONITY GmbH", "EnBW", "Tesla Germany GmbH", "Aral pulse", "made-up op"]
    out = []
    for k, km in enumerate(range(20, KM, 40)):
        off = 400.0 if k % 3 == 2 else 30.0
        out.append(Charger((off / 111_320.0, lon(km)), (150, 300, 400)[k % 3], 6, nets[k % len(nets)]))
    # a slow one by the road, never planned
    out.append(Charger((0.0, lon(300.5)), 22, 2, "made-up op"))
    return ChargerIndex(out)


class Servers:
    """The map server and the weather service as the planner sees them: straight roads between the
    waypoints, a point every 250 m, 50 km/h for the first and last 2 km, 130 between."""

    def __init__(self, fail=(), limit=UNLIMITED):
        self.fail = set(fail)
        self.limit = limit
        self.asked = []
        self.lock = threading.Lock()

    def __call__(self, url, body, timeout):
        with self.lock:
            self.asked.append((url, json.loads(body) if body else None))
        for f in self.fail:
            if f in url:
                raise IOError("HTTP 503")
        if url.startswith(URL + "/route"):
            return self.route(json.loads(body))
        if url.startswith(URL + "/height"):
            shape = json.loads(body)["shape"]
            # a gentle hill in the middle
            return json.dumps({"height": [round(100 + 300 * math.exp(-((p["lon"] - lon(300)) / lon(80)) ** 2)) for p in shape]})
        if url.startswith(URL + "/trace_attributes"):
            n = len(polyline.decode6(json.loads(body)["encoded_polyline"]))
            edges = [{"speed_limit": "unlimited" if self.limit == UNLIMITED else self.limit,
                      "begin_shape_index": a, "end_shape_index": min(n - 1, a + 40)} for a in range(0, n - 1, 40)]
            return json.dumps({"edges": edges})
        if url.startswith(URL + "/sources_to_targets"):
            q = json.loads(body)
            rows = [[{"distance": distance_m((s["lat"], s["lon"]), (t["lat"], t["lon"])) * 1.4 / 1000,
                      "time": distance_m((s["lat"], s["lon"]), (t["lat"], t["lon"])) * 1.4 / 13.9}
                     for t in q["targets"]] for s in q["sources"]]
            return json.dumps({"sources_to_targets": rows})
        if url.startswith("https://api.open-meteo.com/"):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            n = len(qs["latitude"][0].split(","))
            t0 = int(time.time()) // 3600 * 3600 - 3600
            hours = [t0 + h * 3600 for h in range(48)]
            one = {"hourly": {"time": hours, "temperature_2m": [8.0] * 48, "wind_speed_10m": [4.0] * 48,
                              "wind_direction_10m": [270.0] * 48, "precipitation": [0.0] * 48}}
            return json.dumps([one] * n if n > 1 else one)
        raise AssertionError("no such server: " + url)

    def route(self, q):
        locs = [(loc["lat"], loc["lon"]) for loc in q["locations"]]
        legs = []
        total_km = 0.0
        for a, b in zip(locs, locs[1:]):
            d = distance_m(a, b)
            n = max(1, int(d / 250))
            pts = [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n + 1)]
            mans = []
            done = 0.0
            for km, kmh in ((min(2.0, d / 3000), 50.0), (max(0.0, d / 1000 - min(4.0, d / 1500)), 130.0), (min(2.0, d / 3000), 50.0)):
                mans.append({"length": km, "time": km / kmh * 3600, "type": 1, "instruction": "on"})
                done += km
            mans.append({"length": 0.0, "time": 0.0, "type": 4})
            s = sum(m["time"] for m in mans)
            legs.append({"shape": polyline.encode6(pts), "maneuvers": mans, "summary": {"length": done, "time": s}})
            total_km += done
        return json.dumps({"trip": {"legs": legs, "summary": {"length": total_km, "time": sum(l["summary"]["time"] for l in legs)}}})

    def routes(self):
        return [q for u, q in self.asked if u.endswith("/route")]


@pytest.fixture(autouse=True)
def _fresh():
    routeplan.clear_caches()
    yield
    routeplan.clear_caches()


def plan(servers, soc=80.0, **kw):
    args = dict(soc_percent=soc, car=CAR, rules=RULES, valhalla_url=URL, http=servers, index=chargers())
    args.update(kw)
    return routeplan.plan_trip(START, DEST, **args)


def test_a_long_trip_with_its_stops():
    s = Servers()
    t0 = time.process_time()
    r = plan(s)
    cpu = time.process_time() - t0
    json.dumps(r)                                           # JSON as it is
    assert cpu < 15.0, "%.1f s" % cpu
    assert r["short_pct"] == 0.0
    assert r["arrive_pct"] >= RULES["at_destination"] - 0.05
    assert 1 <= len(r["stops"]) <= 3
    for st in r["stops"]:
        assert st["arrive_pct"] >= RULES["at_charger"] - 0.05
        assert st["leave_pct"] <= RULES["charge_up_to"] + 0.5 and st["kw"] >= 100
        assert set(st) >= {"name", "operator", "network", "kw", "points", "lat", "lon", "at_m", "arrive_pct", "leave_pct",
                           "charge_min", "eta_s", "leg_kmh"}
    assert [st["at_m"] for st in r["stops"]] == sorted(st["at_m"] for st in r["stops"])
    assert [st["eta_s"] for st in r["stops"]] == sorted(st["eta_s"] for st in r["stops"])
    # the route over the stops: asked with the chargers as waypoints kept off the motorway beside them
    assert r["route"]["over_stops"]
    over = s.routes()[-1]["locations"]
    assert len(over) == len(r["stops"]) + 2
    assert all(loc.get("search_filter") == {"max_road_class": "primary"} and loc["search_cutoff"] == 300 for loc in over[1:-1])
    assert "search_filter" not in over[0] and "search_filter" not in over[-1]
    assert r["route"]["distance_m"] == pytest.approx(KM * 1000, rel=0.02)
    assert 2 <= len(r["route"]["points"]) <= 4000
    assert r["route"]["points"][0] == [0.0, 0.0]
    # times: the drive, the charging and a few minutes for each stop
    assert r["trip_min"] == pytest.approx(r["drive_min"] + sum(st["charge_min"] + 3.0 for st in r["stops"]), abs=0.3)
    assert r["charge_min"] == pytest.approx(sum(st["charge_min"] for st in r["stops"]), abs=0.3)
    # the speeds per stretch: open motorway without a limit, weighed from 120 to 160
    sp = r["speed"]
    assert sp is not None and len(sp["kmh"]) == len(r["stops"]) + 1
    assert all(v in speed.SPEEDS for v in sp["kmh"])
    assert len(sp["weighed"]) >= 2 and all(set(o) == {"kmh", "trip_min", "stops"} for o in sp["weighed"])
    assert [st["leg_kmh"] for st in r["stops"]] == sp["kmh"][:-1]
    notes = "\n".join(r["notes"])
    assert "heights: " in notes and "points, 100-" in notes
    assert "weather of Open-Meteo" in notes
    assert "limits: 6 of 6 pieces" in notes
    assert "charging plan fast" in notes and "energy: drive" in notes
    assert r["requests"] <= 3


def test_no_stop_for_a_short_trip():
    s = Servers()
    r = routeplan.plan_trip(START, (0.0, lon(150)), soc_percent=80.0, car=CAR, rules=RULES, valhalla_url=URL, http=s,
                            index=chargers())
    assert r["stops"] == [] and r["short_pct"] == 0.0 and not r["route"]["over_stops"]
    assert len(s.routes()) == 1
    assert r["trip_min"] == r["drive_min"]


def test_failures_are_noted_and_planned_without():
    s = Servers(fail=("/height", "/trace_attributes", "open-meteo"))
    r = plan(s)
    notes = "\n".join(r["notes"])
    assert "heights: failed: HTTP 503" in notes
    assert "weather: none (HTTP 503) - planned without it" in notes
    assert "limits: 0 of 6 pieces - the route's own speeds" in notes
    assert r["speed"] is None
    assert r["stops"] and r["short_pct"] == 0.0


def test_switched_off_and_a_limit_of_120_everywhere():
    s = Servers(limit=120)
    r = plan(s, use_weather=False, use_heights=False)
    notes = "\n".join(r["notes"])
    assert "heights: off" in notes and "weather: off" in notes
    assert not any("open-meteo" in u or u.endswith("/height") for u, _ in s.asked)
    # 120 everywhere: no speed above it changes anything, no advice
    assert r["speed"] is None
    assert r["stops"]
    r = plan(Servers(), use_limits=False)
    assert r["speed"] is None and "limits: off" in "\n".join(r["notes"])


def test_own_stop_at_a_charger_is_a_charging_stop():
    idx = chargers()
    own = next(c for c in idx.all(100) if abs(c.at[1] - lon(100)) < 1e-9)
    s = Servers()
    r = plan(s, via=[(own.at[0] + 0.0003, own.at[1])], index=idx)
    assert any(abs(st["lon"] - own.at[1]) < 1e-9 for st in r["stops"])
    assert any("1 own stop(s) at a charger" in n for n in r["notes"])


def test_the_eco_route_and_the_map_server_required():
    s = Servers()
    plan(s, kind="eco", speed_advice=False)
    assert all(q["costing_options"] == {"auto": {"top_speed": 120}} for q in s.routes())
    with pytest.raises(routeplan.valhalla.NotConfigured):
        plan(Servers(), valhalla_url="")


def test_rules_and_car_as_the_server_has_them():
    # a strong charge level and a curve of IDmate's own model
    car = dict(CAR, curve=[[50, 15.0], [100, 17.5], [130, 21.0], [160, 26.0]])
    r = plan(Servers(), soc=95.0, car=car, rules=dict(RULES, at_destination=10.0, preferred=["ionity"]))
    assert r["arrive_pct"] >= 10.0 - 0.05
    # the chosen network where it reaches
    assert r["stops"] and all(st["network"] == "ionity" for st in r["stops"])
