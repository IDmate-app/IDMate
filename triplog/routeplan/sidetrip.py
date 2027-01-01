"""An alternative is another way to the destination, not a side trip ("dabei geht es ja um die Alternative,
nicht darum einen Abstecher zu machen": off the motorway and through a town, L-039). The map server makes its alternatives over some place between: the best way there and the best way
on, whatever lies around that place - and it lets such a detour take up to twice as long as the road left.
Two tests: where the alternative leaves the road of another route it must not be far slower than that
([slower_apart]), and no piece of it may be a way round that the server itself would not drive ([loops]).
"""

import json
import math

from . import valhalla
from .direction import along
from .nearest import within

# where two routes run apart, the other one may be this much slower there (a share and some minutes)
SLOWER = 0.25
SLOWER_MIN = 2.0
# a piece of the way takes this much longer than the quickest between its ends (a share and at least some
# minutes): a side trip
LOOP = 0.15
LOOP_MIN = 3.0
# the pieces looked at: this share of the stretch apart, within these bounds, each cut in so many
PIECE = 0.35
PIECE_MIN_M = 12_000.0
PIECE_MAX_M = 40_000.0
CUTS = 4
# between two places next to each other the way's own time counts when it is longer than the quickest by more
# than this (a share and at least some seconds): a town between them. Less is the steps' mean speed only
OWN = 0.25
OWN_S = 60.0
# no more places than this in one question to the server
MOST = 32
TIMEOUT_S = 8.0


def slower_apart(minutes, than_minutes, apart):
    """Whether a route of [minutes] is far slower than one of [than_minutes] where they run [apart] (the share
    of the other's way, 0..1) - over the whole trip ten minutes through a town look like little."""
    return minutes - than_minutes > SLOWER * than_minutes * apart + SLOWER_MIN


def stretch_apart(line, other, near_m):
    """The first and the last point of [line] with no point of the (dense) [other] within [near_m], None
    when there is none."""
    off = [i for i, p in enumerate(line) if not within(other, p, near_m)]
    return (off[0], off[-1]) if off else None


def places(line, cum, first, last, step_m):
    """Indexes of [line] about [step_m] apart from [first] to [last], both of them in it."""
    out = [first]
    for i in range(first + 1, last):
        if cum[i] - cum[out[-1]] >= step_m and cum[last] - cum[i] >= step_m / 2:
            out.append(i)
    if last > out[-1]:
        out.append(last)
    return out


def times(base_url, points, avoid, http):
    """Seconds of the quickest way from each of [points] to each, None where the server knows none."""
    locs = [{"lat": p[0], "lon": p[1]} for p in points]
    costing = valhalla.route_request(points[:2], "fast", avoid=avoid).get("costing_options")
    q = {"costing": "auto", "units": "kilometers", "sources": locs, "targets": locs}
    if costing:
        q["costing_options"] = costing
    rows = json.loads(http(base_url + "/sources_to_targets", json.dumps(q), TIMEOUT_S))["sources_to_targets"]
    return [[c["time"] if isinstance(c.get("time"), (int, float)) else None for c in row] for row in rows]


def legs_of(secs, own):
    """Seconds from each place to the next: the quickest ones, or the way's [own] where that is clearly longer."""
    out = []
    for k, o in enumerate(own):
        s = secs[k][k + 1]
        out.append(s if s is None or o - s <= max(OWN_S, OWN * s) else o)
    return out


def loops(at, secs, cum, piece_m, own):
    """The shortest pieces of a way that are side trips, as (from, to) in [at] (indexes of the line, [cum] its
    metres): over the places between it takes much longer than straight from one end to the other. [own]: the
    way's seconds from each place to the next."""
    each = legs_of(secs, own)
    bad = []
    for n in range(1, len(at)):
        for a in range(len(at) - n):
            b = a + n
            if n > 1 and cum[at[b]] - cum[at[a]] > piece_m * 1.3 or any(x >= a and y <= b for x, y in bad):
                continue
            legs = each[a:b]
            if secs[a][b] is None or None in legs:
                continue
            if sum(legs) - secs[a][b] > max(LOOP_MIN * 60, LOOP * secs[a][b]):
                bad.append((a, b))
    return bad


def check(base_url, route, other, near_m, avoid, http):
    """Whether [route], an alternative to [other] (a dense line), has a side trip in it. None: it has not.
    Else the points to drive through for the same way without it - none when nothing else is left of it."""
    line = route["points"]
    ends = stretch_apart(line, other, near_m)
    if ends is None:
        return []
    cum = along(line)
    apart = cum[ends[1]] - cum[ends[0]]
    piece = min(max(apart * PIECE, PIECE_MIN_M), PIECE_MAX_M)
    # from a little before it leaves the other road to a little after it is back on it
    first, last = ends
    while first > 0 and cum[ends[0]] - cum[first] < piece / 2:
        first -= 1
    while last < len(line) - 1 and cum[last] - cum[ends[1]] < piece / 2:
        last += 1
    step = max(piece / CUTS, (cum[last] - cum[first]) / (MOST - 2))
    at = places(line, cum, first, last, step)
    if len(at) < 2:
        return None
    scale = route["distance_m"] / cum[-1] if cum[-1] > 0 else 1.0
    clock = [valhalla.time_at(route, cum[i] * scale) for i in at]
    bad = loops(at, times(base_url, [line[i] for i in at], avoid, http), cum, max(piece, 2 * step),
                [b - a for a, b in zip(clock, clock[1:])])
    if not bad:
        return None
    # the longest run of places apart from the other road and in no side trip: its middle keeps the way
    runs, run = [], []
    for k, i in enumerate(at):
        if ends[0] <= i <= ends[1] and not any(a < k < b or b == a + 1 and k in (a, b) for a, b in bad):
            run.append(i)
        else:
            runs.append(run)
            run = []
    best = max(runs + [run], key=lambda r: cum[r[-1]] - cum[r[0]] if r else -1.0)
    # a little of it beside the side trip is no way of its own
    if not best or cum[best[-1]] - cum[best[0]] < piece:
        return []
    middle = (cum[best[0]] + cum[best[-1]]) / 2
    return [line[min(best, key=lambda i: abs(cum[i] - middle))]]
