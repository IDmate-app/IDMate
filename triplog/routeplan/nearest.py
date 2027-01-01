"""The point of a line nearest to a place, found in a grid of the line's points instead of looking at
every point - the same answer (of equals the first), only quicker on long lines."""

import math
import threading
from collections import OrderedDict

from .chargers import M_PER_DEG, distance_m

CELL = 0.01
# rings of cells looked at before the whole line is
MAX_RINGS = 6

_grids = OrderedDict()
_lock = threading.Lock()
_KEEP = 32


def _grid(points):
    key = id(points)
    with _lock:
        got = _grids.get(key)
        if got is not None and got[0] is points:
            _grids.move_to_end(key)
            return got[1]
    cells = {}
    for i, p in enumerate(points):
        cells.setdefault((math.floor(p[0] / CELL), math.floor(p[1] / CELL)), []).append(i)
    with _lock:
        _grids[key] = (points, cells)
        while len(_grids) > _KEEP:
            _grids.popitem(last=False)
    return cells


def _reach(lat, rings):
    """Metres around a place the cells up to [rings] around its own surely hold."""
    return rings * CELL * M_PER_DEG * min(1.0, math.cos(math.radians(min(89.0, abs(lat) + (rings + 1) * CELL)))) * 0.99


def within(points, at, near_m):
    """Whether any point of [points] is within [near_m] of [at]: only the cells that near are looked at."""
    rings = 1
    while _reach(at[0], rings) < near_m and rings < 50:
        rings += 1
    cells = _grid(points)
    la = math.floor(at[0] / CELL)
    lo = math.floor(at[1] / CELL)
    return any(distance_m(points[i], at) <= near_m for a in range(la - rings, la + rings + 1)
               for b in range(lo - rings, lo + rings + 1) for i in cells.get((a, b), ()))


def nearest(points, at, lo=0, hi=None):
    """The index in [lo, hi] (hi: the last) of the point of [points] nearest to [at], and the distance."""
    if hi is None:
        hi = len(points) - 1
    if hi < lo:
        return lo, math.inf
    if hi - lo < 400:
        return _scan(points, at, lo, hi)
    cells = _grid(points)
    la = math.floor(at[0] / CELL)
    lo_c = math.floor(at[1] / CELL)
    best, bd = -1, math.inf
    for r in range(0, MAX_RINGS + 1):
        for a in range(la - r, la + r + 1):
            for b in range(lo_c - r, lo_c + r + 1):
                if r and abs(a - la) != r and abs(b - lo_c) != r:
                    continue                                  # inside: looked at already
                for i in cells.get((a, b), ()):
                    if lo <= i <= hi:
                        d = distance_m(points[i], at)
                        if d < bd or (d == bd and i < best):
                            bd, best = d, i
        if best >= 0 and bd <= _reach(at[0], r):
            return best, bd
    return _scan(points, at, lo, hi)


def _scan(points, at, lo, hi):
    best, bd = lo, math.inf
    for i in range(lo, hi + 1):
        d = distance_m(points[i], at)
        if d < bd:
            bd, best = d, i
    return best, bd
