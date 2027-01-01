"""The speed worth driving, stop to stop (Mate's ChargeSpeed: "Das lohnt sich, wenn du mit
120 bis nach Potsdam fährst, dann bist du schneller am Ziel, als wenn du mit 150 bis nach
Beelitz fährst … von Stopp zu Stopp"; "auf der Autobahn nicht unter 120 km/h, nur wenn
ich den Ladestopp vielleicht nicht erreiche: dann lieber 110 oder 100, abgestuft").

The trip is planned once for each of SPEEDS on the open stretches (where there is no
limit or one above it), each with its own charging stops; the quickest to the
destination wins, of nearly equals the slower. Then, the stops kept, each stretch from
stop to stop gets its own speed - a short charge after it may call for a slower one
before it, a long one or the destination near for a quicker one.

Also the speed the plan counts with along a route without advice (Mate's NaviPace): the
limit of the map where there is one, the driver's own speed on open motorway without a
limit, 80 at most through road works, the route's own speed elsewhere.
"""

from . import chain as charge_chain
from . import energy
from .chargers import distance_m
from .limits import UNLIMITED

# the speeds weighed on open stretches, km/h: never below 120 on the motorway when planning
SPEEDS = (120, 130, 140, 150, 160)
# down to these, one at a time, only when the next stop is in doubt on the way
SAFE = (110, 100)
# stretches the route takes at this or more are open ones (motorways, fast roads); slower ones stay as they are
OPEN_KMH = 90.0
# of speeds this close in time at the destination, the slower is recommended
TIE_MIN = 2.0
# on the way, slower than planned only when the next stop's level on arrival falls below this
STEP_AT_PERCENT = 5.0
# a recommendation only where the open stretches a speed changes are this long at least
MIN_OPEN_KM = 20.0
SAME_M = 150.0
# road works are driven at this at most (the usual limit there)
WORKS_KMH = 80.0


def speed_at(v, base, limit):
    """The speed at a place: [v] on an open stretch where [limit] allows it, else the route's own ([base])."""
    if base < OPEN_KMH:
        return base
    if limit == UNLIMITED:
        return float(v)
    if limit is None or limit == 0:
        return min(float(v), base)
    return min(float(v), float(limit))


def _stretch(ends_m, m, last):
    """The stretch [m] metres along lies on: the first that ends at or after it, else the last."""
    k = last
    for i, e in enumerate(ends_m):
        if m <= e:
            k = i
            break
    return min(max(k, 0), last)


def legs(kmh, ends_m, limit_at):
    """The speed function for a track: stretch k (up to ends_m[k] metres along, the last to the end) at
    kmh[k], the limits from [limit_at]."""
    kmh = list(kmh)
    ends_m = list(ends_m)
    last = len(kmh) - 1

    def at(m, p, base):
        k = _stretch(ends_m, m, last)
        return base if base < OPEN_KMH else speed_at(kmh[k], base, limit_at(p))
    return at


class Style:
    """How the trip is to be driven (Mate's TravelSpeed: "schnell, effizient und optimal sollte sich auf die
    Ladepausengestaltung beziehen … optimal: du kommst am schnellsten an, schnell: kürzere Ladestopps, das
    andere: längere Ladestopps"): the speeds weighed per stretch, how close in time the slower one wins, and
    what it makes of the charging rules."""
    __slots__ = ("speeds", "tie_min", "penalty_min", "short_up_to")

    def __init__(self, speeds=SPEEDS, tie_min=TIE_MIN, penalty_min=0.0, short_up_to=None):
        self.speeds = tuple(speeds)
        self.tie_min = tie_min
        self.penalty_min = penalty_min
        self.short_up_to = short_up_to

    def shape(self, rules):
        if self.penalty_min:
            rules = rules.copy(stop_penalty_minutes=self.penalty_min)
        if self.short_up_to is not None:
            rules = rules.copy(charge_up_to=min(rules.charge_up_to, max(self.short_up_to, rules.at_charger + 30.0)))
        return rules


STYLES = {
    # few, longer stops and a moderate speed where the road allows more
    "efficient": Style(speeds=(120,), tie_min=0.0, penalty_min=15.0),
    # the quickest arrival in all
    "optimal": Style(),
    # short stops, charged only in the quick part of the curve
    "fast": Style(short_up_to=65.0),
}


def style_of(name, kmh=None):
    """The style called [name]; with a speed of the driver's own [kmh]: that one, with the optimal rules."""
    if kmh:
        return Style(speeds=(int(kmh),), tie_min=0.0)
    return STYLES.get(name) or STYLES["optimal"]


class Option:
    """One speed weighed for the whole trip: the plan with it."""
    __slots__ = ("kmh", "plan")

    def __init__(self, kmh, plan):
        self.kmh = kmh
        self.plan = plan

    @property
    def total_minutes(self):
        return self.plan.trip_minutes

    @property
    def stops(self):
        return len(self.plan.links)


class Advice:
    """What is recommended: a speed per stretch from stop to stop (kmh, ends_m), the plan with it, the speeds
    weighed. [chosen]: the driver's own speed, not a recommendation."""

    def __init__(self, kmh, ends_m, plan, uniform, chosen=False):
        self.kmh = list(kmh)
        self.ends_m = list(ends_m)
        self.plan = plan
        self.uniform = list(uniform)
        self.chosen = chosen

    def at(self, m):
        """The speed of the stretch [m] metres along."""
        return self.kmh[_stretch(self.ends_m, m, len(self.kmh) - 1)]

    @property
    def faster(self):
        """The quickest plan at one speed above the first stretch's, to show what driving faster would bring."""
        quicker = [o for o in self.uniform if o.kmh > self.kmh[0]]
        return min(quicker, key=lambda o: o.total_minutes) if quicker else None

    def along(self, stops_m, total_m):
        """The same advice on the route as finally planned: the stretches ending at its stops [stops_m] and
        at [total_m]. The same number of stops: the speeds as they are; else each stretch takes the speed of
        the one its end fell in before."""
        ends = list(stops_m) + [total_m]
        k = self.kmh if len(ends) == len(self.kmh) else [self.at(e - 1.0) for e in ends]
        return Advice(k, ends, self.plan, self.uniform, self.chosen)

    def describe(self):
        return ("per stretch " + "/".join(str(v) for v in self.kmh) +
                " km/h, %.0f min with %d stop(s); weighed: " % (self.plan.trip_minutes, len(self.plan.links)) +
                ", ".join("%d km/h %.0f min (%d stop(s))" % (o.kmh, o.total_minutes, o.stops) for o in self.uniform))


class Legs:
    """The speeds as kept while driving: the stretch ending at each charger, known by its place, and the
    last one to the destination."""

    def __init__(self, to_charger, to_end):
        self.to_charger = list(to_charger)
        self.to_end = to_end

    def before(self, charger):
        """The speed of the stretch ending at [charger] (a place; None: the destination); a charger the plan
        did not have: the slowest."""
        if charger is None:
            return self.to_end
        hit = next((v for p, v in self.to_charger if distance_m(p, charger) < SAME_M), None)
        if hit is not None:
            return hit
        return min([v for _, v in self.to_charger] + [self.to_end])

    def of(self, stops):
        """The speeds of the stretches ending at [stops] (in order) and at the destination."""
        return [self.before(s.charger.at) for s in stops] + [self.to_end]

    def describe(self):
        return "/".join(str(v) for v in [v for _, v in self.to_charger] + [self.to_end]) + " km/h"

    @staticmethod
    def of_advice(a, stops):
        k = a.along([s.at_m for s in stops], a.ends_m[-1] if a.ends_m else 0.0).kmh
        return Legs([(s.charger.at, k[i]) for i, s in enumerate(stops)], k[-1])


def advise(track_at, limit_for, plan, solve, speeds=SPEEDS, tie_min=TIE_MIN):
    """The advice for a route: [track_at] its track with a speed function (None: its own speeds), [plan]
    the charging plan on a track, [solve] the plan on a track over the given chargers only (the stops
    kept). None where it is not worth a word: too little open road, or no plan reaching the destination.
    [speeds]: those weighed; one only - the driver's own, planned with as it is. [tie_min]: of speeds this
    close in time at the destination, the slower."""
    # a fresh look-up of the limits for each track made (a walker goes along the line once)
    current = [None]

    def limit_at(p):
        f = current[0]
        return f(p) if f is not None else None

    def fresh():
        current[0] = limit_for()
    own = track_at(None)
    if not own.metres:
        return None
    total = own.metres[-1]
    # a faster speed counts only where it changes the trip against the slowest (a limit of 120 everywhere: none does)
    fresh()
    slowest = track_at(legs([speeds[0]], [total], limit_at))
    if len(speeds) == 1:
        r = plan(slowest)
        ends = [lk.cand.along_m for lk in r.links] + [total]
        return Advice([speeds[0]] * len(ends), ends, r, [Option(speeds[0], r)], chosen=True)
    uniform = []
    for v in speeds:
        if v == speeds[0]:
            t = slowest
        else:
            fresh()
            t = track_at(legs([v], [total], limit_at))
            if _changed_km(slowest, t) < MIN_OPEN_KM:
                continue
        r = plan(t)
        if r.short_percent <= charge_chain.SHORT_OK:
            uniform.append(Option(v, r))
    if len(uniform) < 2:
        return None
    quickest = min(o.total_minutes for o in uniform)
    near = [o for o in uniform if o.total_minutes <= quickest + tie_min]
    if not near:
        return None
    first = min(near, key=lambda o: o.kmh)
    # each stretch on its own, the stops kept
    ends = [lk.cand.along_m for lk in first.plan.links] + [total]
    chargers = [lk.cand.charger for lk in first.plan.links]
    kmh, best = per_stretch(track_at, limit_for, lambda t: solve(t, chargers), ends, [first.kmh] * len(ends), first.plan,
                            speeds=speeds, tie_min=tie_min)
    return Advice(kmh, ends, best, uniform)


def per_stretch(track_at, limit_for, solve, ends_m, kmh, start=None, from_=0, speeds=SPEEDS, tie_min=TIE_MIN):
    """Each stretch from stop to stop on its own, the stops kept: one pass over the stretches ending at
    [ends_m] (from [from_] on; those before stay), each speed tried with the others held; the quicker by
    more than the tie, or as quick and slower, kept. [kmh] the speeds to start from, [start] the plan with
    them (None: worked out here)."""
    current = [None]

    def limit_at(p):
        f = current[0]
        return f(p) if f is not None else None

    def run(k):
        current[0] = limit_for()
        return solve(track_at(legs(k, ends_m, limit_at)))
    out = list(kmh)
    best = start if start is not None else run(out)
    for k in range(from_, len(out)):
        for v in speeds:
            if v == out[k]:
                continue
            trial = list(out)
            trial[k] = v
            r = run(trial)
            if r.short_percent > charge_chain.SHORT_OK:
                continue
            if r.trip_minutes < best.trip_minutes - tie_min or (r.trip_minutes <= best.trip_minutes + 0.1 and v < out[k]):
                out[k] = v
                best = r
    return out, best


def step_down(current, least, arrive_at):
    """On the way, Tesla's way: the next stop's level on arrival at the stretch's speed ([arrive_at] for a
    speed) below [least] - one step slower, 110 and then 100, as long as that brings it back; None: no
    need, or none that helps."""
    if arrive_at(current) >= least:
        return None
    for v in [s for s in SAFE if s < current]:
        if arrive_at(v) >= least:
            return v
    return SAFE[-1] if SAFE[-1] < current else None


def energy_ratio(from_kmh, to_kmh, car):
    """The share of energy per km at [to_kmh] against [from_kmh] km/h on the open road, by the car's model."""
    return (energy.trip_w(float(to_kmh), car) / to_kmh) / (energy.trip_w(float(from_kmh), car) / from_kmh)


def _changed_km(own, t):
    """Kilometres where [t]'s speed differs from [own]'s (the open road a speed applies to)."""
    if own.size != t.size or own.size < 2:
        return 0.0
    km = 0.0
    om, os_, ts = own.metres, own.seconds, t.seconds
    for i in range(1, own.size):
        dm = om[i] - om[i - 1]
        a = os_[i] - os_[i - 1]
        b = ts[i] - ts[i - 1]
        if dm > 0 and abs(a - b) > 0.02 * a:
            km += dm / 1000
    return km


# --- the speed the plan counts with without advice (Mate's NaviPace)

def pace_speed_at(base, limit, cruise, works):
    """The speed at a place: [base] the route's, [limit] the map's there (UNLIMITED, None unknown),
    [cruise] the driver's, [works] inside road works."""
    if base < OPEN_KMH:
        v = base
    elif limit == UNLIMITED:
        v = cruise if cruise is not None else base
    elif limit is None or limit == 0:
        v = base
    else:
        v = min(float(limit), cruise) if cruise is not None else float(limit)
    return min(v, WORKS_KMH) if works else v


def pace_along(limit_at, cruise, works_m=()):
    """The speed function for a track: the limits looked up by place ([limit_at], a limits walker or None),
    the works as stretches in metres along the route ([works_m])."""
    works_m = list(works_m)

    def at(m, p, base):
        lim = limit_at(p) if limit_at is not None else None
        return pace_speed_at(base, lim, cruise, any(a <= m <= b for a, b in works_m))
    return at
