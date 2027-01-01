"""Trips with charging stops, planned on the server the way Mate Navi plans them in the car
(a port of its planner): the route over the map server (Valhalla), the car's energy model,
the heights, the weather on the way and the speed limits, the chain of charging stops by
dynamic programming, the route over the chosen chargers and the speed worth driving per
stretch.

    choose(start, dest, valhalla_url=...) -> [(kind, route), ...]      the routes to choose from
    plan_trip(start, dest, soc_percent=..., car={...}, valhalla_url=..., base=route) -> dict

Every outbound request goes through [http] (url, body or None, timeout) -> text, so the
server can route it through a proxy and tests can answer it.
"""

import bisect
import math
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as _Timeout

from . import chain, choices, corridor, direction, energy, heights, limits, planner, speed, valhalla, weather
from .chargers import ChargerIndex, default_index, display_name, distance_m
from .nearest import nearest
from .routing import ChargeRouting, log_line

__all__ = ["choose", "plan_trip", "plan_trip_configured", "thin", "clear_caches", "ChargerIndex"]

# a stop of the driver's at most this far from a charger is a charging stop there
OWN_CHARGER_M = 120.0
# a charging stop taken out takes the others of its operator this close with it (one site, several entries)
SAME_SITE_M = 300.0
# the waits for what the plan is made with (a slow answer is not waited for: planned without it)
HEIGHTS_WAIT_S = 12.0
WEATHER_WAIT_S = 8.0
LIMITS_WAIT_S = 6.0
# the most points of the route line in the answer
MAX_LINE_POINTS = 4000
# the longest note (the candidates of a long trip)
MAX_NOTE = 4000


def clear_caches():
    """Forget the heights and the weather kept from the last plans."""
    heights.clear()
    weather.clear()


def _place(p):
    return (float(p[0]), float(p[1]))


def _time_at(route, at_m):
    """Seconds along [route] by its steps (Valhalla's times) at [at_m] metres."""
    steps = route.get("steps") or []
    m = s = 0.0
    for st in steps:
        d, t = st["distance_m"], st["duration_s"]
        if m + d >= at_m:
            return s + (t * (at_m - m) / d if d > 0 else 0.0)
        m += d
        s += t
    if not steps and route.get("distance_m"):
        return route["duration_s"] * min(1.0, at_m / route["distance_m"])
    return s


class Pace:
    """When the trip is where: the map server's times with the difference the speeds planned with make (Mate's
    PreviewDrive) - at 110 it takes longer than the road's own 130, not only less energy."""

    def __init__(self, route, track, plain):
        self.route = route
        self.metres = track.metres if track is not None else []
        same = track is not None and plain is not None and track.seconds and len(track.seconds) == len(plain.seconds or ())
        self.extra = [a - b for a, b in zip(track.seconds, plain.seconds)] if same else []

    def at(self, m):
        s = _time_at(self.route, m)
        if self.extra:
            s += self.extra[min(len(self.extra) - 1, bisect.bisect_left(self.metres, m))]
        return max(0.0, s)

    @property
    def whole_s(self):
        return max(0.0, self.route["duration_s"] + (self.extra[-1] if self.extra else 0.0))


def thin(points, most=MAX_LINE_POINTS):
    """The line with at most [most] points, about evenly spaced along it, first and last kept."""
    n = len(points)
    if n <= most:
        return [[p[0], p[1]] for p in points]
    total = sum(distance_m(a, b) for a, b in zip(points, points[1:]))
    gap = total / (most - 2) if most > 2 else total
    out = [points[0]]
    since = 0.0
    for i in range(1, n - 1):
        since += distance_m(points[i - 1], points[i])
        if since >= gap:
            out.append(points[i])
            since = 0.0
    out.append(points[-1])
    if len(out) > most:
        k = math.ceil((len(out) - 1) / (most - 1))
        out = out[:-1:k] + [out[-1]]
    return [[p[0], p[1]] for p in out]


def _r(x, digits=2):
    if x is None or isinstance(x, bool):
        return x
    if math.isnan(x) or math.isinf(x):
        return None
    return round(x, digits)


def _option(o):
    return {"kmh": o.kmh, "trip_min": _r(o.total_minutes, 1), "stops": o.stops} if o is not None else None


def choose(start, dest, *, via=(), avoid=(), valhalla_url, http=None, language=None, notes=None):
    """The routes to choose from (choices.py) as (kind, route), the best first; each can be planned with
    plan_trip(base=route, kind=kind)."""
    return choices.ask(valhalla.check_url(valhalla_url), _place(start), _place(dest), [_place(p) for p in via], avoid,
                       http=http or valhalla.default_http, language=language, notes=notes)


def _stop(s, c, planned, own, taken, rules, track, near):
    """What the page says about the charger of a stop: whose it is, and the others for it."""
    return {"own": c in own, "taken": c in taken, "outside": rules.strict and rules.outside(c),
            "others": [{"name": display_name(a.charger), "operator": a.charger.operator, "network": a.charger.network,
                        "kw": a.charger.kw, "points": a.charger.points, "lat": a.charger.at[0], "lon": a.charger.at[1],
                        "shift_m": _r(a.shift_m, 0)}
                       for a in planner.alternatives(track, s, planned, near, rules)] if track is not None else []}


def _via_rows(via, pace, track, plan, car, soc):
    """The driver's own stops on the route as planned: how far, when (without the stops' time) and with what level."""
    out = []
    frm = 0
    for p in via:
        frm = nearest(track.points, p, frm, track.size - 1)[0]
        m = track.metres[frm]
        level, wh = soc, track.wh[0]
        for s in plan.stops:
            if s.at_m < m - 1.0:
                k = nearest(track.points, s.charger.at, 0, track.size - 1)[0]
                level, wh = s.leave_percent, track.wh[k]
        at_stop = next((i for i, s in enumerate(plan.stops) if distance_m(s.charger.at, p) <= OWN_CHARGER_M), None)
        stayed = sum(s.stay_minutes for s in plan.stops if s.at_m < m - 1.0)
        out.append({"lat": p[0], "lon": p[1], "at_m": _r(m, 0), "pct": _r(level - (track.wh[frm] - wh) / car.capacity_wh * 100.0),
                    "eta_s": _r(pace.at(m) + stayed * 60, 0), "stop": at_stop})
    return out


def plan_trip(start, dest, *, soc_percent, car, rules=None, via=(), kind="fast", valhalla_url,
              use_weather=True, use_heights=True, use_limits=True, speed_advice=True, http=None, now=None,
              index=None, language=None, base=None, avoid=(), style="optimal", speed_kmh=None, take=(), skip=()):
    """A trip from [start] to [dest] (over [via], the driver's own stops) with its charging stops.

    [car]: capacity_wh, consumption_kwh100 (optional), outside_c, gtx, curve [[kmh, kwh100], ...]
    (optional), recent_factor. [rules]: at_charger, at_destination, charge_up_to (percent), min_kw,
    search_m, preferred [network ids], only, min_minutes, stop_extra_min. [kind]: "fast", "eco", "best",
    "short" or "alt" (one of choose()'s alternatives). [base]: the route chosen - planned on, and kept to
    over the charging stops. [avoid]: keys of valhalla.AVOID. [style]: of speed.STYLES, or the driver's own
    speed [speed_kmh]. [take]: places of chargers to stop at, [skip]: of chargers not to. [now]: epoch
    seconds the trip starts at (the weather's hours), default now. [index]: the chargers (default: the
    shipped list). [http]: (url, body or None, timeout) -> text for every request.

    The flow of Mate's plan: the base route; its heights, weather and speed limits (each optional, a
    failure noted and planned without it); the speed advice where the limits are known; the chain of
    stops on the base route; the route over the chosen chargers; the final plan with the advised speeds.
    """
    url = valhalla.check_url(valhalla_url)
    http = http or valhalla.default_http
    if isinstance(car, energy.Car):
        the_car = car.copy(soc_percent=float(soc_percent))
    else:
        the_car = energy.car_from_dict(car, soc_percent)
    driving = speed.style_of(style, speed_kmh)
    the_rules = driving.shape(planner.rules_from_dict(rules))
    idx = index if index is not None else default_index()
    start = _place(start)
    dest = _place(dest)
    via = [_place(p) for p in via]
    given = None if now is None else (now.timestamp() if hasattr(now, "timestamp") else float(now))
    t_set = time.time()

    def now_ms():
        # the clock runs on from the time given while the plan is made
        return int(((given if given is not None else t_set) + (time.time() - t_set)) * 1000)
    notes = []
    t0 = time.perf_counter()

    # chargers the driver chose: stops like the driver's own, without being shown as such
    taken = []
    for p in take:
        cs = idx.near(_place(p), OWN_CHARGER_M, 0)
        if cs:
            taken.append(min(cs, key=lambda c: distance_m(c.at, p)))
    left_out = [c for p in skip for c in idx.near(_place(p), OWN_CHARGER_M, 0)]

    # the road chosen, kept to over the stops
    like = base["points"] if base is not None else None

    def route_by(places, cps=()):
        """The route of this kind over [places], through points of the chosen road between them."""
        through = direction.anchors(like, places)
        if through:
            try:
                return valhalla.route(url, places, kind, cps, http=http, language=language, avoid=avoid, through=through)
            except Exception as e:
                notes.append("refused along the road chosen (%d point(s) to drive through): %s - asked without them" % (
                    len(through), str(e) or type(e).__name__))
        return valhalla.route(url, places, kind, cps, http=http, language=language, avoid=avoid)

    if base is None or taken:
        between = via + [c.at for c in taken]
        if taken and like is not None:
            between = planner.in_order(like, between)
        base = route_by([start] + between + [dest], {i + 1 for i, p in enumerate(between) if any(c.at == p for c in taken)})
    line = base["points"]
    if len(line) < 2:
        raise ValueError("the route has no line")

    # the heights, the weather and the speed limits side by side, each with a limit: without an answer in
    # time the plan goes on without it
    said = {"heights": [], "weather": [], "limits": []}
    ex = ThreadPoolExecutor(max_workers=3)
    jobs = {}
    if use_heights:
        jobs["heights"] = ex.submit(heights.for_line, http, url, line, said["heights"].append)
    if use_weather:
        jobs["weather"] = ex.submit(weather.along, line, http, now_ms, said["weather"].append)
    if use_limits:
        jobs["limits"] = ex.submit(limits.load, http, url, line, base, said["limits"].append)
    ex.shutdown(wait=False)

    def wait(name, seconds):
        f = jobs.get(name)
        if f is None:
            return None, "off"
        try:
            return f.result(timeout=seconds), None
        except _Timeout:
            return None, "not in %.0f s" % seconds
        except Exception as e:
            return None, "failed: %s" % (str(e) or type(e).__name__)
    hts, why = wait("heights", HEIGHTS_WAIT_S)
    if why:
        notes.append("heights: " + why + (" - planned flat" if why != "off" else ""))
    else:
        # nothing said: kept from a plan before
        notes.append("heights: " + ("; ".join(said["heights"]) or (hts.describe() if hts is not None else "none - planned flat")))
    wth, why = wait("weather", WEATHER_WAIT_S)
    if why:
        notes.append("weather: " + why + (" - planned without it" if why != "off" else ""))
    elif said["weather"]:
        notes.extend(s if s.startswith("weather") else "weather: " + s for s in said["weather"])
    else:
        notes.append(wth.describe() if wth is not None else "weather: none - planned without it")
    lim, why = wait("limits", LIMITS_WAIT_S)
    if why:
        notes.append("limits: " + why)
    else:
        notes.append("limits: " + ("; ".join(said["limits"]) or "none") + ("" if lim is not None else " - the route's own speeds"))
    weather_note = wth.describe() if wth is not None else "no weather (planned as before)"
    notes.append("speeds: " + ("the map's limits along the route" if lim is not None else "the route's own (limits not known)"))

    # the charger lookups are the same for every track of the same line: asked once
    looked = {}

    def near(p, r, kw):
        k = (p, r, kw)
        got = looked.get(k)
        if got is None:
            got = looked[k] = [c for c in idx.near(p, r, kw) if not any(
                c.operator == x.operator and distance_m(c.at, x.at) <= SAME_SITE_M for x in left_out)]
        return got

    # a stop of the driver's at a charger is a charging stop - charged there, never left out
    own = []
    for p in via:
        cs = idx.near(p, OWN_CHARGER_M, 0)
        if cs:
            own.append(min(cs, key=lambda c: distance_m(c.at, p)))
    if own:
        notes.append("%d own stop(s) at a charger" % len(own))
    if taken:
        notes.append("%d charger(s) chosen" % len(taken))
    own += [c for c in taken if c not in own]

    # one speed for the trip holds without the limits too: no faster than the route's own there
    one_speed = len(driving.speeds) == 1

    def limit_for():
        return lim.walker() if lim is not None else (lambda p: None)

    # once the speeds are chosen, the plan counts with them (a fresh walker along the line for each track)
    advised = [None]

    def tr(r):
        a = advised[0]
        if a is not None:
            fn = speed.legs(a.kmh, a.ends_m, limit_for())
        elif lim is not None:
            fn = speed.pace_along(lim.walker(), None, ())
        else:
            fn = None                          # the route's own speeds
        return planner.track(r, the_car, heights=hts, weather=wth, speed=fn)

    soc = the_car.soc_percent
    if (lim is not None and speed_advice) or one_speed:
        t1 = time.perf_counter()
        try:
            advised[0] = speed.advise(
                track_at=lambda fn: planner.track(base, the_car, heights=hts, weather=wth, speed=fn),
                limit_for=limit_for,
                plan=lambda t: chain.plan(t, the_car, soc, near, the_rules, mandatory=own),
                solve=lambda t, ch: chain.solve(t, corridor.candidates(t, lambda p, r, kw: [], the_rules, 0, own,
                                                                       [c for c in ch if c not in own]),
                                                the_car, soc, the_rules),
                speeds=driving.speeds, tie_min=driving.tie_min)
        except Exception as e:
            notes.append("speed advice failed: %s" % (str(e) or type(e).__name__))
        notes.append("speed advice " + (advised[0].describe() if advised[0] is not None else
                                        "none (too little open road, or no plan at the speeds weighed)") +
                     " (%.0f ms)" % ((time.perf_counter() - t1) * 1000))

    def route_over(chargers):
        every = list(chargers) + taken
        order = planner.in_order(line, via + [c.at for c in every])
        wps = [start] + order + [dest]
        cps = {i for i in range(1, len(wps)) if any(distance_m(c.at, wps[i]) < 1.0 for c in every)}
        return route_by(wps, cps)

    routing = ChargeRouting(route_over, tr, matrix=lambda cands, track: corridor.matrix_fetch(http, url, cands, track))
    out = routing.plan(base, the_car, soc, near, the_rules, own, True)
    plan = out.plan
    r = out.route
    notes.append(log_line(kind, r["distance_m"] / 1000, soc, plan, out, the_rules, weather_note))
    if out.track is not None and out.track.parts is not None:
        notes.append("energy: %s" % out.track.parts)
    notes.extend(out.notes)
    if out.first.field:
        field = out.first.field
        notes.append("candidates: " + (field if len(field) <= MAX_NOTE else field[:MAX_NOTE] + " …"))
    if plan.arrive_percent < the_rules.at_destination - 0.5 and plan.stops:
        notes.append("falls short - charged up to %d %%, preferred: %s" % (
            the_rules.charge_up_to, ", ".join(sorted(the_rules.preferred)) or "none"))

    # the speeds on the route as planned over its chargers (each stretch ends at a stop of the plan)
    adv = advised[0].along([s.at_m for s in plan.stops], r["distance_m"]) if advised[0] is not None else None
    pace = Pace(r, out.track, planner.track(r, the_car) if adv is not None and out.track is not None else None)
    stops = []
    stayed = 0.0
    for i, s in enumerate(plan.stops):
        c = s.charger
        stops.append({"name": display_name(c), "operator": c.operator, "network": c.network, "kw": c.kw,
                      "points": c.points, "lat": c.at[0], "lon": c.at[1], "at_m": _r(s.at_m, 0),
                      "arrive_pct": _r(s.arrive_percent), "leave_pct": _r(s.leave_percent),
                      "charge_min": _r(s.charge_minutes, 1), "eta_s": _r(pace.at(s.at_m) + stayed * 60, 0),
                      "leg_kmh": adv.kmh[i] if adv is not None and i < len(adv.kmh) else None,
                      "over_limit": s.over_limit,
                      **_stop(s, c, [x.charger for x in plan.stops], own, taken, the_rules, out.track, near)})
        stayed += s.stay_minutes
    drive_min = pace.whole_s / 60.0
    result = {
        "route": {"points": thin(r["points"]), "distance_m": _r(r["distance_m"], 0), "duration_s": _r(r["duration_s"], 0),
                  "over_stops": out.over_stops},
        "stops": stops,
        "networks": corridor.networks_on(r["points"], idx.near, the_rules),
        "stations": corridor.stations_on(r["points"], idx.near, the_rules),
        "via": _via_rows(via, pace, out.track, plan, the_car, soc) if out.track is not None else [],
        "kwh": _r(out.track.wh[-1] / 1000.0, 1) if out.track is not None else None,
        "arrive_pct": _r(plan.arrive_percent),
        "drive_min": _r(drive_min, 1),
        "charge_min": _r(plan.charge_minutes, 1),
        "trip_min": _r(drive_min + plan.stay_minutes, 1),
        "model_drive_min": _r(out.track.seconds[-1] / 60.0, 1) if out.track is not None and out.track.seconds else None,
        "speed": None if adv is None else {
            "kmh": adv.kmh, "ends_m": [_r(e, 0) for e in adv.ends_m], "faster": _option(adv.faster),
            "weighed": [_option(o) for o in adv.uniform], "trip_min": _r(adv.plan.trip_minutes, 1), "chosen": adv.chosen},
        "notes": notes,
        "short_pct": _r(max(0.0, out.short_percent)),
        "requests": out.calls,
        "plan_s": _r(time.perf_counter() - t0, 2),
    }
    return result


def plan_trip_configured(start, dest, **kw):
    """plan_trip over the map server of the configuration (config.VALHALLA_URL)."""
    return plan_trip(start, dest, valhalla_url=valhalla.configured_url(), **kw)
