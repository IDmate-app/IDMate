"""The consumption of the statement against cars whose consumption is known.

A simulated car drives and charges for a year, with everything that happens in
real life: short hops before a fill-up, partial charges, trips, rounded states
of charge, standing losses, records that are merged, cut off or carry another
car's energy. The model only sees the charges; its months must match the truth."""

import os
import random
from statistics import mean

import pytest

pytest.importorskip("flask", reason="needs the full app dependencies")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-suite")
import app  # noqa: F401  — imported first to break the blueprint circular import
from statement_stats import home_segment, interval_walk, kwh_per_point

CASES = {
    "commuting": dict(hops=[40, 90, 150], full=[80], lazy=.2),
    "short hops and fill-ups": dict(hops=[3, 8, 20, 90], full=[60, 80, 100], part=.3),
    "trips": dict(hops=[20, 100, 250], full=[80, 100], ext=.35),
    "partial charges": dict(hops=[20, 80, 150], full=[80], part=.6),
    "whole percent, inexact": dict(hops=[5, 40, 120], full=[70, 90], part=.2, jitter=.8),
    "tenths of a percent": dict(hops=[5, 40, 120], full=[70, 90], part=.2, jitter=.1, digits=1),
    "standing losses": dict(hops=[5, 30, 100], full=[80], part=.2, park=3),
    "several charges in one record": dict(hops=[20, 80, 150], full=[80], ext=.05, part=.1, lazy=.2, merge=.12),
    "energy missing in the record": dict(hops=[20, 80, 150], full=[80], ext=.1, part=.2, spoil=[.1, .3, .5]),
    "another car on the meter": dict(hops=[20, 80, 150], full=[80], ext=.1, part=.2, spoil=[4, 6, 8]),
}


def _year(rng, hops, full, lazy=.5, part=0, ext=0, park=.3, jitter=.3, digits=0, merge=0, spoil=()):
    """(charges, {month: [kWh at the meter, km]} between charges at home, [kWh, km] of all)"""
    cap, eff = rng.choice([55, 77, 86]), rng.uniform(.86, .93)
    soc, odo = rng.uniform(40, 80), rng.uniform(1e3, 9e4)
    charges, home_truth, everything, since = [], {}, [0, 0], [0, 0]
    for month in range(1, 13):
        ym, base, km, target = f"2026-{month:02d}", rng.uniform(15, 25), 0, rng.uniform(300, 2500)
        while km < target:
            per100 = base * rng.uniform(.85, 1.2)
            d = min(rng.choice(hops) * rng.uniform(.6, 1.4), max(1, (soc - 4) * cap / per100))
            used = d * per100 / 100 + rng.uniform(0, park)
            soc, odo, km = soc - used / cap * 100, odo + d, km + d
            since = [since[0] + used / eff, since[1] + d]
            if soc > 60 and rng.random() < lazy:
                continue
            home = rng.random() >= ext
            lift = rng.uniform(1, 15) if rng.random() < part else max((rng.choice(full) if home else 80) - soc, 0)
            lift = min(lift, 99 - soc)
            if lift <= .3:
                continue
            kwh, start = lift * cap / 100 / (eff * rng.uniform(.98, 1.02)), soc
            soc += lift
            both_home = home and charges and charges[-1]["is_home_charge"]
            for t in ([home_truth.setdefault(ym, [0, 0])] if both_home else []) + [everything]:
                t[0] += since[0]
                t[1] += since[1]
            since = [0, 0]
            new = dict(ym=ym, odometer=round(odo), is_home_charge=home, total_kwh=round(kwh, 2),
                       session_cost=kwh * (.34 if home else .6), soc_start=round(start + rng.gauss(0, jitter), digits),
                       soc_end=round(soc + rng.gauss(0, jitter), digits))
            last = charges[-1] if charges else None
            if both_home and last["ym"] == ym and not last.get("merged") and rng.random() < merge:
                last.update(odometer=new["odometer"], soc_end=new["soc_end"], merged=True,
                            total_kwh=last["total_kwh"] + new["total_kwh"], session_cost=last["session_cost"] + new["session_cost"])
            else:
                charges.append(new)
    for s in charges:
        if spoil and s["is_home_charge"] and s["total_kwh"] > 8 and rng.random() < .06:
            f = rng.choice(spoil)
            s["total_kwh"], s["session_cost"] = s["total_kwh"] * f, s["session_cost"] * f
    return charges, home_truth, everything


@pytest.mark.parametrize("case", CASES)
def test_months_match_the_known_consumption(case):
    rng, months, years = random.Random(11), [], []
    for _ in range(40):
        charges, truth, everything = _year(rng, **CASES[case])
        cons, incl = interval_walk(charges)
        for ym, (kwh, km) in truth.items():
            if km >= 100 and ym in cons:
                months.append((cons[ym]["kwh"] / cons[ym]["dist"]) / (kwh / km) * 100 - 100)
        kwh, km = (sum(m[k] for m in incl.values()) for k in ("kwh", "dist"))
        years.append(kwh / km / (everything[0] / everything[1]) * 100 - 100)
    assert len(months) > 250
    assert mean(map(abs, months)) < 1.5 and abs(mean(months)) < 1
    assert sum(abs(e) > 10 for e in months) <= len(months) * .01
    assert mean(map(abs, years)) < 4


def _s(odo, kwh, start, end, home=True, ym="2026-08", price=.34):
    return dict(ym=ym, odometer=odo, is_home_charge=home, total_kwh=kwh, session_cost=(kwh or 0) * price,
                soc_start=start, soc_end=end)


def test_usual_kwh_per_point_follows_the_car_and_needs_three_charges():
    old = [_s(i, 27.0, 20, 80) for i in range(20)]
    new = [_s(100 + i, 33.0, 20, 80) for i in range(20)]
    usual = kwh_per_point(old + new)
    assert usual[0] == pytest.approx(.45) and usual[-1] == pytest.approx(.55)
    assert kwh_per_point(old[:2]) == [None, None] and kwh_per_point([]) == []
    assert kwh_per_point([_s(0, 27.0, 20, 80, home=False)] * 5) == [None] * 5


@pytest.mark.parametrize("prev, cur, d, driven, stored", [
    ((40, 80), (60, 80, 18.0), 100, 18.0, 0.0),            # back to the same level: all of it was driven
    ((40, 80), (30, 50, 18.0), 250, 45.0, -27.0),          # partial charge: the rest came out of the battery
    ((40, 60), (55, 90, 31.5), 20, 4.5, 27.0),             # short hop, then a fill-up
    ((40, 80), (78, 80, 1.0), 10, 1.8, -0.8),              # too small to measure by itself: the usual value
    ((40, 80), (60, 80, 5.0), 100, 18.0, 0.0),             # part of the charge is missing
    ((40, 80), (30, 80, 120.0), 500, 120.0, 0.0),          # two charges in one record, driven in between
    ((40, 80), (60, 50, 27.0), 250, 54.0, -27.0),          # the same, and the record ends below its start
    ((40, 80), (30, 80, 400.0), 200, 45.0, 0.0),           # no car takes 200 kWh/100 km: not its energy
    ((40, 80), (60, 80, 0.0), 100, 18.0, 0.0),             # nothing metered
    ((40, 50), (70, 80, 9.0), 100, None, 9.0),             # charged elsewhere
    ((40, None), (60, 80, 18.0), 100, 18.0, 0.0),          # level unknown: what was metered
    ((40, 80), (None, None, 18.0), 100, 18.0, 0.0),
    ((40, 80), (60, None, 9.0), 100, 18.0, -9.0),          # end unknown
])
def test_a_segment_by_hand(prev, cur, d, driven, stored):
    got = home_segment(_s(0, 20, *prev), _s(d, cur[2], *cur[:2]), d, .9)
    assert got[0] == (None if driven is None else pytest.approx(driven)) and got[1] == pytest.approx(stored)


def test_energy_and_money_stay_complete_until_the_next_trip():
    """What a fill-up stores reaches the trip, whatever the charges before looked like."""
    charges = [_s(0, 36.0, 40, 80), _s(20, 18.0, 78, 98), _s(220, 9.0, 55, 65), _s(230, 27.0, 62, 92),
               _s(600, 40.0, 20, 70, home=False, price=.6)]
    cons, incl = interval_walk(charges)
    assert incl["2026-08"]["kwh"] == pytest.approx(18 + 9 + 27 + 40)
    assert incl["2026-08"]["cost"] == pytest.approx((18 + 9 + 27) * .34 + 40 * .6)
    assert incl["2026-08"]["dist"] == 600 and cons["2026-08"]["dist"] == 230
    assert cons["2026-08"]["kwh"] == pytest.approx((2 + 43 + 3) * .9)


def test_charges_without_any_figures_do_no_harm():
    assert interval_walk([]) == ({}, {})
    blank = [dict(_s(i * 50, None, None, None), session_cost=None) for i in range(4)]
    assert interval_walk(blank) == ({}, {})
    assert interval_walk([_s(100, 9.0, 40, 50), _s(100, 9.0, 50, 60), _s(90, 9.0, 60, 70)]) == ({}, {})
