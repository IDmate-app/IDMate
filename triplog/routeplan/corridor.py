"""The chargers a plan may stop at (Mate's ChargeCorridor): those of the charger index near
the route; the network filter and the driver's own ratings as before. The way to a
charger and back is first reckoned from the distance as the crow flies (ROAD x there and
back); where a charger lies further off, the map server's matrix (one request for all of
them) gives the real way.
"""

import json
from bisect import bisect_left

from .chargers import display_name, distance_m, network_name, visit_rank
from .nearest import nearest

# entries of one network closer together than this are one station
STATION_M = 400.0
# the stations shown on the map: up to this far from the route (a town beside the motorway is in it)
SHOWN_M = 10_000.0
# off the route by more than this, the way there is asked of the map server when the charger is chosen
EXACT_FROM_M = 800.0
# roads are longer than the crow flies
ROAD = 1.3
# speed on the way to a charger off the motorway
APPROACH_KMH = 50.0
SAMPLE_M = 1_000.0
BIN_M = 3_000.0
PER_BIN = 3


class Candidate:
    """A charger by the route: [index] the nearest point of the track, [off_m] how far off the route it
    lies, [detour_m] and [detour_s] the way there and back on top of the route ([exact]: from the map
    server), [mandatory] the driver's own stop at a charger (charged there, never left out)."""
    __slots__ = ("charger", "index", "along_m", "off_m", "detour_m", "detour_s", "exact", "mandatory")

    def __init__(self, charger, index, along_m, off_m, detour_m, detour_s, exact=False, mandatory=False):
        self.charger = charger
        self.index = index
        self.along_m = along_m
        self.off_m = off_m
        self.detour_m = detour_m
        self.detour_s = detour_s
        self.exact = exact
        self.mandatory = mandatory

    def with_detour(self, m, s):
        return Candidate(self.charger, self.index, self.along_m, self.off_m, m, s, True, self.mandatory)

    def __str__(self):
        off = " (%.1f km off)" % (self.off_m / 1000) if self.off_m > 300 else ""
        return "%s %d kW at %.0f km%s" % (self.charger.network or "other", self.charger.kw, self.along_m / 1000, off)

    __repr__ = __str__


def estimated_detour_m(off_m):
    """The way there and back for a charger [off_m] off the route, as the crow flies x ROAD each way."""
    return 2 * off_m * ROAD


def estimated_detour_s(off_m):
    """... and its time at APPROACH_KMH."""
    return estimated_detour_m(off_m) / (APPROACH_KMH / 3.6)


def preferred(c, rules):
    """Whether [c] is of a chosen network."""
    return c.network is not None and c.network in rules.preferred


def candidates(track, near, rules, from_index=0, mandatory=(), keep=()):
    """The chargers of at least Rules.min_kw within Rules.search_m of the route from track index
    [from_index] on, each at its nearest point; the strict network filter applied; where many stand close
    together along the route only the best PER_BIN of each BIN_M (chosen network, rating, power, nearest to
    the road). Sorted along the route, the same order for the same input."""
    best = {}
    last_m = -1e9
    size = track.size
    metres = track.metres
    for i in range(from_index, size):
        if metres[i] - last_m < SAMPLE_M and i != size - 1:
            continue
        last_m = metres[i]
        for c in near(track.points[i], rules.search_m, rules.min_kw):
            if rules.strict and rules.outside(c):
                continue
            if c in best:
                continue
            best[c] = _nearest(track, c.at, i, from_index, rules.search_m + SAMPLE_M)
    mandatory = list(mandatory)
    keep = list(keep)
    # the driver's own stops at a charger: on the route, whatever their power or network; [keep]: those planned already
    for c in mandatory + keep:
        if c not in best:
            best[c] = _nearest(track, c.at, None, from_index, 0.0)
    mand = set(mandatory)
    kept = set(keep)
    all_ = [Candidate(c, at[0], metres[at[0]], at[1], estimated_detour_m(at[1]), estimated_detour_s(at[1]),
                      mandatory=c in mand) for c, at in best.items()]
    # the same place listed twice (two operators' entries of one site): the stronger one
    sites = {}
    for cand in all_:
        sites.setdefault("%.4f,%.4f" % (cand.charger.at[0], cand.charger.at[1]), []).append(cand)
    chosen = []
    for same in sites.values():
        fixed = next((x for x in same if x.mandatory or x.charger in kept), None)
        chosen.append(fixed if fixed is not None else max(same, key=lambda x: (x.charger.kw, x.charger.operator)))
    bins = {}
    for cand in chosen:
        bins.setdefault(int(cand.along_m / BIN_M), []).append(cand)
    out = []
    for b in bins.values():
        s = sorted(b, key=lambda x: (-(x.mandatory or x.charger in kept), -preferred(x.charger, rules),
                                     -visit_rank(rules.rating(x.charger)), -x.charger.kw, x.off_m,
                                     x.charger.at[0], x.charger.at[1]))
        fixed = [x for x in s if x.mandatory or x.charger in kept]
        rest = [x for x in s if not (x.mandatory or x.charger in kept)]
        out.extend(fixed + rest[:PER_BIN])
    out.sort(key=lambda x: (x.along_m, x.charger.at[0], x.charger.at[1]))
    return out


def _nearest(track, at, around, from_index, look_m):
    """The track point nearest to [at], looked for within [look_m] around [around] (or along the whole
    track), and the distance to it."""
    frm = from_index
    to = track.size - 1
    if around is not None:
        m = track.metres[around]
        frm = max(from_index, bisect_left(track.metres, m - look_m) - 1)
        to = min(track.size - 1, bisect_left(track.metres, m + look_m))
    return nearest(track.points, at, frm, to)


# --- the real way to chargers off the route ("wo nötig genau per einem Valhalla-Matrix-Aufruf"): one request
# to the map server's sources_to_targets from the route point next to each charger to the charger; the way
# back counts as long as the way there

MATRIX_MAX = 10
MATRIX_TIMEOUT_S = 20.0


def matrix_request(cands, track):
    def loc(p):
        return {"lat": p[0], "lon": p[1]}
    return json.dumps({"costing": "auto", "units": "kilometers",
                       "sources": [loc(track.points[c.index]) for c in cands],
                       "targets": [loc(c.charger.at) for c in cands]})


def matrix_apply(cands, text):
    """The candidates with the ways of the answer (there and back, the time too); those without an answer
    as they were."""
    rows = json.loads(text).get("sources_to_targets")
    if not isinstance(rows, list):
        return list(cands)
    out = []
    for i, c in enumerate(cands):
        row = rows[i] if i < len(rows) and isinstance(rows[i], list) else None
        cell = row[i] if row is not None and i < len(row) and isinstance(row[i], dict) else None
        km = cell.get("distance") if cell else None
        s = cell.get("time") if cell else None
        if not isinstance(km, (int, float)) or not isinstance(s, (int, float)) or isinstance(km, bool) or isinstance(s, bool):
            out.append(c)
        else:
            out.append(c.with_detour(2 * km * 1000, 2 * s))
    return out


def matrix_fetch(http, base_url, cands, track):
    """Asks the map server for the ways to [cands] (at most MATRIX_MAX)."""
    ask = list(cands)[:MATRIX_MAX]
    return matrix_apply(ask, http(base_url + "/sources_to_targets", matrix_request(ask, track), MATRIX_TIMEOUT_S))


def networks_on(points, chargers, rules):
    """The networks with stations by the route [points], most of them first: [{"id", "name", "stations"}] -
    which operators are worth being favourites on this way. [chargers]: (place, metres, least kW) -> chargers."""
    found = {}
    since = rules.search_m
    for i, p in enumerate(points):
        if i:
            since += distance_m(points[i - 1], p)
        if since < rules.search_m and i < len(points) - 1:
            continue
        since = 0.0
        for c in chargers(p, rules.search_m, rules.min_kw):
            if c.network is not None:
                at = found.setdefault(c.network, [])
                if all(distance_m(c.at, x) > STATION_M for x in at):
                    at.append(c.at)
    return sorted(({"id": k, "name": network_name(k), "stations": len(v)} for k, v in found.items()),
                  key=lambda n: (-n["stations"], n["name"].casefold()))


def stations_on(points, chargers, rules):
    """Every station within SHOWN_M of the route [points] for the map (L-038: "Stationen ohne Stern soll er mit
    kleineren grauen Punkten anzeigen"), whoever runs it: its strongest charger with all of its points, and
    how far off the route it lies. [chargers]: (place, metres, least kW) -> chargers."""
    step = SHOWN_M / 2
    seen = {}
    since = step
    for i, p in enumerate(points):
        if i:
            since += distance_m(points[i - 1], p)
        if since < step and i < len(points) - 1:
            continue
        since = 0.0
        for c in chargers(p, SHOWN_M, rules.min_kw):
            seen[id(c)] = c
    sites = {}
    for c in sorted(seen.values(), key=lambda c: (-c.kw, -c.points, c.at)):
        of = sites.setdefault(c.network or c.operator.casefold(), [])
        site = next((x for x in of if distance_m(x[0].at, c.at) <= STATION_M), None)
        if site is None:
            of.append([c, c.points])
        else:
            site[1] += c.points
    return [{"name": display_name(c), "network": c.network, "kw": c.kw, "points": n, "lat": c.at[0], "lon": c.at[1],
             "off_m": round(nearest(points, c.at)[1])} for of in sites.values() for c, n in of]
