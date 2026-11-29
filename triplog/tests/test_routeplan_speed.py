"""routeplan: the speed worth driving per stretch (Mate's ChargeSpeedTest: "Das lohnt sich, wenn
du mit 120 bis nach Potsdam fährst … als wenn du mit 150 bis nach Beelitz fährst"), the speeds
the plan counts with (NaviPaceTest) and the limits along the route (NaviLimitsAlongTest).
Straight made-up motorways on the equator, a point every km."""

import math
import random

import routeplan_world as w
from routeplan import chain, corridor, energy, limits, speed
from routeplan.chain import Result
from routeplan.chargers import distance_m
from routeplan.limits import UNLIMITED, Limits
from routeplan.planner import Rules, Stop
from routeplan.track import track as energy_track

CAR = energy.Car(capacity_wh=77_000, soc_percent=80.0)
RULES = Rules(at_charger=10.0, at_destination=10.0, charge_up_to=80.0)


def track_at(km, base, fn):
    """A motorway of [km] km where the route says [base] km/h, the speeds from [fn]."""
    pts = [w.pos(float(i)) for i in range(km + 1)]
    kmh = [base if i == 0 or fn is None else fn(i * 1000.0, pts[i], base) for i in range(len(pts))]
    return energy_track(pts, kmh, CAR)


def advise(km, base, chargers, limit=UNLIMITED):
    return speed.advise(
        track_at=lambda fn: track_at(km, base, fn), limit_for=lambda: (lambda p: limit),
        plan=lambda t: chain.plan(t, CAR, CAR.soc_percent, w.near(chargers), RULES),
        solve=lambda t, ch: chain.solve(t, corridor.candidates(t, lambda p, r, kw: [], RULES, 0, [], ch), CAR, CAR.soc_percent, RULES))


EVERY_FIFTY = [w.charger(k * 50.0, 300) for k in range(1, 13)]


def test_a_long_motorway_gets_the_quickest_of_the_speeds_weighed():
    a = advise(600, 120.0, EVERY_FIFTY)
    assert a is not None
    assert len(a.uniform) >= 2
    assert all(v in speed.SPEEDS for v in a.kmh), "never below 120 when planning: %s" % a.kmh
    assert a.plan.short_percent <= chain.SHORT_OK
    # no speed for the whole trip is quicker by more than the tie
    assert all(o.total_minutes >= a.plan.trip_minutes - speed.TIE_MIN - 0.1 for o in a.uniform), a.describe()
    assert len(a.kmh) == len(a.plan.links) + 1


def test_no_open_road_no_advice():
    # a country road (80 by the route): no speed changes it
    assert advise(200, 80.0, EVERY_FIFTY) is None
    # a limit of 120 everywhere: the speeds above it change nothing
    assert advise(300, 130.0, EVERY_FIFTY, limit=120) is None


def test_the_speed_only_where_the_road_allows_it():
    assert speed.speed_at(150, 130.0, UNLIMITED) == 150.0
    assert speed.speed_at(150, 130.0, 130) == 130.0
    assert speed.speed_at(150, 130.0, None) == 130.0          # unknown limit: the route's own
    assert speed.speed_at(150, 50.0, UNLIMITED) == 50.0       # a town stays as it is
    f = speed.legs([150, 120], [100_000.0, 300_000.0], lambda p: UNLIMITED)
    assert f(50_000.0, w.pos(50.0), 130.0) == 150.0
    assert f(200_000.0, w.pos(200.0), 130.0) == 120.0
    assert f(900_000.0, w.pos(900.0), 130.0) == 120.0         # past the last end: the last stretch


def test_step_by_step_only_when_the_stop_is_in_doubt():
    # arrival by speed: 1 % more for each 10 km/h slower
    def arrive(base):
        return lambda v: base + (130 - v) / 10.0
    assert speed.step_down(130, 5.0, arrive(8.0)) is None
    assert speed.step_down(130, 5.0, arrive(3.5)) == 110
    assert speed.step_down(130, 5.0, arrive(2.5)) == 100
    assert speed.step_down(130, 5.0, arrive(-5.0)) == 100     # nothing helps: the slowest
    assert speed.step_down(100, 5.0, arrive(-5.0)) is None    # at 100 already: no lower
    assert speed.energy_ratio(130, 110, CAR) < 1.0


def test_leaving_a_stop_the_stretches_ahead_anew():
    # stopped at km 200, on to the charger at km 420 and the destination at 600: left with more, the next stretch
    # is driven at least as fast; the stretch behind is not touched
    stops = [w.charger(420.0, 300)]

    def ahead(soc):
        return speed.per_stretch(lambda fn: track_at(600, 130.0, fn), lambda: (lambda p: UNLIMITED), lambda t: chain.solve(
            t, corridor.candidates(t, lambda p, r, kw: [], RULES, 200, stops), CAR, soc, RULES, 200),
            [420_000.0, 600_000.0], [130, 130])[0]
    short, long_ = ahead(45.0), ahead(80.0)
    assert long_[0] >= short[0]
    assert all(v >= 120 for v in short + long_)
    kept = speed.per_stretch(lambda fn: track_at(600, 130.0, fn), lambda: (lambda p: UNLIMITED), lambda t: chain.solve(
        t, corridor.candidates(t, lambda p, r, kw: [], RULES, 0, stops), CAR, 80.0, RULES),
        [200_000.0, 420_000.0, 600_000.0], [140, 130, 130], from_=1)[0]
    assert kept[0] == 140


def test_the_speeds_follow_the_stops_by_place():
    stops = [Stop(w.charger(200.0), 200_000.0, 15.0, 70.0, 20.0), Stop(w.charger(420.0), 420_000.0, 15.0, 60.0, 18.0)]
    legs = speed.Legs([(stops[0].charger.at, 140), (stops[1].charger.at, 120)], 150)
    assert legs.before(stops[0].charger.at) == 140
    assert legs.before(None) == 150
    assert legs.before(w.pos(300.0)) == 120                   # a charger the plan did not have: the slowest
    assert legs.of(stops) == [140, 120, 150]
    assert legs.describe() == "140/120/150 km/h"


def test_the_speeds_on_the_route_as_planned():
    a = speed.Advice([140, 120, 150], [200_000.0, 420_000.0, 600_000.0], Result([], 20.0, 0.0, 0.0, 300.0), [])
    # the same stops a little farther along (the way to the chargers): the same speeds
    assert a.along([201_000.0, 422_000.0], 603_000.0).kmh == [140, 120, 150]
    # one stop fewer: each stretch the speed its end fell in before
    assert a.along([400_000.0], 600_000.0).kmh == [120, 150]
    stops = [Stop(w.charger(201.0), 201_000.0, 15.0, 70.0, 20.0), Stop(w.charger(422.0), 422_000.0, 15.0, 60.0, 18.0)]
    assert speed.Legs.of_advice(a, stops).of(stops) == [140, 120, 150]


def test_the_faster_option():
    plan = Result([], 20.0, 0.0, 0.0, 300.0)
    opts = [speed.Option(120, Result([], 20.0, 0.0, 0.0, 310.0)), speed.Option(140, Result([], 20.0, 0.0, 0.0, 300.0)),
            speed.Option(160, Result([], 20.0, 0.0, 0.0, 305.0))]
    a = speed.Advice([120, 120], [100.0, 200.0], plan, opts)
    assert a.faster.kmh == 140
    assert speed.Advice([160], [200.0], plan, opts).faster is None


# --- the speeds without advice (NaviPace)

def test_the_roads_speeds():
    # the map's limit where there is one (the driver's speed no higher), the driver's own where there is none
    assert speed.pace_speed_at(130.0, 120, 150.0, False) == 120.0
    assert speed.pace_speed_at(130.0, UNLIMITED, 150.0, False) == 150.0
    assert speed.pace_speed_at(130.0, UNLIMITED, None, False) == 130.0
    assert speed.pace_speed_at(130.0, 120, 110.0, False) == 110.0
    assert speed.pace_speed_at(130.0, None, 150.0, False) == 130.0     # not known: the route's
    assert speed.pace_speed_at(130.0, UNLIMITED, 150.0, True) == 80.0  # road works
    assert speed.pace_speed_at(50.0, 50, 150.0, False) == 50.0         # town as it is
    f = speed.pace_along(lambda p: 100, None, [(10_000.0, 12_000.0)])
    assert f(5_000.0, w.pos(5.0), 130.0) == 100.0
    assert f(11_000.0, w.pos(11.0), 130.0) == 80.0


# --- the limits along the route

def p(north_m, east_m):
    return (north_m / 111_320.0, east_m / 111_320.0)


# out north through a "tunnel" with two points 1 km apart (50), back south beside it with dense points (20)
TUNNEL = [p(0.0, 0.0), p(1000.0, 0.0)] + [p(1000.0 - k * 100.0, 150.0) for k in range(11)]


def test_the_tunnel_keeps_its_limit():
    lim = Limits(TUNNEL, [50, 50] + [20] * 11)
    assert lim.along(500.0) == 50
    assert lim.along(999.0) == 50
    assert lim.along(1300.0) == 20
    assert lim.along(9_999.0) == 20
    assert Limits(TUNNEL, [0] * len(TUNNEL)).along(500.0) is None


def test_only_on_their_own_route():
    a, b = object(), object()
    lim = Limits(TUNNEL, [130] * len(TUNNEL), a)
    assert lim.of(a) and not lim.of(b) and not lim.of(None)
    assert Limits(TUNNEL, [130] * len(TUNNEL)).of(b)


def reference_walker(lim):
    """The walk of the source: every point of the window looked at."""
    state = [0]

    def walk(q):
        if len(lim.points) < 2:
            return None
        at = state[0]
        best, bd = at, math.inf
        for i in range(max(0, at - limits.WALK_BACK), min(len(lim.points) - 1, at + limits.WALK_ON) + 1):
            d = distance_m(lim.points[i], q)
            if d < bd:
                bd, best = d, i
        state[0] = best
        if bd > limits.WALK_OFF_M:
            return None
        v = lim.limit[best]
        return v if v != 0 else None
    return walk


def test_the_walker_finds_what_looking_at_every_point_finds():
    r = random.Random(7)
    # a winding made-up line at 52 °N, a point every 30-300 m, limits by stretch
    line = []
    lat, lon, heading = 52.0, 9.0, 0.3
    for _ in range(1200):
        heading += r.uniform(-0.2, 0.2)
        step = r.uniform(30, 300)
        lat += step * math.cos(heading) / 111_320.0
        lon += step * math.sin(heading) / (111_320.0 * math.cos(math.radians(lat)))
        line.append((lat, lon))
    lim = Limits(line, [r.choice([0, 80, 100, 120, UNLIMITED]) for _ in line])
    # walked along the line itself, along one beside it, with a way off to a charger, and far off
    beside = [(a + 120 / 111_320.0, b) for a, b in line]
    further = [(a - 250 / 111_320.0, b) for a, b in line]
    off = line[:600] + [(line[600][0] + k * 0.0015, line[600][1]) for k in range(1, 8)] + line[600:]
    far = line[:300] + [(53.5, 11.0)] * 3 + line[300:]
    for walk in (line, beside, further, off, far, line[::3], list(reversed(line))[:200]):
        quick, ref = lim.walker(), reference_walker(lim)
        assert [quick(q) for q in walk] == [ref(q) for q in walk]


def test_pieces_of_a_long_line():
    line = [w.pos(k * 0.05) for k in range(6001)]          # 300 km, a point every 50 m
    ps = limits.pieces(line)
    assert ps[0] == (0, 1500) and ps[-1][1] == 6000
    assert all(a[1] == b[0] for a, b in zip(ps, ps[1:]))
    assert limits.pieces(line[:10]) == [(0, 9)]


def test_limits_from_trace_attributes():
    line = [w.pos(float(k)) for k in range(5)]
    body = limits.piece_request(line)
    assert '"walk_or_snap"' in body and "edge.speed_limit" in body and '"encoded_polyline"' in body
    got = limits.piece_parse(5, '{"edges":[{"speed_limit":100,"begin_shape_index":0,"end_shape_index":2},'
                                '{"speed_limit":"unlimited","begin_shape_index":2,"end_shape_index":3},'
                                '{"begin_shape_index":3,"end_shape_index":9}]}')
    assert got == [100, 100, UNLIMITED, 0, 0]
    assert limits.piece_parse(5, '{"error":"x"}') is None
    calls = []

    def http(url, body, timeout):
        calls.append(url)
        return '{"edges":[{"speed_limit":120,"begin_shape_index":0,"end_shape_index":4}]}'
    said = []
    lim = limits.load(http, "http://valhalla.test", line, said=said.append)
    assert calls == ["http://valhalla.test/trace_attributes"] and said == ["1 of 1 pieces"]
    assert lim.along(1500.0) == 120

    def down(url, body, timeout):
        raise IOError("HTTP 400")
    assert limits.load(down, "http://valhalla.test", line) is None
