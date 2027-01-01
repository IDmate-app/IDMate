"""Charging stops for a route (Mate's ChargePlanner: "laderouten planung … von google
abgucken, aber clean code"). The rules are what Google Maps visibly does, our own code:

- the battery is followed along the route with the car's energy model; below
  Rules.at_destination on arrival the route needs stops;
- a stop is a fast charger close to the route, reached with at least Rules.at_charger;
  the chain of stops is the one of least time from driving, the way to the chargers,
  stopping and charging (chain.py);
- it charges only what is needed for the rest of the way (plus the reserve), at most
  Rules.charge_up_to - above it the car charges slowly and the next stop is quicker;
- charging time from the car's charging curve, limited by the charger.

Pure arithmetic: the route comes in as a Track, the chargers from a lookup; replanning
the route over the stops is routing.py's (Valhalla), which then asks for the times on
the new route.
"""

import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace

from . import energy
from . import track as energy_track
from .chargers import distance_m
from .nearest import nearest

FULL = 100.0
MARGIN = 3.0          # % on top of the destination's reserve: the model is an estimate
SAMPLE_M = 1_000.0
BEFORE_M = 25_000.0
AFTER_M = 10_000.0
# minutes a charging stop takes beyond the charging itself ("Bis sich die Ladung aufgebaut hat, dauert es
# meistens schon eine Minute … Das Einparken, Anhalten, Anstecken … 2 Minuten draufrechnen")
STOP_EXTRA_MINUTES = 3.0


def _no_rating(c):
    return 0


def _no_buffer(km):
    return 0.0


@dataclass(frozen=True)
class Rules:
    """The driver's charging rules (Mate's phone app defaults)."""
    at_charger: float = 10.0
    at_destination: float = 10.0
    charge_up_to: float = 80.0
    min_kw: int = 100
    search_m: float = 2_000.0
    preferred: frozenset = frozenset()
    only: bool = False
    # the driver's rating of a charger (0 none, 1-5), for choosing among those allowed
    rating: object = field(default=_no_rating, compare=False)
    # percent on top of the least levels for a stop this many km ahead
    buffer: object = field(default=_no_buffer, compare=False)
    # a stop that charges charges at least this long (0: as short as it needs)
    min_minutes: float = 0.0
    # minutes a stop takes beyond the charging (parking, plugging in, the power coming up)
    stop_extra_minutes: float = STOP_EXTRA_MINUTES
    # each stop counts this much more than its time (fewer, longer stops: the efficient style)
    stop_penalty_minutes: float = 0.0

    @property
    def strict(self):
        """Strictly the chosen networks."""
        return self.only and bool(self.preferred)

    def outside(self, c):
        """A charger outside the chosen networks, when there are some."""
        return bool(self.preferred) and (c.network is None or c.network not in self.preferred)

    def copy(self, **changes):
        return replace(self, **changes)


def rules_from_dict(d):
    """Rules from the planner's JSON form: at_charger, at_destination, charge_up_to, min_kw, search_m,
    preferred [network ids], only, min_minutes, stop_extra_min."""
    if d is None:
        return Rules()
    if isinstance(d, Rules):
        return d
    r = Rules()
    kw = {}
    for key, conv in (("at_charger", float), ("at_destination", float), ("charge_up_to", float), ("min_kw", int),
                      ("search_m", float), ("min_minutes", float)):
        if d.get(key) not in (None, ""):
            kw[key] = conv(d[key])
    if d.get("stop_extra_min") not in (None, ""):
        kw["stop_extra_minutes"] = float(d["stop_extra_min"])
    if d.get("preferred"):
        kw["preferred"] = frozenset(str(x).lower() for x in d["preferred"])
    if "only" in d:
        kw["only"] = bool(d["only"])
    return replace(r, **kw)


class Stop:
    """A charging stop. [over_limit]: charged above the driver's highest level, because nothing else
    reaches on from there."""
    __slots__ = ("charger", "at_m", "arrive_percent", "leave_percent", "charge_minutes", "over_limit", "extra_minutes")

    def __init__(self, charger, at_m, arrive_percent, leave_percent, charge_minutes, over_limit=False,
                 extra_minutes=STOP_EXTRA_MINUTES):
        self.charger = charger
        self.at_m = at_m
        self.arrive_percent = arrive_percent
        self.leave_percent = leave_percent
        self.charge_minutes = charge_minutes
        self.over_limit = over_limit
        self.extra_minutes = extra_minutes

    @property
    def stay_minutes(self):
        """The time the stop takes: the charging and what goes with it, for arrival times."""
        return self.charge_minutes + self.extra_minutes


class Plan:
    __slots__ = ("stops", "arrive_percent")

    def __init__(self, stops, arrive_percent):
        self.stops = stops
        self.arrive_percent = arrive_percent

    @property
    def charge_minutes(self):
        return sum(s.charge_minutes for s in self.stops)

    @property
    def stay_minutes(self):
        """The time all stops take, for the arrival time."""
        return sum(s.stay_minutes for s in self.stops)


def replay(track, car, start_percent, stops, rules=Rules(), above=frozenset()):
    """The times at [stops] once the route goes over them: each charger at its nearest point of the
    new track, charged to what the rest needs."""
    def pct(wh):
        return wh / car.capacity_wh * 100.0
    # each stop's place on the new track, in order
    at = []
    frm = 0
    for c in stops:
        frm = nearest(track.points, c.at, frm, track.size - 1)[0]
        at.append(frm)
    level = start_percent
    from_i = 0
    out = []
    for k, c in enumerate(stops):
        i = at[k]
        arrive = level - pct(track.wh[i] - track.wh[from_i])
        # a stop the plan had to charge above the highest level may do so on the new route too
        cap = FULL if c in above else rules.charge_up_to
        leave = min(cap, max(arrive, pct(track.wh[-1] - track.wh[i]) + rules.at_destination + MARGIN))
        # enough at least for the next stop with its reserve - a stop moved earlier left the next one at 8 %
        # (16.11.2026); more than the highest level only then, marked as over it
        if k + 1 < len(at):
            j = at[k + 1]
            need_next = pct(track.wh[j] - track.wh[i]) + rules.at_charger + MARGIN
            if leave < need_next:
                leave = min(FULL, need_next)
        leave = long_enough(leave, rules, lambda x, a=arrive, kw=c.kw: charge_minutes(a, x, kw, car))
        out.append(Stop(c, track.metres[i], arrive, leave, charge_minutes(arrive, leave, c.kw, car),
                        leave > rules.charge_up_to + 0.5, rules.stop_extra_minutes))
        level = leave
        from_i = i
    return Plan(out, level - pct(track.wh[-1] - track.wh[from_i]))


class Alternative:
    """Another charger for a stop: which, and how far before (negative) or after it lies along the route."""
    __slots__ = ("charger", "shift_m")

    def __init__(self, charger, shift_m):
        self.charger = charger
        self.shift_m = shift_m


def alternatives(track, stop, planned, chargers, rules=Rules(), max_=3):
    """Other chargers for [stop] on [track] (as ABRP offers them): strong ones near the route from
    BEFORE_M before to AFTER_M after it, not the stop itself nor another planned one; preferred networks
    first, then the strongest, then the nearest to the stop; at most [max_]."""
    found = {}
    last_m = -1e9
    for i in range(track.size):
        m = track.metres[i]
        if m < stop.at_m - BEFORE_M or m > stop.at_m + AFTER_M or m - last_m < SAMPLE_M:
            continue
        last_m = m
        for c in chargers(track.points[i], rules.search_m, rules.min_kw):
            if any(distance_m(p.at, c.at) < 150 for p in planned) or c in found:
                continue
            found[c] = m - stop.at_m
    # only the chosen networks offered - none of them near: no other (16.11.2026: Shell and Pfalzwerke were
    # offered with only Tesla and IONITY chosen)
    entries = [(c, s) for c, s in found.items() if not (rules.strict and rules.outside(c))]
    entries.sort(key=lambda e: (-(e[0].network is not None and e[0].network in rules.preferred), -e[0].kw, abs(e[1])))
    seen = set()
    out = []
    for c, s in entries:
        key = "%.3f,%.3f" % (c.at[0], c.at[1])
        if key in seen:
            continue
        seen.add(key)
        out.append(Alternative(c, s))
        if len(out) >= max_:
            break
    return out


def long_enough(leave, rules, minutes):
    """The level to leave with so that the stop charges at least Rules.min_minutes ("Q50 ja, Option in den
    Einstellungen"): a stop of 1 min costs the way there and plugging in all the same, so it charges on,
    in 1 % steps, up to the highest level - never above it for this, and never less than [leave].
    [minutes] gives the charging time up to a level."""
    if rules.min_minutes <= 0.0 or leave >= rules.charge_up_to or minutes(leave) >= rules.min_minutes:
        return leave
    lv = leave
    while lv < rules.charge_up_to and minutes(lv) < rules.min_minutes:
        lv = min(rules.charge_up_to, lv + 1.0)
    return lv


def charge_minutes(from_percent, to_percent, charger_kw, car):
    """Minutes from [from_percent] to [to_percent] in 1 % steps at the lower of the charger and the car's curve."""
    p = from_percent
    hours = 0.0
    step_wh = car.capacity_wh / 100.0
    while p < to_percent:
        w = max(min(charger_kw * 1000.0, energy.dc_curve_w(p / 100.0 * car.capacity_wh, car)), 1_000.0)
        hours += step_wh * min(1.0, to_percent - p) / w
        p += 1.0
    return hours * 60.0


# what is worked out once per route geometry: the distances between its points, the speed of the
# step each piece belongs to, the ferry flags, the heights at its points
_geo = OrderedDict()
_geo_lock = threading.Lock()
_GEO_KEEP = 16


def _geometry(route):
    with _geo_lock:
        g = _geo.get(id(route))
        if g is not None and g["route"] is route:
            _geo.move_to_end(id(route))
            return g
    pts = route["points"]
    n = len(pts)
    dists = [0.0] * n
    for i in range(1, n):
        dists[i] = distance_m(pts[i - 1], pts[i])
    kmh = [0.0] * n
    ferry = None
    given = route.get("kmh")
    steps = route.get("steps") or []
    if given is not None:
        for i in range(1, n):
            kmh[i] = float(given[i])
    elif steps:
        # the steps' ends along the route, for each piece's speed
        ends = []
        a = 0.0
        for st in steps:
            a += st["distance_m"]
            ends.append(a)
        flags = [bool(st.get("ferry")) for st in steps]
        if any(flags):
            ferry = [False] * n
        k = 0
        m = 0.0
        last = len(steps) - 1
        for i in range(1, n):
            m += dists[i]
            while k < last and m > ends[k]:
                k += 1
            st = steps[k]
            dur = st["duration_s"]
            kmh[i] = min(200.0, max(5.0, st["distance_m"] / dur * 3.6)) if dur > 0 else 50.0
            if ferry is not None:
                ferry[i] = flags[k]
    else:
        for i in range(1, n):
            kmh[i] = 50.0
    g = {"route": route, "dists": dists, "kmh": kmh, "ferry": ferry, "heights": {}, "bearings": None}
    with _geo_lock:
        _geo[id(route)] = g
        while len(_geo) > _GEO_KEEP:
            _geo.popitem(last=False)
    return g


def track(route, car, rain_kwh100=None, heights=None, weather=None, speed=None):
    """The track of a route ({"points": [(lat, lon)], "steps": [{"distance_m", "duration_s", "ferry"?}]},
    or "kmh" one per point): each piece at the speed of the step it belongs to, its energy from track.py
    (climb from [heights], temperature, wind and rain from [weather] where and when the car gets there).
    [rain_kwh100]: IDmate's learned extra for rain at a place reached so many seconds from now; without
    it the forecast's rain counts. [speed]: the speed driven at a point instead of the route's
    (metres along, its place, the route's speed there)."""
    g = _geometry(route)
    pts = route["points"]
    base = g["kmh"]
    if speed is not None:
        kmh = [0.0] * len(pts)
        dists = g["dists"]
        m = 0.0
        for i in range(1, len(pts)):
            m += dists[i]
            kmh[i] = speed(m, pts[i], base[i])
    else:
        kmh = base
    heights_at = None
    if heights is not None:
        key = id(heights)
        got = g["heights"].get(key)
        if got is None or got[0] is not heights:
            h_at = heights.at if hasattr(heights, "at") else heights
            got = (heights, [h_at(p) for p in pts])
            g["heights"][key] = got
        heights_at = got[1]
    bearings = None
    if weather is not None:
        bearings = g["bearings"]
        if bearings is None:
            bearings = g["bearings"] = [0.0] + [energy_track.bearing(pts[i - 1], pts[i]) for i in range(1, len(pts))]
    return energy_track.track(pts, kmh, car, heights=None, weather=weather, learned_rain=rain_kwh100,
                              ferry=g["ferry"], dists=g["dists"], heights_at=heights_at, bearings=bearings)


def in_order(line, points):
    """The waypoints in the order they lie along [line] (the charging stops were put after the driver's
    own stops, and Valhalla visits them in the order given): each at the point of the line nearest to it."""
    if len(line) < 2 or len(points) < 2:
        return list(points)
    cum = [0.0] * len(line)
    for i in range(1, len(line)):
        cum[i] = cum[i - 1] + distance_m(line[i - 1], line[i])

    return sorted(points, key=lambda p: cum[nearest(line, p)[0]])
