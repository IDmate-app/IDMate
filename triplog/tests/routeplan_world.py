"""Routes and chargers for the tests of the route planner (routeplan), all on the equator,
a point every km - made-up straight lines, no real places."""

import math

from routeplan.chargers import Charger, distance_m
from routeplan.track import Track

NETS = ["IONITY GmbH", "EnBW", "Tesla Germany GmbH", "Aral pulse", "made-up op"]


def pos(km, off_m=0.0):
    """A place [km] along the equator going east, [off_m] north of it."""
    return (off_m / 111_320.0, km / 111.32)


def track(km, wh_per_km=180.0, kmh=120.0, per_km=None):
    """A straight route of [km] km at [kmh], each km taking [wh_per_km] (or what [per_km] gives for it)."""
    wh = [0.0] * (km + 1)
    for i in range(1, km + 1):
        wh[i] = wh[i - 1] + (per_km(i) if per_km is not None else wh_per_km)
    return Track([pos(float(i)) for i in range(km + 1)], [i * 1000.0 for i in range(km + 1)],
                 [i * 3600.0 / kmh for i in range(km + 1)], wh)


def charger(km, kw=150, op="made-up op", off_m=0.0):
    return Charger(pos(km, off_m), kw, 4, op)


def near(chargers):
    """A lookup as the index does it: a grid by 10 km."""
    cells = {}
    for c in chargers:
        cells.setdefault(math.floor(c.at[1] * 111.32 / 10), []).append(c)

    def look(p, r, kw):
        k = math.floor(p[1] * 111.32 / 10)
        span = int(r / 10_000)
        out = []
        for cell in range(k - 1 - span, k + 2 + span):
            out.extend(c for c in cells.get(cell, ()) if c.kw >= kw and distance_m(c.at, p) <= r)
        return out
    return look


def flat_near(chargers):
    """A lookup over a plain list."""
    def look(p, r, kw):
        return [c for c in chargers if c.kw >= kw and distance_m(c.at, p) <= r]
    return look
