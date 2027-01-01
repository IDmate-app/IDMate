"""The road the driver chose stays the road (Mate's NaviDirection: "ich wähle die Alternativroute …
dann soll er auch bei dieser groben Richtung bleiben … Und danach soll er auf der Route, die ich
gewählt habe, Ladestationen platzieren"). The route over the charging stops is the map server's
between the waypoints, whatever road was chosen: the chosen line gives points to drive through
([anchors]). Also how much of one line another runs along ([share]), for telling routes apart.
"""

import math

from .chargers import distance_m
from .nearest import nearest, within

# a stretch between two stops shorter than this needs no point to drive through
SHORT_M = 40_000.0
# about one point to drive through per this length of a stretch
EVERY_M = 120_000.0
# a stop further from the chosen line than this is not on it: no points for the stretches at it
ON_LINE_M = 5_000.0


def along(line):
    """Metres from the start at each point of [line]."""
    out = [0.0] * len(line)
    for i in range(1, len(line)):
        out[i] = out[i - 1] + distance_m(line[i - 1], line[i])
    return out


def dense(line, step_m):
    """[line] with further points, so that none is more than [step_m] from the next."""
    out = [line[0]]
    for a, b in zip(line, line[1:]):
        n = int(math.ceil(distance_m(a, b) / step_m))
        for k in range(1, n):
            f = k / n
            out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
        out.append(b)
    return out


def share(like, line, step_m, near_m):
    """How much of [like] the route [line] runs along, 0..1: of points every [step_m], those with the
    line within [near_m]. [line] is a dense one (see dense, a step of near_m at most)."""
    if len(like) < 2 or len(line) < 2:
        return 0.0
    n = hit = 0
    since = step_m
    for i, p in enumerate(like):
        if i:
            since += distance_m(like[i - 1], p)
        if since < step_m:
            continue
        since = 0.0
        n += 1
        if within(line, p, near_m):
            hit += 1
    return hit / n if n else 0.0


def anchors(like, stops):
    """For a route from stops[0] over the others to the last, in the order along [like]: the points of the
    chosen line to drive through, each as (index of the stop it comes before, the point). None for a
    stretch where a stop is not on the line or lies behind the one before it."""
    if like is None or len(like) < 3 or len(stops) < 2:
        return []
    cum = along(like)
    at = []
    for p in stops:
        i, d = nearest(like, p)
        at.append(i if d <= ON_LINE_M else None)
    out = []
    for k in range(1, len(stops)):
        a, b = at[k - 1], at[k]
        if a is None or b is None:
            continue
        length = cum[b] - cum[a]
        if length < SHORT_M:
            continue
        n = int(math.ceil(length / EVERY_M))
        last = a
        for i in range(1, n + 1):
            want = cum[a] + length * i / (n + 1)
            j = last
            while j < b and cum[j] < want:
                j += 1
            if j <= last or j >= b:
                continue
            out.append((k, like[j]))
            last = j
    return out
