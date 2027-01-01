"""The routes to choose from (L-036): which are shown and what they are called, as Mate Navi does it;
the road chosen kept over the charging stops; the request for each kind. Made-up roads, no network."""

import json
import math

import pytest

import routeplan
from routeplan import choices, direction, polyline, speed, valhalla, weather
from routeplan.chargers import Charger, ChargerIndex, distance_m
from routeplan.choices import Way, alike, pick, roles
from routeplan.nearest import nearest, within
from test_routeplan_trip import CAR, DEST, RULES, START, URL, Servers, chargers, lon


@pytest.fixture(autouse=True)
def _fresh():
    routeplan.clear_caches()
    yield
    routeplan.clear_caches()


def road(off=0.0, n=800, far=3.0):
    """A road from (50, 8) to (50, 8 + far) that runs up to [off] degrees north of the straight one."""
    return [(50.0 + off * math.sin(math.pi * k / n), 8.0 + far * k / n) for k in range(n + 1)]


def way(km, minutes, off=0.0):
    return Way(km, minutes, road(off))


def kinds(got):
    return [(k, w.km) for k, w in got]


def test_one_road_is_one_choice():
    assert kinds(pick([way(200, 120)], way(199, 121), way(198, 125))) == [("fast", 200)]
    assert pick([], None, None) == []


def test_best_fastest_and_shortest_where_they_are_other_roads():
    fast, best, short = way(240, 120, 0.4), way(200, 125, 0.0), way(185, 150, -0.4)
    assert kinds(pick([fast], best, short)) == [("best", 200), ("fast", 240), ("short", 185)]
    # the shortest, when it takes far too long, is none
    assert kinds(pick([fast], best, way(185, 190, -0.4))) == [("best", 200), ("fast", 240)]
    # the room left goes to an alternative
    assert kinds(pick([fast, way(250, 130, 0.9)], best, None)) == [("best", 200), ("fast", 240), ("alt", 250)]
    # only a little shorter: the fastest is the best
    assert kinds(pick([way(200, 120, 0.4)], way(199.5, 121, 0.0), None)) == [("fast", 200)]


def test_alike_by_the_share_of_the_way():
    assert alike(way(200, 120), way(200, 120, 0.001))
    assert not alike(way(200, 120), way(210, 120, 0.3))
    # a detour around one town: still the same road
    bent = road()
    for k in range(400, 420):
        bent[k] = (bent[k][0] + 0.03, bent[k][1])
    assert alike(way(200, 120), Way(203, 122, bent))


def test_names_from_the_figures_shown():
    assert roles([200], [100]) == [[]]
    assert roles([200, 240, 185], [125, 120, 150]) == [["best"], ["fastest"], ["shortest"]]
    assert roles([240, 200], [120, 130]) == [["fastest"], ["best", "shortest"]]
    # the fastest and the shortest at once needs no other word
    assert roles([200, 240], [100, 130]) == [["fastest", "shortest"], []]
    # all about as long: no shortest; the same minutes on the card: the shorter is the fastest
    assert roles([200, 199.9], [100.4, 99.6]) == [[], ["best", "fastest"]]


def test_near_only_looks_around():
    line = road(0.1)
    for p in ((50.05, 8.5), (50.1, 9.5), (49.9, 9.0), (50.0, 7.9)):
        for m in (100.0, 900.0, 5000.0):
            assert within(line, p, m) == (nearest(line, p)[1] <= m)


def test_points_of_the_chosen_road_only_on_long_stretches():
    like = road(0.3)
    km = direction.along(like)[-1] / 1000
    assert 200 < km < 260
    got = direction.anchors(like, [like[0], like[-1]])
    assert [k for k, _ in got] == [1] * len(got) and len(got) == math.ceil(km / 120)
    assert all(p in like for _, p in got)
    # a stop 20 km before the end: no point on the short stretch; one off the road: none for its stretches
    stop = like[-70]
    assert {k for k, _ in direction.anchors(like, [like[0], stop, like[-1]])} == {1}
    assert direction.anchors(like, [like[0], (51.5, 9.5), like[-1]]) == []
    assert direction.anchors(None, [like[0], like[-1]]) == [] and direction.anchors(like, [like[-1], like[0]]) == []


def test_requests_of_each_kind():
    def auto(**kw):
        return valhalla.route_request([START, DEST], **kw).get("costing_options", {}).get("auto")
    assert auto() is None and auto(kind="alt") is None
    assert auto(kind="best") == {"use_distance": 0.33} and auto(kind="short") == {"use_distance": 0.9}
    assert auto(avoid=["tolls", "ferries"]) == {"use_ferry": 0.0, "use_tolls": 0.0}
    assert auto(kind="eco", avoid=["borders", "motorways"]) == {"use_highways": 0.0, "country_crossing_penalty": 3600, "top_speed": 120}
    q = valhalla.route_request([START, (0.0, 1.0), DEST], alternates=2, through=[(1, (0.0, 0.5)), (2, (0.0, 2.0))])
    assert q["alternates"] == 2
    assert [(x["lon"], x.get("type")) for x in q["locations"]][1:4] == [(0.5, "through"), (1.0, "break"), (2.0, "through")]


class Roads(Servers):
    """The stand-in with a slower road beside the fast one as its alternative, and one shorter when the distance weighs."""

    def route(self, q):
        data = json.loads(super().route(q))
        auto = (q.get("costing_options") or {}).get("auto") or {}

        def other(name, off, length, time):
            t = json.loads(json.dumps(data["trip"]))
            pts = [(off * math.sin(math.pi * k / 2000), DEST[1] * k / 2000) for k in range(2001)]
            leg = t["legs"][0]
            leg["shape"] = polyline.encode6(pts)
            for x in [t["summary"], leg["summary"]] + leg["maneuvers"]:
                x["length"] *= length
                x["time"] *= time
            return t
        if auto.get("use_distance") == 0.33:
            if "best" in self.fail:
                raise IOError("HTTP 400")
            return json.dumps({"trip": other("best", 0.3, 0.9, 1.02)})
        if q.get("alternates"):
            data["alternates"] = [{"trip": other("alt", -0.3, 1.05, 1.1)}, {"trip": {"legs": []}}]
        return json.dumps(data)


def test_asked_side_by_side_and_planned_each():
    s = Roads()
    notes = []
    got = routeplan.choose(START, DEST, avoid=["tolls"], valhalla_url=URL, http=s, notes=notes)
    assert [k for k, _ in got] == ["best", "fast", "alt"] and notes[-1].startswith("routes to choose from: best")
    # 600 km: the shortest is not asked for
    assert len(s.routes()) == 2 and all(q["costing_options"]["auto"]["use_tolls"] == 0.0 for q in s.routes())
    # without the one weighed by distance: the others, and a word
    s = Roads(fail=["best"])
    notes = []
    assert [k for k, _ in routeplan.choose(START, DEST, valhalla_url=URL, http=s, notes=notes)] == ["fast", "alt"]
    assert notes[0] == "route best refused: HTTP 400"
    # over the driver's own stop no alternatives are asked for
    s = Roads()
    routeplan.choose(START, DEST, via=[(0.0, lon(200))], valhalla_url=URL, http=s)
    assert not any("alternates" in q for q in s.routes())
    with pytest.raises(Exception):
        routeplan.choose(START, DEST, valhalla_url=URL, http=Roads(fail=["/route"]))


def plan(servers, soc=80.0, **kw):
    args = dict(soc_percent=soc, car=CAR, rules=RULES, valhalla_url=URL, http=servers, index=chargers())
    args.update(kw)
    return routeplan.plan_trip(START, DEST, **args)


def test_the_road_chosen_is_planned_on_and_kept():
    s = Servers()
    base = valhalla.route(URL, [START, DEST], http=s)
    s.asked.clear()
    r = plan(s, base=base, kind="best", avoid=["ferries"])
    qs = s.routes()
    # no base route asked again; over the stops with points of it between, as the kind it is
    assert qs and all(len(q["locations"]) > 2 for q in qs)
    assert any(x.get("type") == "through" for x in qs[-1]["locations"])
    assert qs[-1]["costing_options"]["auto"] == {"use_ferry": 0.0, "use_distance": 0.33}
    breaks = [[(round(x["lat"], 4), round(x["lon"], 4)) for x in q["locations"] if x.get("type") != "through"][1:-1] for q in qs]
    assert [(round(x["lat"], 4), round(x["lon"], 4)) for x in r["stops"]] in breaks

    class Picky(Servers):
        def route(self, q):
            if any(x.get("type") == "through" for x in q["locations"]):
                raise IOError("HTTP 400")
            return super().route(q)
    r2 = plan(Picky(), base=base)
    assert len(r2["stops"]) == len(r["stops"]) and any("asked without them" in n for n in r2["notes"])


def dense_chargers():
    """Chargers every 8 km, of two networks in turn."""
    return ChargerIndex([Charger((0.0003, lon(km)), 300, 6, ("IONITY GmbH", "EnBW")[k % 2]) for k, km in enumerate(range(20, 600, 8))])


def test_another_charger_for_a_stop_and_one_left_out():
    s = Servers()
    idx = dense_chargers()
    r = plan(s, index=idx)
    first = r["stops"][0]
    assert 1 <= len(first["others"]) <= 3 and not first["taken"] and not first["own"]
    o = first["others"][-1]
    at = lambda x: (x["lat"], x["lon"])
    base = valhalla.route(URL, [START, DEST], http=s)
    r2 = plan(s, base=base, take=[at(o)], skip=[at(first)], index=idx)
    assert at(o) in [at(x) for x in r2["stops"]] and at(first) not in [at(x) for x in r2["stops"]]
    assert next(x for x in r2["stops"] if at(x) == at(o))["taken"]
    assert r2["arrive_pct"] >= RULES["at_destination"] - 0.05
    # one only left out: another takes its place
    r3 = plan(s, base=base, skip=[at(first)], index=idx)
    assert r3["stops"] and at(first) not in [at(x) for x in r3["stops"]] and r3["short_pct"] == 0.0
    # a place without a charger is nothing to stop at
    assert len(plan(s, base=base, take=[(1.0, 1.0)], index=idx)["stops"]) == len(r["stops"])


def test_stops_of_the_driver_in_the_plan():
    r = plan(Servers(), soc=70.0, via=[(0.0, lon(60)), (0.0, lon(330))])
    a, b = r["via"]
    assert abs(a["at_m"] - 60_000) < 1500 and abs(b["at_m"] - 330_000) < 1500
    assert 0 < a["pct"] < 70.0 and a["eta_s"] < b["eta_s"] < r["trip_min"] * 60
    # its time has the stops before it in it, its level what was charged there
    before = [x for x in r["stops"] if x["at_m"] < b["at_m"]]
    assert before and b["eta_s"] > before[-1]["eta_s"] + before[-1]["charge_min"] * 60 and b["pct"] < before[-1]["leave_pct"]
    # a stop at a charger is a charging stop: which one is said
    c = min(chargers().near((0.0, lon(300)), 30_000, 100), key=lambda x: distance_m(x.at, (0.0, lon(300))))
    r = plan(Servers(), via=[c.at])
    assert r["via"][0]["stop"] is not None and r["stops"][r["via"][0]["stop"]]["own"]


def test_styles_and_a_speed_of_the_drivers_own():
    s = Servers()
    best, few, quick = (plan(s, style=x) for x in ("optimal", "efficient", "fast"))
    assert len(few["stops"]) <= len(best["stops"]) <= len(quick["stops"])
    assert set(few["speed"]["kmh"]) == {120} and few["trip_min"] >= best["trip_min"] - 1
    assert max(x["leave_pct"] for x in quick["stops"]) <= 65.5
    own = plan(s, speed_kmh=110)
    assert set(own["speed"]["kmh"]) == {110} and own["speed"]["chosen"] and not best["speed"]["chosen"]
    assert own["kwh"] < best["kwh"]
    # the time is the one at the speeds planned with, not the road's own: slower driven, later there
    plain = plan(s, speed_advice=False)
    assert own["drive_min"] > few["drive_min"] > plain["drive_min"] > best["drive_min"]
    for r in (own, few, best, plain):
        assert abs(r["drive_min"] - r["model_drive_min"]) < 1.0 and abs(r["trip_min"] - r["drive_min"] - r["charge_min"] - 3 * len(r["stops"])) < 0.2
        assert all(a["eta_s"] < b["eta_s"] for a, b in zip(r["stops"], r["stops"][1:])) and r["stops"][-1]["eta_s"] < r["trip_min"] * 60
    # also where the limits are not known, and with the recommendation switched off
    for r in (plan(Servers(fail=["/trace_attributes"]), speed_kmh=110), plan(s, speed_kmh=110, speed_advice=False)):
        assert set(r["speed"]["kmh"]) == {110} and r["kwh"] < best["kwh"]
    assert speed.style_of("nope").speeds == speed.SPEEDS


def test_the_weather_of_a_later_start():
    assert weather.days_for(0) == 2 and weather.days_for(-5) == 2 and weather.days_for(3 * 86_400_000) == 6
    assert weather.days_for(40 * 86_400_000) == 16
    import time
    s = Servers()
    plan(s, now=time.time() + 2.5 * 86400)            # not right at a whole day: milliseconds would decide
    asked = [u for u, _ in s.asked if "open-meteo" in u]
    assert len(asked) == 1 and "forecast_days=5" in asked[0]


def test_only_favourites_offered_for_a_stop():
    r = plan(Servers(), rules=dict(RULES, preferred=["ionity"], only=True), index=dense_chargers())
    assert any(x["others"] for x in r["stops"])
    assert all(x["network"] == "ionity" for x in r["stops"] + [o for x in r["stops"] for o in x["others"]])
    assert choices.MAX == 3


def test_the_networks_by_the_route():
    """L-037: which operators have stations on this way, most of them first; entries side by side are one station."""
    idx = ChargerIndex([Charger((0.001, lon(km)), 150, 4, op) for km, op in (
        (50, "OK"), (50.1, "OK"), (90, "OK"), (400, "Norlys"), (400, "Dorfwerke"), (595, "Clever"))] +
        [Charger((0.3, lon(200)), 300, 4, "EWII"), Charger((0.0, lon(250)), 50, 2, "Q8")])
    got = plan(Servers(), index=idx)["networks"]
    assert [(n["id"], n["name"], n["stations"]) for n in got] == [("ok", "OK", 2), ("clever", "Clever", 1), ("norlys", "Norlys", 1)]
    # only strong ones count, as for the plan
    assert [n["id"] for n in plan(Servers(), index=idx, rules=dict(RULES, min_kw=50))["networks"]] == ["ok", "clever", "norlys", "q8"]


def test_every_station_by_the_route_for_the_map():
    """L-038: whoever runs it, one per site with all its points, and how far off it lies; any of them can be a stop."""
    idx = ChargerIndex(dense_chargers().all(0) + [
        Charger((0.001, lon(301)), 150, 4, "Dorfwerke"), Charger((0.002, lon(301)), 300, 2, "Dorfwerke"), Charger((0.07, lon(333)), 200, 4, "Norlys"),
        Charger((0.2, lon(333)), 200, 4, "OK"), Charger((0.001, lon(100)), 50, 2, "Q8")])
    r = plan(Servers(), index=idx)
    got = {x["name"]: x for x in r["stations"]}
    assert set(got) == {"IONITY", "EnBW", "Dorfwerke", "Norlys"} and len([x for x in r["stations"] if x["name"] == "Dorfwerke"]) == 1
    assert (got["Dorfwerke"]["kw"], got["Dorfwerke"]["points"], got["Dorfwerke"]["network"]) == (300, 6, None)
    assert 7000 < got["Norlys"]["off_m"] < 8500 and got["Norlys"]["network"] == "norlys"
    json.dumps(r["stations"])
    # "then plan over that one": with the favourites only, too
    s, n = Servers(), got["Norlys"]
    base = valhalla.route(URL, [START, DEST], http=s)
    r = plan(s, index=idx, base=base, take=[(n["lat"], n["lon"])], rules=dict(RULES, preferred=["ionity"], only=True))
    assert [x["taken"] for x in r["stops"] if x["name"] == "Norlys"] == [True] and all(x["name"] in ("IONITY", "Norlys") for x in r["stops"])


def test_an_alternative_far_slower_where_it_leaves_the_road():
    """L-039: off the motorway, through a town and back on it is no alternative - another motorway is one."""
    def bent(frm, to, off=0.1):
        line = road()
        for k in range(frm, to):
            line[k] = (line[k][0] + off, line[k][1])
        return line
    fast = way(200, 110)
    town = Way(204, 124, bent(400, 500))             # 25 km of it: 27 min instead of 14
    assert not alike(fast, town) and kinds(pick([fast, town])) == [("fast", 200)]
    # the next one is taken instead
    assert kinds(pick([fast, town, way(215, 124, 0.4)])) == [("fast", 200), ("alt", 215)]
    assert kinds(pick([fast, Way(204, 114, bent(400, 500))])) == [("fast", 200), ("alt", 204)]
    # once the stops are planned: a route without a name is an alternative, too
    ways = [way(200, 110), Way(198, 112, bent(400, 500)), way(190, 125, 0.4)]
    assert choices.idle(ways, [["fastest"], [], ["shortest"]], [130, 150, 190]) == [False, True, False]
    assert choices.idle(ways, [["fastest"], [], ["shortest"]], [130, 134, 190]) == [False, False, False]
    assert choices.idle(ways[:1], [[]], [130]) == [False]


class Town(Roads):
    """The alternative runs over a town beside its way: [off] the way itself, 35 km there and back."""

    def __init__(self, off=-0.3, **kw):
        super().__init__(**kw)
        self.off = off

    def route(self, q):
        data = json.loads(super().route(q))
        for a in (data.get("alternates") or [])[:1]:
            pts = [(self.off * math.sin(math.pi * k / 2000), DEST[1] * k / 2000) for k in range(2001)]
            for k in range(60):
                pts[1000 + k] = (pts[1000 + k][0] - 0.3 * (1 - abs(k - 30) / 30), pts[1000 + k][1])
            a["trip"]["legs"][0]["shape"] = polyline.encode6(pts)
        return json.dumps(data)


def test_a_side_trip_taken_out_of_an_alternative():
    """L-039: the server itself would not drive that way round - the same way is asked for without it."""
    s, notes = Town(), []
    got = dict(routeplan.choose(START, DEST, avoid=["tolls"], valhalla_url=URL, http=s, notes=notes))
    assert set(got) == {"best", "fast", "alt"} and any("makes a side trip - asked for without it" in n for n in notes), notes
    again = s.routes()[-1]
    assert [loc["type"] for loc in again["locations"]] == ["break", "through", "break"]
    at = (again["locations"][1]["lat"], again["locations"][1]["lon"])
    # the point to drive through is on the alternative, away from the town
    assert abs(at[0] + 0.3 * math.sin(math.pi * at[1] / DEST[1])) < 0.01 and abs(at[1] - DEST[1] * 0.515) > 0.15
    assert max(-p[0] for p in got["alt"]["points"]) < 0.35
    # what is to be avoided is avoided in the question, too
    asked = [q for u, q in s.asked if u.endswith("/sources_to_targets")]
    assert len(asked) == 2 and all(q["costing_options"]["auto"]["use_tolls"] == 0.0 for q in asked)
    # nothing but the way round: no alternative
    notes = []
    got = routeplan.choose(START, DEST, valhalla_url=URL, http=Town(off=0.0), notes=notes)
    assert [k for k, _ in got] == ["best", "fast"] and any(n.endswith("left out") for n in notes), notes
    # the server does not answer that: the alternative stays as it is, and a word
    notes = []
    got = routeplan.choose(START, DEST, valhalla_url=URL, http=Town(fail=["/sources_to_targets"]), notes=notes)
    assert [k for k, _ in got] == ["best", "fast", "alt"] and any("not looked at for side trips" in n for n in notes), notes
