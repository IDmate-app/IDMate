"""routeplan: the route over the chain's chargers from few requests to the map server (Mate's
ChargeRoutingTest). A map server for the tests: the route over chargers is the plain one with a
way out to each charger and back. Straight made-up routes on the equator."""

import random

import pytest

import routeplan_world as w
from routeplan import chain, corridor, energy, routing
from routeplan.chargers import distance_m
from routeplan.planner import Rules
from routeplan.track import Track, track as energy_track

CAR = energy.Car(capacity_wh=77_000, soc_percent=70.0)
RULES = Rules(buffer=lambda km: min(6.0, 0.5 * max(0.0, km) / 100.0))


class MockValhalla:
    """[factor] makes the route over the stops take more (or less) than the plain one said, [refuse] answers
    400 for a list of chargers, [down] answers nothing at all; [extra_s]: extra seconds a route over these
    chargers takes (a way over country roads). Counts the requests."""

    def __init__(self, base, factor=1.0, refuse=lambda cs: False, down=False, detour_wh_per_km=200.0,
                 extra_s=lambda cs: 0.0):
        self.base, self.factor, self.refuse, self.down = base, factor, refuse, down
        self.detour_wh_per_km, self.extra_s = detour_wh_per_km, extra_s
        self.calls = 0
        self.matrix_calls = 0
        self.asked = []

    def route(self, chargers):
        self.calls += 1
        self.asked.append(list(chargers))
        if self.down:
            raise IOError("timeout")
        if self.refuse(chargers):
            raise IOError("Route request failed with status code 400")
        b = self.base
        at = {}
        for c in chargers:
            i = min(range(b.size), key=lambda k: distance_m(b.points[k], c.at))
            at[i] = c
        pts, wh, sec = [], [], []
        e = s = 0.0
        for i in range(b.size):
            if i > 0:
                e += (b.wh[i] - b.wh[i - 1]) * self.factor
                s += b.seconds[i] - b.seconds[i - 1]
            pts.append(b.points[i])
            wh.append(e)
            sec.append(s)
            c = at.get(i)
            if c is not None:
                off = distance_m(b.points[i], c.at)
                if off > 1:
                    # out to the charger and back on the same road
                    d = off * corridor.ROAD / 1000
                    e += d * self.detour_wh_per_km
                    s += d * 72
                    pts.append(c.at)
                    wh.append(e)
                    sec.append(s)
                    e += d * self.detour_wh_per_km
                    s += d * 72
                    pts.append(b.points[i])
                    wh.append(e)
                    sec.append(s)
        m = [0.0] * len(pts)
        for i in range(1, len(pts)):
            m[i] = m[i - 1] + distance_m(pts[i - 1], pts[i])
        more = self.extra_s(chargers)
        secs = [x + more * i / max(1, len(sec) - 1) for i, x in enumerate(sec)]
        return Track(pts, m, secs, wh)

    def matrix(self, cands, track):
        self.matrix_calls += 1
        self.calls += 1
        if self.down:
            raise IOError("timeout")
        return [c.with_detour(c.off_m * 2 * 1.5, c.off_m * 2 * 1.5 / 13.9) for c in cands]

    def routing(self, max_calls=routing.MAX_CALLS):
        return routing.ChargeRouting(self.route, lambda t: t, self.matrix, max_calls)


def every(km, step=30, kw=300):
    return [w.charger(float(k), kw, w.NETS[k % len(w.NETS)]) for k in range(step // 2, km, step)]


def check(o, r=RULES):
    for s in o.plan.stops:
        assert s.arrive_percent >= r.at_charger - 1e-6
    assert o.plan.arrive_percent >= r.at_destination - 1e-6


def test_no_stop_no_request():
    base = w.track(150)
    v = MockValhalla(base)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(150)), RULES)
    assert v.calls == 0 and not o.over_stops and not o.plan.stops


def test_one_request_for_the_route_over_the_stops():
    base = w.track(409)
    v = MockValhalla(base)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(409)), RULES)
    assert v.calls == 1 and o.over_stops and len(o.plan.stops) == 1
    check(o)


def test_refused_then_other_chargers():
    base = w.track(409)
    chargers = every(409)
    first = chain.plan(base, CAR, 70.0, w.near(chargers), RULES).links[0].cand.charger
    v = MockValhalla(base, refuse=lambda cs: first in cs)
    o = v.routing().plan(base, CAR, 70.0, w.near(chargers), RULES)
    assert v.calls == 2 and o.over_stops
    assert o.plan.stops and all(s.charger is not first for s in o.plan.stops)
    check(o)
    assert any("refused" in n for n in o.notes)


def test_server_down_still_stops():
    base = w.track(485)
    v = MockValhalla(base, down=True)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(485)), RULES)
    assert v.calls <= 3 and not o.over_stops
    assert o.plan.stops, "never a long trip without stops"
    check(o)


def test_refused_everywhere_still_stops():
    base = w.track(485)
    v = MockValhalla(base, refuse=lambda cs: True)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(485)), RULES)
    assert v.calls == 3 and o.plan.stops


def test_falls_short_then_corrected_once():
    # the route over the stops takes 18 % more than the plain one said (another road, hills the plain route had not)
    base = w.track(470)
    v = MockValhalla(base, factor=1.18)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(470, 20)), RULES)
    assert 2 <= v.calls <= 3
    assert any("falls short" in n for n in o.notes), o.notes
    check(o)


def test_matrix_for_chargers_off_the_route():
    base = w.track(409)
    v = MockValhalla(base)
    chargers = [w.charger(float(k), 300, off_m=1_500.0) for k in range(15, 409, 30)]
    o = v.routing().plan(base, CAR, 70.0, w.near(chargers), RULES)
    assert v.matrix_calls == 1 and v.calls <= 3
    assert o.over_stops and o.plan.stops
    check(o)


def test_own_charger_stop_needs_no_request():
    base = w.track(300)
    own = w.charger(150.0, 150)
    v = MockValhalla(base)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(300) + [own]), RULES, own=[own])
    assert v.calls == 0
    assert [s.charger for s in o.plan.stops] == [own]
    check(o)


def test_random_trips_few_requests():
    """Random trips, the server refusing now and then, off by up to 20 %: never more than 3 requests, never
    without stops."""
    r = random.Random(1811)
    for case in range(60):
        km = 150 + r.randrange(650)
        base = w.track(km, per_km=lambda i: 150.0 + 80 * r.random())
        chargers = []
        at = 3.0 + r.randrange(20)
        while at < km:
            chargers.append(w.charger(at, r.choice([150, 300, 400]), r.choice(w.NETS), 1_200.0 if r.randrange(6) == 0 else 50.0))
            at += 8.0 + r.randrange(35)
        bad = {c for c in chargers if r.randrange(8) == 0}
        v = MockValhalla(base, factor=0.9 + 0.3 * r.random(), refuse=lambda cs: any(c in bad for c in cs), down=r.randrange(25) == 0)
        start = 40.0 + r.randrange(55)
        o = v.routing().plan(base, CAR, start, w.near(chargers), RULES)
        assert v.calls <= 3, "case %d" % case
        if o.first.links:
            assert o.plan.stops, "case %d: stops lost" % case


def test_trips_of_the_log():
    """409 km and 485 km from 70 % on the motorway at 130 in November (5 °C), an 86 kWh ID.7 from its physics,
    a fast charger every 25-40 km - before, the first went without any stop (the route over the charger
    refused) and the second planned 5 stops and arrived with -12 %."""
    car = energy.Car(capacity_wh=86_000, soc_percent=70.0, outside_celsius=5.0)
    for km, refuse_first in ((409, True), (485, False), (485, True)):
        pts = [w.pos(k / 10.0) for k in range(km * 10 + 1)]
        # motorway at 130 with stretches at 100 and town at the ends
        kmh = [50.0 if i < 80 or i > len(pts) - 80 else (100.0 if (i // 300) % 4 == 3 else 130.0) for i in range(len(pts))]
        base = energy_track(pts, kmh, car)
        r = random.Random(km)
        chargers = []
        at = 12.0
        while at < km:
            chargers.append(w.charger(at, r.choice([150, 300, 300, 400]), r.choice(w.NETS)))
            at += 25.0 + r.randrange(16)
        refused = [None]

        def refuse(cs):
            if refuse_first and refused[0] is None:
                refused[0] = cs[0]
                return True
            return any(c is refused[0] for c in cs)
        v = MockValhalla(base, refuse=refuse)
        o = v.routing().plan(base, car, 70.0, w.near(chargers), RULES)
        assert 1 <= len(o.plan.stops) <= 2
        assert o.over_stops and v.calls <= 3
        check(o)
        # on the point: not much more than the least level plus its buffer at the end
        assert o.plan.arrive_percent <= RULES.at_destination + 6.0 + 4


def test_a_long_way_round_is_not_taken():
    base = w.track(409)
    first = [None]

    def extra(cs):
        if first[0] is None:
            first[0] = list(cs)
            return 2 * 3600.0
        return 2 * 3600.0 if list(cs) == first[0] else 0.0
    v = MockValhalla(base, extra_s=extra)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(409)), RULES)
    assert o.over_stops
    assert all(s.charger not in first[0] for s in o.plan.stops)
    assert any("longer than without stops" in n for n in o.notes)
    check(o)


def test_every_way_round_long_the_plain_route_stays():
    base = w.track(409)
    v = MockValhalla(base, extra_s=lambda cs: 90 * 60.0)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(409)), RULES)
    assert not o.over_stops
    assert o.route is base
    assert o.plan.stops, "never a long trip without stops"
    assert any("the plain route kept" in n for n in o.notes)
    assert v.calls <= routing.MAX_CALLS
    check(o)


def test_a_quarter_hour_more_is_the_most():
    three_hours = 3 * 3600.0
    assert routing.allowed_extra_s(three_hours, 6 * 60.0) < 25 * 60.0
    # stops further off: their own way half again
    assert routing.allowed_extra_s(three_hours, 20 * 60.0) == pytest.approx(20 * 60.0 * 1.5 + 10 * 60.0)


def test_the_line_of_a_plan():
    base = w.track(409)
    v = MockValhalla(base)
    o = v.routing().plan(base, CAR, 70.0, w.near(every(409)), RULES)
    line = routing.log_line("fast", 409, 70.0, o.plan, o, RULES, "no weather")
    assert line.startswith("charging plan fast: 409 km from 70 %") and "1 request(s) (route over the stops)" in line
