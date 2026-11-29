"""The heights along a route (Mate's ChargeHeights: "Steigung (Höhen der Grundroute)"),
asked once per route from Valhalla's /height (a point every STEP_M) and kept for the
routes planned over the stops of the same trip: those run on the same roads but for the
way to and from the chargers, which take the height of the nearest point. Smoothed over
SMOOTH points: the height model's steps of a few metres would otherwise count as hills.
"""

import json
import math
import threading
from collections import OrderedDict

from .chargers import distance_m

# a point every so many metres
STEP_M = 400.0
SMOOTH = 5
NEAR_M = 1_000.0
# the most points one request carries (1600 km at STEP_M)
MAX_POINTS = 4_000
CELL = 0.01
TIMEOUT_S = 20.0


def _cell(d):
    return int(math.floor(d / CELL))


class Heights:
    """The height in metres at a place, None where none is known."""

    def __init__(self, samples, heights):
        self.samples = list(samples)
        self.heights = list(heights)
        self.cells = {}
        for i, p in enumerate(self.samples):
            self.cells.setdefault((_cell(p[0]), _cell(p[1])), []).append(i)

    def at(self, p):
        la, lo = _cell(p[0]), _cell(p[1])
        best = -1
        best_m = NEAR_M
        for a in (la - 1, la, la + 1):
            for b in (lo - 1, lo, lo + 1):
                for i in self.cells.get((a, b), ()):
                    d = distance_m(self.samples[i], p)
                    if d < best_m:
                        best_m = d
                        best = i
        return self.heights[best] if best >= 0 else None

    def describe(self):
        """Lowest and highest point of the profile, for the log."""
        return "%d points, %.0f-%.0f m" % (len(self.heights), min(self.heights, default=0.0), max(self.heights, default=0.0))


def resample(line, step_m=STEP_M):
    """[line] every [step_m] (its first and last point kept)."""
    if len(line) < 2:
        return list(line)
    out = [line[0]]
    last_i = 0
    since = 0.0
    for i in range(1, len(line)):
        since += distance_m(line[i - 1], line[i])
        if since >= step_m - 1e-6:
            out.append(line[i])
            last_i = i
            since = 0.0
    if last_i != len(line) - 1:
        out.append(line[-1])
    return out


def request(points):
    """The request body for [points]."""
    return json.dumps({"range": False, "height_precision": 0,
                       "shape": [{"lat": p[0], "lon": p[1]} for p in points]})


def parse(points, text):
    """The heights of Valhalla's answer, smoothed; None when there are none or all are the same (a server
    without a height model answers 0 everywhere - the road then counts as flat, said in the log)."""
    a = json.loads(text).get("height")
    if not isinstance(a, list) or len(a) != len(points) or len(a) < 2:
        return None
    raw = [float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan for v in a]
    # gaps (no data there) take their neighbour's height
    for i in range(len(raw)):
        if math.isnan(raw[i]):
            if i > 0:
                raw[i] = raw[i - 1]
            else:
                first = next((v for v in raw if not math.isnan(v)), None)
                if first is None:
                    return None
                raw[i] = first
    if all(v == raw[0] for v in raw):
        return None
    return Heights(points, smooth(raw))


def smooth(h):
    """Moving mean over SMOOTH points."""
    half = SMOOTH // 2
    out = []
    last = len(h) - 1
    for i in range(len(h)):
        frm, to = max(0, i - half), min(last, i + half)
        out.append(sum(h[frm:to + 1]) / (to - frm + 1))
    return out


def fetch(http, base_url, line):
    """Asks the server for [line]'s heights; None without a height model."""
    pts = resample(line)
    if len(pts) > MAX_POINTS:
        pts = resample(line, STEP_M * len(pts) / MAX_POINTS + 1)
    return parse(pts, http(base_url + "/height", request(pts), TIMEOUT_S))


# the heights of the routes planned last (a few base routes and their routes over the stops share them)
_kept = OrderedDict()
_lock = threading.Lock()
_KEEP = 6


def clear():
    with _lock:
        _kept.clear()


def for_line(http, base_url, line, found=None):
    """The heights for [line], asked once per route (a request that failed is asked again next time).
    [found] says for the log what came: points and range, "none" or the error."""
    if len(line) < 2:
        return None
    k = "%.5f,%.5f-%.5f,%.5f-%d" % (line[0][0], line[0][1], line[-1][0], line[-1][1], len(line))
    with _lock:
        if k in _kept:
            _kept.move_to_end(k)
            return _kept[k]
    try:
        h = fetch(http, base_url, line)
    except Exception as e:
        if found is not None:
            found("failed: %s" % e)
        return None
    if found is not None:
        found(h.describe() if h is not None else "none (the server has no height model)")
    with _lock:
        _kept[k] = h
        while len(_kept) > _KEEP:
            _kept.popitem(last=False)
    return h
