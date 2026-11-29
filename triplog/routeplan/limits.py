"""The speed limits along a route (Mate's NaviLimits): Valhalla's route answer carries none,
so the route's line goes once more to Valhalla's trace_attributes and comes back with the
limit of each road piece by its points. Looked up by the distance along the route
(along), or for places taken in their order along a similar line (walker) - the plan's own
route over its stops runs a little apart from the one the limits were asked for.
"""

import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor

from .chargers import M_PER_DEG, distance_m
from .polyline import encode6

log = logging.getLogger("triplog.routeplan")

UNLIMITED = -1
WALK_BACK = 20
WALK_ON = 400
# further than this from the line the limits were asked for: not known there
WALK_OFF_M = 300.0
PIECE_M = 100_000.0
PIECE_POINTS = 1500
TIMEOUT_S = 20.0
# the grids the walker finds a place's nearest points in, fine first (the same result as looking at
# every point of its window, only quicker)
_CELLS = (0.0025, 0.01)


class Limits:
    """The limit at each point of [points] (km/h, UNLIMITED, 0 not known)."""

    def __init__(self, points, limit, route=None):
        self.points = list(points)
        self.limit = list(limit)
        # the route these are the limits of; read only on it
        self.route = route
        self.metres = [0.0] * len(self.points)
        for i in range(1, len(self.points)):
            self.metres[i] = self.metres[i - 1] + distance_m(self.points[i - 1], self.points[i])
        self._exact = None
        self._grids = None

    def of(self, guided):
        """Whether these limits belong to [guided]: a new route meanwhile got the old route's limits."""
        return self.route is None or self.route is guided

    def along(self, driven):
        """The limit [driven] metres along the route (km/h), UNLIMITED where there is none (German motorway),
        None where it is not known: the piece that point lies on."""
        if len(self.points) < 2:
            return None
        lo, hi = 0, len(self.points) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.metres[mid] <= driven:
                lo = mid
            else:
                hi = mid
        v = self.limit[lo]
        return v if v != 0 else None

    def _index(self):
        if self._exact is None:
            exact = {}
            grids = [(cell, {}) for cell in _CELLS]
            for i, p in enumerate(self.points):
                exact.setdefault(p, []).append(i)
                for cell, cells in grids:
                    cells.setdefault((math.floor(p[0] / cell), math.floor(p[1] / cell)), []).append(i)
            self._exact = exact
            self._grids = grids
        return self._exact, self._grids

    def walker(self):
        """The limit near places taken in their order along a similar line: each looked up from where the
        last one was found, a little back and on - in one pass over the line, not a search of all of it at
        each place."""
        pts = self.points
        limit = self.limit
        last = len(pts) - 1
        exact, grids = self._index() if len(pts) >= 2 else ({}, ())
        state = [0]

        def walk(p):
            if len(pts) < 2:
                return None
            at = state[0]
            frm = max(0, at - WALK_BACK)
            to = min(last, at + WALK_ON)
            best = -1
            bd = math.inf
            # the same place on the line: no point of the window is nearer (the first of them, as a walk finds it)
            same = exact.get(p)
            if same is not None:
                for i in same:
                    if frm <= i <= to:
                        best, bd = i, 0.0
                        break
            if best < 0:
                for cell, cells in grids:
                    # the points of the window in the cells around: all within _reach() of p are among them
                    best, bd = -1, math.inf
                    la = math.floor(p[0] / cell)
                    lo = math.floor(p[1] / cell)
                    for a in (la - 1, la, la + 1):
                        for b in (lo - 1, lo, lo + 1):
                            for i in cells.get((a, b), ()):
                                if frm <= i <= to:
                                    d = distance_m(pts[i], p)
                                    if d < bd or (d == bd and i < best):
                                        bd = d
                                        best = i
                    if best >= 0 and bd <= min(WALK_OFF_M, _reach(p[0], cell)):
                        break
                else:
                    # nothing near: the whole window, for where the walk goes on from
                    best = frm
                    bd = math.inf
                    for i in range(frm, to + 1):
                        d = distance_m(pts[i], p)
                        if d < bd:
                            bd = d
                            best = i
            state[0] = best
            if bd > WALK_OFF_M:
                return None
            v = limit[best]
            return v if v != 0 else None
        return walk


def _reach(lat, cell):
    """Metres around a place the 3 x 3 cells of [cell] degrees surely hold."""
    return cell * M_PER_DEG * min(1.0, math.cos(math.radians(abs(lat) + 2 * cell))) * 0.99


def pieces(points):
    """Index ranges (inclusive, each sharing its last point with the next) of at most PIECE_M and PIECE_POINTS."""
    out = []
    start = 0
    m = 0.0
    for i in range(1, len(points)):
        m += distance_m(points[i - 1], points[i])
        if m >= PIECE_M or i - start >= PIECE_POINTS:
            out.append((start, i))
            start = i
            m = 0.0
    if start < len(points) - 1 or not out:
        out.append((start, len(points) - 1))
    return out


def piece_request(points):
    """The request for one piece: matched exactly where it can and snapped to the map where not
    ("walk_or_snap": over charging stops the exact walk failed)."""
    return json.dumps({"encoded_polyline": encode6(points), "shape_match": "walk_or_snap", "costing": "auto",
                       "filters": {"action": "include",
                                   "attributes": ["edge.speed_limit", "edge.begin_shape_index", "edge.end_shape_index"]}})


def piece_parse(n, text):
    """The limit at each of [n] points from a trace_attributes answer; None without edges."""
    edges = json.loads(text).get("edges")
    if not isinstance(edges, list):
        return None
    limit = [0] * n
    for e in edges:
        if not isinstance(e, dict):
            continue
        sl = e.get("speed_limit")
        if isinstance(sl, bool):
            v = 0
        elif isinstance(sl, (int, float)):
            v = int(sl)
        elif sl == "unlimited":
            v = UNLIMITED
        else:
            v = 0
        a = e.get("begin_shape_index", -1)
        b = e.get("end_shape_index", -1)
        if not isinstance(a, int) or not isinstance(b, int) or a < 0 or b < a:
            continue
        for k in range(a, min(b, n - 1) + 1):
            limit[k] = v
    return limit


def _piece(http, base_url, points):
    try:
        return piece_parse(len(points), http(base_url + "/trace_attributes", piece_request(points), TIMEOUT_S))
    except Exception as e:
        log.warning("speed limits: %s for %d points", e, len(points))
        return None


def load(http, base_url, points, route=None, said=None, workers=4):
    """The limits along [points] (the route's line); None when Valhalla cannot be asked. Long routes are
    asked in pieces of at most PIECE_M and PIECE_POINTS (the map server refused a 304 km route with HTTP
    400), side by side, and put together again; a piece that fails leaves its stretch unknown."""
    points = list(points)
    if len(points) < 2:
        return None
    limit = [0] * len(points)
    ps = pieces(points)
    if len(ps) == 1 or workers <= 1:
        got = [_piece(http, base_url, points[a:b + 1]) for a, b in ps]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(ps))) as ex:
            got = list(ex.map(lambda r: _piece(http, base_url, points[r[0]:r[1] + 1]), ps))
    ok = [(a, lim) for (a, _), lim in zip(ps, got) if lim is not None]
    for a, lim in ok:
        for k, v in enumerate(lim):
            if v != 0:
                limit[a + k] = v
    if said is not None:
        said("%d of %d pieces" % (len(ok), len(ps)))
    return Limits(points, limit, route) if ok else None
