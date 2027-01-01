"""The weather on the way for the charging plan (Mate's ChargeWeather: "Gegen-/Rückenwind je
Abschnitt, Regen, Temperatur zur Ankunftszeit"): one request to Open-Meteo (no account) for
the hours ahead at a point every STEP_M of the route, rounded to 0.1 degree (about 10 km -
enough for the weather, and it says less about the way). Each piece of the route takes the
point nearest to it at the hour the car gets there. Without an answer the plan is made as
before and the notes say so.
"""

import copy
import json
import math
import threading
import time
from collections import OrderedDict

from .chargers import distance_m
from .track import Conditions

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
# a weather point every so many metres of the route
STEP_M = 40_000.0
MAX_POINTS = 20
FAR_M = 60_000.0
KEEP_MS = 30 * 60_000
# a failed request is not asked again for this long (each planning would wait for its timeouts), then again
FAILED_KEEP_MS = 2 * 60_000
TIMEOUT_S = 8.0
# days of hours asked for: today and tomorrow, for a later start up to as many as the service has
DAYS = 2
MAX_DAYS = 16
# answers kept: one per route to choose from
KEEP = 4


def _now_ms():
    return int(time.time() * 1000)


class Weather:
    def __init__(self, points, hours, celsius, wind_ms, wind_from, rain_mm_h, now_ms=_now_ms):
        self.points = points
        self.hours = hours
        self.celsius = celsius
        self.wind_ms = wind_ms
        self.wind_from = wind_from
        self.rain_mm_h = rain_mm_h
        self.now_ms = now_ms

    def at(self, pos, seconds_ahead):
        """The conditions at [pos] reached [seconds_ahead] from now, None where nothing is known."""
        if not self.points or not self.hours:
            return None
        k = 0
        bd = math.inf
        for i, p in enumerate(self.points):
            d = distance_m(p, pos)
            if d < bd:
                bd = d
                k = i
        if bd > FAR_M:
            return None
        t = (self.now_ms() + int(seconds_ahead * 1000)) // 1000
        # the hour the car is there (hours start at their full hour)
        h = -1
        for i, x in enumerate(self.hours):
            if x <= t:
                h = i
        if h < 0 or t - self.hours[h] > 2 * 3600:
            return None

        def v(a):
            row = a[k]
            x = row[h] if h < len(row) else math.nan
            return None if math.isnan(x) else x
        wind = v(self.wind_ms)
        rain = v(self.rain_mm_h)
        return Conditions(v(self.celsius), v(self.wind_from), wind if wind is not None else 0.0,
                          rain if rain is not None else 0.0)

    def describe(self):
        """For the notes: the range of what the plan was made with."""
        def values(a):
            return [x for row in a for x in row if not math.isnan(x)]
        t, w, r = values(self.celsius), values(self.wind_ms), values(self.rain_mm_h)
        return "weather of Open-Meteo at %d points: %.0f to %.0f °C, wind up to %.0f m/s, rain up to %.1f mm/h" % (
            len(self.points), min(t, default=0.0), max(t, default=0.0), max(w, default=0.0), max(r, default=0.0))


def _round1(x):
    # Math.round(x * 10) / 10.0: half towards positive infinity
    return math.floor(x * 10 + 0.5) / 10.0


def points(line):
    """The points asked for along [line]: every STEP_M, the start and the end, rounded to 0.1 degree, each once."""
    if not line:
        return []
    total = sum(distance_m(a, b) for a, b in zip(line, line[1:]))
    step = max(STEP_M, total / (MAX_POINTS - 1))
    out = [line[0]]
    since = 0.0
    for i in range(1, len(line)):
        since += distance_m(line[i - 1], line[i])
        if since >= step:
            out.append(line[i])
            since = 0.0
    out.append(line[-1])
    return list(dict.fromkeys((_round1(p[0]), _round1(p[1])) for p in out))


def days_for(ahead_ms):
    """The days to ask for so that a trip starting [ahead_ms] from now is in them with a day to spare."""
    return min(MAX_DAYS, DAYS + max(0, int(ahead_ms // 86_400_000)) + (1 if ahead_ms > 3_600_000 else 0))


def url(pts, base=FORECAST_URL, days=DAYS):
    return (base + "?latitude=" + ",".join("%.1f" % p[0] for p in pts) +
            "&longitude=" + ",".join("%.1f" % p[1] for p in pts) +
            "&hourly=temperature_2m,wind_speed_10m,wind_direction_10m,precipitation"
            "&wind_speed_unit=ms&timeformat=unixtime&forecast_days=%d" % days)


def _num(a, i):
    if not isinstance(a, list) or i >= len(a):
        return math.nan
    x = a[i]
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return math.nan
    return float(x)


def parse(pts, text, now_ms=_now_ms):
    """Open-Meteo's answer: one object for one point, a list of them for several. None when it holds no hours."""
    t = text.strip()
    data = json.loads(t)
    every = data if isinstance(data, list) else [data]
    if len(every) != len(pts):
        return None
    hourly = []
    for o in every:
        h = o.get("hourly") if isinstance(o, dict) else None
        if not isinstance(h, dict):
            return None
        hourly.append(h)
    times = hourly[0].get("time")
    if not isinstance(times, list) or not times:
        return None
    hours = [int(x) for x in times]

    def field(name):
        return [[_num(h.get(name), i) for i in range(len(hours))] for h in hourly]
    return Weather(list(pts), hours, field("temperature_2m"), field("wind_speed_10m"), field("wind_direction_10m"),
                   field("precipitation"), now_ms)


# the points' key -> until when the answer counts, the answer; the newest last
_kept = OrderedDict()
_lock = threading.Lock()


def clear():
    with _lock:
        _kept.clear()


def along(line, http, now_ms=_now_ms, said=None, base=FORECAST_URL):
    """The weather along [line], asked once and kept KEEP_MS for the same points; a failed request only
    FAILED_KEEP_MS. [said] tells the notes what came."""
    pts = points(line)
    if len(pts) < 2:
        return None
    wall = _now_ms()
    days = days_for(now_ms() - wall)
    key = (days, ";".join("%r,%r" % p for p in pts))
    with _lock:
        got = _kept.get(key)
    if got is not None and wall < got[0]:
        # the same hours, for the start of this trip
        w = copy.copy(got[1])
        if w is not None:
            w.now_ms = now_ms
        return w
    failed = False
    w = None
    try:
        w = parse(pts, http(url(pts, base, days), None, TIMEOUT_S), now_ms)
    except Exception as e:
        failed = True
        if said is not None:
            said("weather: none (%s) - planned without it" % (str(e) or type(e).__name__))
    if said is not None:
        if w is not None:
            said(w.describe())
        elif not failed:
            said("weather: no hours in the answer - planned without it")
    with _lock:
        _kept[key] = (wall + (FAILED_KEEP_MS if failed else KEEP_MS), w)
        _kept.move_to_end(key)
        while len(_kept) > KEEP:
            _kept.popitem(last=False)
    return w
