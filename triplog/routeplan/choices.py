"""The routes to choose from (L-036, Mate's NaviRouteChoices: "3 Routenoptionen - optimal,
schnellste und kürzeste. Aber nur, wenn die auch voneinander abweichen"): which of the routes
the map server gave are shown, and what each of them is called. Asked side by side: the fastest
with its alternatives, and two with the distance weighed in.
"""

import math
from concurrent.futures import ThreadPoolExecutor

from . import sidetrip, valhalla
from .chargers import distance_m
from .direction import dense, share

# what a kilometre less is worth in minutes for the best route: a way round of 10 km has to save 5 min
MIN_PER_KM = 0.5
# a route is offered only up to this much slower than the fastest (a share and some minutes)
SLOWER = 1.25
SLOWER_MIN = 5.0
# of routes this close to the shortest (a share and some km) the fastest of them counts as the shortest
NEAR_SHORTEST = 1.01
NEAR_SHORTEST_KM = 0.3
# the shortest is one of its own only when it is this much shorter than the others (a share, at least some km)
SHORTER = 0.01
SHORTER_KM = 0.2
# two routes are the same choice when they run apart on no more than this share of the way, at most APART_KM
APART = 0.1
APART_KM = 15.0
# no more routes than this beside each other
MAX = 3
# the shortest is asked for up to this far (straight from the start to the destination): beyond it runs over
# country roads for hours and is not offered
SHORT_ASK_M = 300_000.0
ALTERNATES = 2


def _whole(x):
    return int(math.floor(x + 0.5))


class Way:
    """A route to choose: its length, its time and its line. [shown]: the minutes as the card shows them -
    two routes with the same minutes on them are as fast as each other, in the choice too."""

    def __init__(self, km, minutes, line, route=None):
        self.km = km
        self.minutes = minutes
        self.line = line
        self.route = route
        self._dense = {}

    @property
    def shown(self):
        return _whole(self.minutes)

    def dense(self, step_m):
        got = self._dense.get(step_m)
        if got is None:
            got = self._dense[step_m] = dense(self.line, step_m)
        return got

    @staticmethod
    def of(route):
        return Way(route["distance_m"] / 1000.0, route["duration_s"] / 60.0, route["points"], route)


def _score(km, minutes):
    return minutes + km * MIN_PER_KM


def _shorter(km, than):
    return than - km >= max(SHORTER_KM, than * SHORTER)


def _grain(km):
    """How closely two lines of [km] are compared: every so many metres, side by side within so many."""
    return min(max(km * 1000 / 60, 50.0), 2_000.0), min(max(km * 10, 40.0), 400.0)


def side_trip(w, shown):
    """Whether the alternative [w] is far slower than one of those [shown] where it leaves its road."""
    step, near = _grain(w.km)
    return any(sidetrip.slower_apart(w.minutes, o.minutes, 1 - share(o.line, w.dense(near), step, near)) for o in shown)


def alike(a, b):
    """Whether [a] and [b] are the same road for the driver: they run apart on a small part of the way only."""
    if a is b:
        return True
    km = max(a.km, b.km)
    if km <= 0:
        return True
    step, near = _grain(km)
    need = 1 - min(APART, APART_KM / km)
    return share(a.line, b.dense(near), step, near) >= need and share(b.line, a.dense(near), step, near) >= need


def pick(fast, best=None, short=None, straight=lambda w, quick: w):
    """The routes to show as (kind, way), the best first: [fast] the server's fastest with its alternatives,
    [best] and [short] asked for with the distance weighed in. The best is the least of time and distance,
    whichever request gave it; the fastest and the shortest stand beside it only where they are other
    roads. Room left goes to an alternative that is another way, not a side trip: [straight] gives an
    alternative without the side trips in it, None when nothing is left of it."""
    every = list(fast) + [w for w in (best, short) if w is not None]
    if not every:
        return []
    quick = min(every, key=lambda w: (w.shown, w.km))
    fair = [w for w in every if w.minutes <= quick.minutes * SLOWER + SLOWER_MIN]
    least = min(w.km for w in fair)
    shortest = min((w for w in fair if w.km <= least * NEAR_SHORTEST + NEAR_SHORTEST_KM), key=lambda w: (w.shown, w.km))
    # the best is another road than the fastest only when it is clearly shorter
    top = min(fair, key=lambda w: _score(w.km, w.shown))
    if not _shorter(top.km, quick.km):
        top = quick
    out = []

    def new(w):
        return not any(alike(o, w) for _, o in out)
    # one road for both: it keeps the fastest's name
    if alike(top, quick):
        out.append(("fast", top))
    else:
        out.append(("best", top))
        out.append(("fast", quick))
    if new(shortest) and _shorter(shortest.km, min(w.km for _, w in out)):
        out.append(("short", shortest))
    if len(out) < MAX:
        for w in fast:
            if w not in fair or not new(w):
                continue
            other = straight(w, quick)
            if other is None or other is not w and (not new(other) or other.minutes > quick.minutes * SLOWER + SLOWER_MIN):
                continue
            if not side_trip(other, [o for _, o in out]):
                out.append(("alt", other))
                break
    return out


def roles(km, minutes):
    """What each route shown is, from its figures ([minutes] with the charging stops): "best", "fastest",
    "shortest", several at once or none (an alternative) - a route called the fastest is never slower than
    the one beside it."""
    if len(km) < 2 or len(km) != len(minutes):
        return [[] for _ in km]
    every = range(len(km))
    shown = [_whole(m) for m in minutes]
    fastest = min(every, key=lambda i: (shown[i], km[i]))
    least = min(km)
    # of those as short as the shortest the quicker one; none is the shortest where all are about the same length
    shortest = min((i for i in every if km[i] == least), key=lambda i: shown[i])
    if not any(_shorter(least, k) for k in km):
        shortest = None
    best = fastest if fastest == shortest else min(every, key=lambda i: _score(km[i], shown[i]))
    out = []
    for i in every:
        r = []
        # the fastest and the shortest at once is the best without saying so
        if i == best and not (i == fastest and i == shortest):
            r.append("best")
        if i == fastest:
            r.append("fastest")
        if i == shortest:
            r.append("shortest")
        out.append(r)
    return out


def idle(ways, names, minutes):
    """Which of the routes shown say nothing any more once the charging stops are planned: without a name
    ([names], see roles) they are only an alternative, and far slower than the fastest ([minutes] with the
    stops) where they leave its road."""
    quick = next((i for i, n in enumerate(names) if "fastest" in n), None)
    if quick is None:
        return [False for _ in ways]
    than = Way(ways[quick].km, minutes[quick], ways[quick].line)
    return [not n and i != quick and side_trip(Way(w.km, minutes[i], w.line), [than])
            for i, (w, n) in enumerate(zip(ways, names))]


def ask(base_url, start, dest, via=(), avoid=(), http=None, language=None, notes=None):
    """The routes to choose from as (kind, route), the best first. Only the fastest has to come: a refused
    one with the distance weighed in is left out (and said in [notes])."""
    points = [start] + list(via) + [dest]
    kinds = ["best"] + (["short"] if distance_m(start, dest) <= SHORT_ASK_M else [])
    with ThreadPoolExecutor(max_workers=1 + len(kinds)) as ex:
        # the map server gives alternatives only for a way without stops between
        fast = ex.submit(valhalla.routes, base_url, points, "fast", avoid=avoid, http=http, language=language,
                         alternates=0 if via else ALTERNATES)
        jobs = {k: ex.submit(valhalla.route, base_url, points, k, avoid=avoid, http=http, language=language) for k in kinds}
        ways = [Way.of(r) for r in fast.result()]
        got = {}
        for k, job in jobs.items():
            try:
                got[k] = Way.of(job.result())
            except Exception as e:
                if notes is not None:
                    notes.append("route %s refused: %s" % (k, str(e) or type(e).__name__))
    the_http = http or valhalla.default_http

    def straight(w, quick):
        """The alternative [w] without a side trip: asked for again through a point of what is left of it."""
        near = _grain(w.km)[1]
        for again in (True, False):
            try:
                through = sidetrip.check(base_url, w.route, quick.dense(near), near, avoid, the_http)
                if through is None:
                    return w
                if notes is not None:
                    notes.append("alternative %.1f km %.0f min makes a side trip - %s" % (
                        w.km, w.minutes, "asked for without it" if through and again else "left out"))
                if not through or not again:
                    return None
                w = Way.of(valhalla.route(base_url, points, "fast", http=http, language=language, avoid=avoid,
                                          through=[(len(points) - 1, through[0])]))
            except Exception as e:
                if notes is not None:
                    notes.append("alternative not looked at for side trips: %s" % (str(e) or type(e).__name__))
                return w
    chosen = pick(ways, got.get("best"), got.get("short"), straight)
    if notes is not None:
        notes.append("routes to choose from: " + ", ".join("%s %.1f km %.0f min" % (k, w.km, w.minutes) for k, w in chosen) +
                     " (of %d fast%s)" % (len(ways), "".join(", 1 " + k for k in got)))
    return [(k, w.route) for k, w in chosen]
