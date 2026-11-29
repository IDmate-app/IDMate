"""routeplan: the chain of charging stops by dynamic programming (Mate's ChargeChainTest,
ChargeCorridorTest, ChargePlanner*Test, ChargeMinMinutesTest, ChargeWeatherPlanTest) - the
same least cost as trying every chain, the least levels kept wherever a chain can keep
them, and the edge cases. Straight made-up routes on the equator, a point every km."""

import math
import random
import time

import pytest

import routeplan_world as w
from routeplan import chain, corridor, energy, planner
from routeplan.chargers import Charger, distance_m
from routeplan.corridor import Candidate
from routeplan.planner import Rules
from routeplan.track import Conditions, Track, track as energy_track

CAR = energy.Car(capacity_wh=77_000, soc_percent=60.0)


def brute_force(m):
    """Every chain tried (each candidate taken or not, each level step to leave with): the least cost."""
    best = [math.inf]

    def go(prev, leave, cost):
        if m.next_mandatory[prev] == m.dest:
            best[0] = min(best[0], cost + m.end_cost(leave - m.used(prev, m.dest)))
        for k in range(prev + 1, min(m.next_mandatory[prev], m.n) + 1):
            a = leave - m.used(prev, k)
            if a < 0:
                continue
            b = m.bucket(a)
            c = cost + m.stop_minutes(k) + m.arrive_cost(k, a)
            for lv in range(b, m.levels + 1):
                go(k, lv * m.step, c + m.charged(k, lv) - m.charged(k, b) + m.over(lv))
    go(0, m.start, 0.0)
    return best[0]


def reference_solve(track, cands, car, start, rules, step=chain.STEP):
    """The recursion of the source one level and one candidate at a time, for comparing the quicker one with."""
    m = chain.Model(track, cands, car, start, rules, step=step)
    n, dest, L = m.n, m.dest, m.levels
    inf = math.inf
    arrive = [None] + [[inf] * (L + 1) for _ in range(n)]
    from_node = [None] + [[-1] * (L + 1) for _ in range(n)]
    from_level = [None] + [[-1] * (L + 1) for _ in range(n)]
    depart_arg = [None] + [[-1] * (L + 1) for _ in range(n)]
    end = [inf, -1, -1]

    def relax(i, cost, leave, level):
        for j in range(i + 1, min(m.next_mandatory[i], n) + 1):
            if m.along(i, j) > leave + chain.REACH_SLACK:
                break
            a = leave - m.used(i, j)
            if a < 0:
                continue
            b = m.bucket(a)
            c = cost + m.stop_minutes(j) + m.arrive_cost(j, a)
            if c < arrive[j][b]:
                arrive[j][b] = c
                from_node[j][b] = i
                from_level[j][b] = level
        if m.next_mandatory[i] == dest:
            c = cost + m.end_cost(leave - m.used(i, dest))
            if c < end[0]:
                end[:] = [c, i, level]
    relax(0, 0.0, start, -1)
    depart = [inf] * (L + 1)
    for i in range(1, n + 1):
        best, arg = inf, -1
        for lv in range(L + 1):
            v = arrive[i][lv] - m.charged(i, lv)
            if v < best:
                best, arg = v, lv
            if arg < 0:
                depart[lv] = inf
                continue
            depart[lv] = best + m.charged(i, lv) + m.over(lv)
            depart_arg[i][lv] = arg
        for lv in range(L + 1):
            if depart[lv] < inf:
                relax(i, depart[lv], lv * step, lv)
    out = []
    node, level = end[1], end[2]
    while node > 0:
        out.append((node, level))
        b = depart_arg[node][level]
        node, level = from_node[node][b], from_level[node][b]
    out.reverse()
    return end[0], out


def random_rules(r):
    buffered = r.random() < 0.5
    pref = frozenset() if r.random() < 0.5 else frozenset(r.sample(["ionity", "tesla"], 1 + r.randrange(2)))
    return Rules(at_charger=3.0 + r.randrange(13), at_destination=3.0 + r.randrange(18), charge_up_to=60.0 + r.randrange(41),
                 preferred=pref, only=r.randrange(3) == 0, rating=lambda c: int(c.at[1] * 1e4) % 6,
                 buffer=(lambda km: 0.5 + 1.5 * km / 100) if buffered else (lambda km: 0.0))


def random_case(r, n_max=6):
    km = 80 + r.randrange(520)
    tr = w.track(km, per_km=lambda i: 150.0 + 100 * r.random())
    n = r.randrange(n_max)
    step = 10.0 if n >= 5 else 5.0
    cands = []
    for _ in range(n):
        at = 1 + r.randrange(km - 1)
        cands.append(Candidate(w.charger(float(at), r.choice([50, 150, 300]), r.choice(w.NETS)), at, at * 1000.0,
                               r.random() * 1500, r.random() * 4000, r.random() * 400, mandatory=r.randrange(12) == 0))
    cands.sort(key=lambda c: c.along_m)
    return tr, cands, 2.0 + r.randrange(95), random_rules(r), step


def test_same_as_trying_every_chain():
    r = random.Random(20261119)
    feasible = with_stops = 0
    for case in range(300):
        tr, cands, start, rules, step = random_case(r)
        m = chain.Model(tr, cands, CAR, start, rules, step=step)
        res = chain.solve(tr, cands, CAR, start, rules, step=step)
        brute = brute_force(m)
        assert res.cost == pytest.approx(brute, abs=1e-6), "case %d" % case
        if brute < chain.SHORT_MIN * chain.SHORT_OK:
            feasible += 1
            # the least levels kept at every stop and at the destination
            assert res.short_percent <= chain.SHORT_OK
            for lk in res.links:
                assert lk.arrive >= rules.at_charger - 1e-6 or lk.cand.mandatory
            assert res.arrive_percent >= rules.at_destination - 1e-6
        if res.links:
            with_stops += 1
        # never above full, never below what the car arrived with
        for lk in res.links:
            assert lk.leave <= 100.0 + 1e-6 and lk.leave >= lk.arrive - 1e-9
    assert feasible > 80 and with_stops > 50


def test_the_quick_recursion_finds_the_same_chain():
    # many candidates at the real step of 1 %: the same cost and the same stops as one level at a time
    r = random.Random(4711)
    for case in range(40):
        km = 150 + r.randrange(700)
        tr = w.track(km, per_km=lambda i: 140.0 + 120 * r.random() - (300 if r.randrange(40) == 0 else 0))
        cands = []
        at = 2 + r.randrange(20)
        while at < km:
            cands.append(Candidate(w.charger(float(at), r.choice([50, 150, 300, 400]), r.choice(w.NETS)), at, at * 1000.0,
                                   r.random() * 1500, r.random() * 4000, r.random() * 400, mandatory=r.randrange(30) == 0))
            at += 1 + r.randrange(25)
        start = 5.0 + r.randrange(90)
        rules = random_rules(r)
        res = chain.solve(tr, cands, CAR, start, rules)
        cost, ref = reference_solve(tr, cands, CAR, start, rules)
        assert res.cost == cost, "case %d" % case
        assert [cands.index(lk.cand) + 1 for lk in res.links] == [k for k, _ in ref], "case %d" % case


def test_random_routes_quick_and_safe():
    r = random.Random(4711)
    slowest = 0.0
    for case in range(60):
        km = 100 + r.randrange(1100)
        tr = w.track(km, per_km=lambda i: 140.0 + 120 * r.random())
        # a charger every 5-60 km (gaps up to 120 km now and then), some off the motorway
        every = []
        at = 2.0 + r.randrange(30)
        while at < km:
            every.append(w.charger(at, r.choice([50, 75, 150, 150, 300, 300, 400]), r.choice(w.NETS),
                                   r.random() * 1800 if r.randrange(5) == 0 else r.random() * 200))
            at += 120.0 if r.randrange(20) == 0 else 5.0 + r.randrange(55)
        rules = Rules(at_charger=5.0 + r.randrange(8), at_destination=5.0 + r.randrange(12), charge_up_to=80.0 + r.randrange(21),
                      preferred=frozenset() if r.random() < 0.5 else frozenset({"ionity", "tesla"}), only=r.randrange(4) == 0,
                      buffer=lambda d: min(6.0, 0.5 + 1.5 * d / 100))
        start = 30.0 + r.randrange(70)
        t0 = time.process_time()
        res = chain.plan(tr, CAR, start, w.near(every), rules)
        slowest = max(slowest, time.process_time() - t0)
        # with chargers at most 120 km apart and 80 % at a stop the least levels are always kept
        assert res.short_percent <= chain.SHORT_OK, "case %d: %s" % (case, res.describe())
        for lk in res.links:
            assert lk.arrive >= rules.at_charger - 1e-6
        assert res.arrive_percent >= rules.at_destination - 1e-6
        assert [lk.cand.along_m for lk in res.links] == sorted(lk.cand.along_m for lk in res.links)
    assert slowest < 3.0


def test_no_chargers_at_all():
    res = chain.plan(w.track(500), CAR, 60.0, w.near([]), Rules())
    assert not res.links
    assert res.arrive_percent < 0 and res.short_percent > 10


def test_only_blocked_networks_then_the_others_said():
    r = Rules(preferred=frozenset({"tesla"}), only=True)
    res = chain.plan(w.track(400), CAR, 60.0, w.near([w.charger(180.0, op="EnBW")]), r)
    assert len(res.links) == 1 and res.links[0].cand.charger.network == "enbw"
    assert r.outside(res.links[0].cand.charger) and res.short_percent <= chain.SHORT_OK


def test_destination_just_in_reach_needs_no_stop():
    # 60 % - 213 km x 180 Wh = 49.8 % -> 10.2 % at the end, the least is 10
    res = chain.plan(w.track(213), CAR, 60.0, w.near([w.charger(100.0)]), Rules())
    assert not res.links and res.arrive_percent >= 10.0
    # a km further and it stops
    assert len(chain.plan(w.track(215), CAR, 60.0, w.near([w.charger(100.0)]), Rules()).links) == 1


def test_start_below_the_reserve():
    res = chain.plan(w.track(300), CAR, 6.0, w.near([w.charger(8.0), w.charger(150.0)]), Rules())
    assert res.links
    assert res.links[0].cand.along_m == pytest.approx(8_000.0, abs=1.0)
    assert res.arrive_percent >= 10.0


def test_very_long_trip():
    every = [w.charger(float(k), 300, w.NETS[k % len(w.NETS)]) for k in range(1, 2500, 25)]
    t0 = time.process_time()
    res = chain.plan(w.track(2500), CAR, 90.0, w.near(every), Rules(buffer=lambda d: min(6.0, 0.5 + 1.5 * d / 100)))
    assert 8 <= len(res.links) <= 16
    assert res.short_percent <= chain.SHORT_OK
    assert time.process_time() - t0 < 5.0


def test_chargers_only_off_the_route():
    # the only chargers 3.5 km off: found by the wider search, the way there counted
    res = chain.plan(w.track(350), CAR, 60.0, w.near([w.charger(170.0, off_m=3_500.0)]), Rules())
    assert len(res.links) == 1
    assert res.links[0].cand.detour_m > 8_000 and res.short_percent <= chain.SHORT_OK


def test_equal_chargers_stable_choice():
    a = w.charger(170.0, 300, "IONITY GmbH")
    b = w.charger(170.0, 300, "EnBW", off_m=1.0)
    c = w.charger(171.0, 300, "Aral pulse")
    picks = set()
    for k in range(20):
        order = [a, b, c]
        random.Random(k).shuffle(order)
        picks.add(chain.plan(w.track(350), CAR, 60.0, w.near(order), Rules()).links[0].cand.charger)
    assert len(picks) == 1


def test_fewer_stops_where_the_time_is_the_same():
    every = [w.charger(float(k), 300) for k in range(5, 600, 10)]
    res = chain.plan(w.track(600), CAR, 80.0, w.near(every), Rules())
    for lk in res.links:
        assert lk.minutes > 3.0
    assert len(res.links) <= 3


def test_own_charger_stop_kept():
    own = w.charger(40.0, 50)
    res = chain.plan(w.track(300), CAR, 80.0, w.near([own, w.charger(150.0, 300)]), Rules(), mandatory=[own])
    assert any(lk.cand.charger is own for lk in res.links)


def test_four_hundred_km_with_a_charger_every_fifty():
    car = energy.Car(capacity_wh=77_000, soc_percent=80.0)
    every = [w.charger(float(k), 300, w.NETS[k // 50 % len(w.NETS)]) for k in range(50, 400, 50)]
    tr = w.track(400, wh_per_km=200.0)
    res = chain.plan(tr, car, 80.0, w.near(every), Rules())
    assert res.short_percent <= chain.SHORT_OK
    # 80 % reach 270 km with 10 % left: one stop, after the first half, charged only what the rest needs
    assert len(res.links) == 1
    lk = res.links[0]
    assert 150_000 <= lk.cand.along_m <= 300_000
    assert lk.arrive >= 10.0 - 1e-6 and lk.leave <= 80.0 + 1e-6
    assert res.arrive_percent == pytest.approx(10.0, abs=4.0)
    assert 5.0 < lk.minutes < 40.0
    assert res.trip_minutes > res.charge_minutes + 400 / 120 * 60 - 1
    stops = res.stops()
    assert stops[0].charger is lk.cand.charger and stops[0].stay_minutes == pytest.approx(lk.minutes + 3.0)


def test_mandatory_stop_kept_even_where_not_needed():
    own = w.charger(30.0, 22, "made-up op")
    res = chain.plan(w.track(100), CAR, 90.0, w.near([own, w.charger(60.0, 300)]), Rules(), mandatory=[own])
    assert [lk.cand.charger for lk in res.links] == [own]


# --- the chargers by the route (ChargeCorridorTest)

CTRACK = Track([(0.0, i / 111.32) for i in range(201)], [i * 1000.0 for i in range(201)], [i * 36.0 for i in range(201)],
               [i * 180.0 for i in range(201)])


def c(at_km, off_m=0.0, kw=150, op="made-up op"):
    return Charger((off_m / 111_320.0, at_km / 111.32), kw, 4, op)


def test_found_along_with_the_way_off():
    a = c(50.0, off_m=600.0)
    b = c(120.0)
    got = corridor.candidates(CTRACK, w.flat_near([b, a, c(150.0, off_m=4_000.0)]), Rules())
    assert [x.charger for x in got] == [a, b]
    assert got[0].along_m == pytest.approx(50_000.0, abs=1_000.0)
    assert got[0].off_m == pytest.approx(600.0, abs=60.0)
    assert got[0].detour_m == pytest.approx(2 * 600.0 * corridor.ROAD, abs=200.0)
    assert not got[0].exact and got[1].off_m < 50.0


def test_strict_networks_only():
    r = Rules(preferred=frozenset({"ionity"}), only=True)
    got = corridor.candidates(CTRACK, w.flat_near([c(60.0, op="IONITY GmbH"), c(70.0, op="EnBW")]), r)
    assert [x.charger.network for x in got] == ["ionity"]


def test_many_in_one_place_thinned_to_the_best():
    many = [c(80.0 + k * 0.1, kw=100 + k * 20) for k in range(12)]
    got = corridor.candidates(CTRACK, w.flat_near(many), Rules())
    assert len(got) <= 6
    assert max(x.charger.kw for x in got) == 320


def test_own_stop_at_a_weak_charger_kept():
    weak = c(90.0, kw=22)
    got = corridor.candidates(CTRACK, w.flat_near([weak, c(100.0)]), Rules(), mandatory=[weak])
    assert next(x for x in got if x.charger is weak).mandatory


def test_same_order_whatever_the_lookup_gives():
    every = [c(10.0 + k * 5.0, off_m=(k % 4) * 300.0, kw=150 + (k % 3) * 50) for k in range(30)]
    a = [x.charger for x in corridor.candidates(CTRACK, w.flat_near(every), Rules())]
    b = [x.charger for x in corridor.candidates(CTRACK, w.flat_near(list(reversed(every))), Rules())]
    assert a == b


def test_ways_from_the_matrix_answer():
    tr = Track([(0.0, i / 111.32) for i in range(11)], [i * 1000.0 for i in range(11)], [i * 36.0 for i in range(11)],
               [i * 180.0 for i in range(11)])
    ch = Charger((0.02, 5 / 111.32), 150, 4, "x")
    cand = Candidate(ch, 5, 5_000.0, 2_200.0, 5_720.0, 412.0)
    body = corridor.matrix_request([cand], tr)
    assert '"sources"' in body and '"targets"' in body and "kilometers" in body
    got = corridor.matrix_apply([cand, cand], '{"sources_to_targets":[[{"distance":3.1,"time":240},{}],[{},{"distance":null}]]}')
    assert got[0].detour_m == pytest.approx(6_200.0)
    assert got[0].detour_s == pytest.approx(480.0)
    assert got[0].exact and not got[1].exact
    asked = []
    out = corridor.matrix_fetch(lambda url, b, t: asked.append((url, b)) or '{"sources_to_targets":[[{"distance":1,"time":60}]]}',
                                "http://valhalla.test", [cand], tr)
    assert asked[0][0] == "http://valhalla.test/sources_to_targets" and out[0].detour_m == pytest.approx(2_000.0)


# --- the planner's rules on straight roads of 180 Wh/km, 77 kWh (ChargePlanner*Test, ChargeMinMinutesTest)

def road(km):
    return Track([(0.0, i / 111.32) for i in range(km + 1)], [i * 1000.0 for i in range(km + 1)],
                 [i * 36.0 for i in range(km + 1)], [i * 180.0 for i in range(km + 1)])


def at_km(k, kw=300, op="made-up op"):
    return Charger((0.0, k / 111.32), kw, 4, op)


def as_plan(res):
    return planner.Plan(res.stops(), res.arrive_percent)


def test_over_the_limit_when_nothing_else_reaches():
    plan = as_plan(chain.plan(road(520), CAR, 60.0, w.flat_near([at_km(200, 150)]), Rules(charge_up_to=80.0)))
    assert len(plan.stops) == 1
    assert plan.stops[0].over_limit and plan.stops[0].leave_percent > 80.0
    assert plan.arrive_percent >= 10.0


def test_limit_holds_when_another_charger_reaches():
    plan = as_plan(chain.plan(road(520), CAR, 60.0, w.flat_near([at_km(200, 150), at_km(400, 150)]), Rules(charge_up_to=80.0)))
    assert len(plan.stops) == 2
    for s in plan.stops:
        assert not s.over_limit and s.leave_percent <= 80.0 + 1e-9


def test_replay_keeps_the_allowed_stop():
    ch = at_km(200, 150)
    capped = planner.replay(road(520), CAR, 60.0, [ch], Rules(charge_up_to=80.0))
    above = planner.replay(road(520), CAR, 60.0, [ch], Rules(charge_up_to=80.0), {ch})
    assert capped.stops[0].leave_percent == pytest.approx(80.0)
    assert above.stops[0].over_limit


def test_replay_charges_enough_for_the_next_stop():
    # stops at 100 and 450 km: 80 % at the first reaches only 342 km, the second needs ~85 %
    plan = planner.replay(road(520), CAR, 60.0, [at_km(100), at_km(450)], Rules(charge_up_to=80.0))
    assert plan.stops[1].arrive_percent >= 10.0
    assert plan.stops[0].over_limit


def test_networks_preferred_wins_and_strongest_without():
    every = [at_km(190, 300, "IONITY GmbH"), at_km(160, 150, "EnBW mobility+ AG und Co.KG")]
    assert [x.network for x in every] == ["ionity", "enbw"]
    near = w.flat_near(every)
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, Rules(preferred=frozenset({"enbw"})))).stops[0].charger.network == "enbw"
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, Rules())).stops[0].charger.network == "ionity"
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, Rules(preferred=frozenset({"tesla"})))).stops[0].charger.network == "ionity"


def test_alternatives_near_and_strong_first():
    planned = at_km(150, 300, "made-up planned")
    every = [planned, at_km(140, 150, "EnBW"), at_km(155, 400, "made-up strong"), at_km(100, 350, "made-up too early"),
             at_km(170, 300, "made-up too late")]
    stop = planner.Stop(planned, 150_000.0, 15.0, 60.0, 20.0)
    a = planner.alternatives(road(300), stop, [planned], w.flat_near(every))
    assert [x.charger.operator for x in a] == ["made-up strong", "EnBW"]
    assert a[0].shift_m > 0 and a[1].shift_m < 0
    a = planner.alternatives(road(300), stop, [planned], w.flat_near(every), Rules(preferred=frozenset({"enbw"})))
    assert a[0].charger.operator == "EnBW"


def test_only_the_chosen_networks():
    only = Rules(preferred=frozenset({"tesla", "ionity"}), only=True)
    # reach ~214 km: IONITY at 80 km (early half), EnBW at 190 km (late half)
    plan = as_plan(chain.plan(road(400), CAR, 60.0, w.flat_near([at_km(80, op="IONITY GmbH"), at_km(190, op="EnBW")]), only))
    assert plan.stops and all(s.charger.network == "ionity" for s in plan.stops)
    assert plan.arrive_percent >= 9.5
    # others only when the chosen do not reach
    plan = as_plan(chain.plan(road(400), CAR, 60.0, w.flat_near([at_km(190, op="EnBW")]), only))
    assert len(plan.stops) == 1 and plan.stops[0].charger.network == "enbw" and only.outside(plan.stops[0].charger)
    every = [at_km(190, op="IONITY GmbH"), at_km(175, op="Shell Recharge"), at_km(200, op="Tesla Germany GmbH")]
    stop = as_plan(chain.plan(road(400), CAR, 60.0, w.flat_near(every), only)).stops[0]
    alts = planner.alternatives(road(400), stop, [stop.charger], w.flat_near(every), only)
    assert alts and all(x.charger.network in ("tesla", "ionity") for x in alts)


def test_a_favourite_wins_among_the_chosen_networks_only():
    tesla = at_km(190, 250, "Tesla Germany GmbH")
    ionity = at_km(191, 350, "IONITY GmbH")
    enbw = at_km(192, 400, "EnBW")
    near = w.flat_near([tesla, ionity, enbw])
    pref = frozenset({"tesla", "ionity"})
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, Rules(preferred=pref, only=True))).stops[0].charger.network == "ionity"
    fav = Rules(preferred=pref, only=True, rating=lambda ch: 5 if ch is tesla else 0)
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, fav)).stops[0].charger.network == "tesla"
    filt = Rules(preferred=pref, only=True, rating=lambda ch: 5 if ch is enbw else 0)
    assert as_plan(chain.plan(road(400), CAR, 60.0, near, filt)).stops[0].charger.network != "enbw"


def test_a_short_trip_below_the_reserve_still_stops():
    low = CAR.copy(soc_percent=12.0)
    plan = as_plan(chain.plan(road(60), low, 8.0, w.flat_near([at_km(5, 150)]), Rules()))
    assert len(plan.stops) == 1 and plan.arrive_percent >= 10.0 - 0.5
    weak = Charger((4_000.0 / 111_320.0, 10 / 111.32), 50, 4, "made-up op")
    assert len(chain.plan(road(60), low, 12.0, w.flat_near([weak]), Rules()).links) == 1
    assert not chain.plan(road(60), low, 40.0, w.flat_near([at_km(5, 150)]), Rules()).links


def test_a_short_stop_charges_the_minutes_set():
    ch = at_km(300, 150)
    full = CAR.copy(soc_percent=95.0)
    short = planner.replay(road(400), full, 95.0, [ch], Rules(charge_up_to=80.0))
    assert short.stops[0].charge_minutes < 10.0
    long_ = planner.replay(road(400), full, 95.0, [ch], Rules(charge_up_to=80.0, min_minutes=10.0))
    assert long_.stops[0].charge_minutes >= 10.0 and long_.arrive_percent > short.arrive_percent
    planned = as_plan(chain.plan(road(400), full, 95.0, w.flat_near([ch]), Rules(charge_up_to=80.0, min_minutes=10.0)))
    assert planned.stops[0].charge_minutes >= 10.0
    # never above the highest level for it
    capped = planner.replay(road(400), full, 95.0, [ch], Rules(charge_up_to=40.0, min_minutes=60.0))
    assert capped.stops[0].leave_percent == pytest.approx(40.0)


def test_weather_moves_the_stop():
    car = energy.Car(capacity_wh=77_000, soc_percent=80.0, outside_celsius=12.0)
    km = 450
    pts = [w.pos(i / 2.0) for i in range(km * 2 + 1)]
    kmh = [120.0] * len(pts)
    every = [w.charger(float(k), 300) for k in range(8, km, 12)]
    rules = Rules(at_charger=5.0, at_destination=5.0)

    def first_stop_km(weather):
        tr = energy_track(pts, kmh, car, weather=weather)
        return chain.plan(tr, car, 80.0, w.near(every), rules).links[0].cand.along_m / 1000
    calm = first_stop_km(None)
    head = first_stop_km(lambda p, s: Conditions(wind_from_deg=90.0, wind_ms=8.0))
    tail = first_stop_km(lambda p, s: Conditions(wind_from_deg=270.0, wind_ms=8.0))
    rain = first_stop_km(lambda p, s: Conditions(rain_mm_h=3.0))
    cold = first_stop_km(lambda p, s: Conditions(celsius=-8.0))
    assert head < calm and rain < calm and cold < calm
    assert tail > calm
    assert first_stop_km(lambda p, s: Conditions(celsius=12.0)) == pytest.approx(calm)
    assert first_stop_km(lambda p, s: None) == pytest.approx(calm)


def test_rules_from_the_json_form():
    r = planner.rules_from_dict({"at_charger": 8, "at_destination": 15, "charge_up_to": 85, "min_kw": 150,
                                 "preferred": ["IONITY", "tesla"], "only": True, "stop_extra_min": 4})
    assert (r.at_charger, r.at_destination, r.charge_up_to, r.min_kw, r.stop_extra_minutes) == (8.0, 15.0, 85.0, 150, 4.0)
    assert r.preferred == frozenset({"ionity", "tesla"}) and r.strict
    assert planner.rules_from_dict(None) == Rules()
    assert distance_m((0.0, 0.0), (0.0, 1 / 111.32)) == pytest.approx(1000.0)


def test_a_long_way_down_gives_back_more_than_it_takes():
    # down a mountain (more back than it takes): levels above full arrive as full, one at a time
    tr = w.track(400, per_km=lambda i: -160.0 if 100 < i <= 160 else 190.0)
    cands = [Candidate(w.charger(float(k), 300, w.NETS[k % 5]), k, k * 1000.0, 0.0, 0.0, 0.0)
             for k in (60, 100, 105, 120, 140, 160, 200, 260, 300)]
    for start in (30.0, 70.0, 95.0):
        for rules in (Rules(), Rules(charge_up_to=100.0, at_destination=20.0)):
            res = chain.solve(tr, cands, CAR, start, rules)
            cost, ref = reference_solve(tr, cands, CAR, start, rules)
            assert res.cost == cost
            assert [cands.index(lk.cand) + 1 for lk in res.links] == [k for k, _ in ref]
            assert chain.chain_cost(chain.Model(tr, cands, CAR, start, rules), ref) == pytest.approx(cost, abs=1e-6)
