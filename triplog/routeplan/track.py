"""The energy of each piece of a route (Mate's ChargeEnergy: "das ist Rechnen, kein Raten"):
the speed of the piece through the car's model, the climb from the heights of the
route, the temperature, the wind against or behind the car and the rain where and
when the car gets there. Without heights the road counts as flat, without weather
as today; each part is summed up for the log, so a plan says what it was made with.
"""

import math

from . import energy
from .chargers import distance_m

# wind at the car's height against the 10 m of the forecast (open land, a motorway between trees and hills)
GROUND = 0.7
# what the car gets back going down (recuperation, drive and battery losses)
REGEN = 0.6
WEATHER_M = 2_000.0
LIGHT_MM_H = 0.3
HEAVY_MM_H = 2.5
RAIN_LIGHT = 0.06
RAIN_HEAVY = 0.12


class Conditions:
    """The weather at a place at a time: what is known of it, None where nothing is."""
    __slots__ = ("celsius", "wind_from_deg", "wind_ms", "rain_mm_h")

    def __init__(self, celsius=None, wind_from_deg=None, wind_ms=0.0, rain_mm_h=0.0):
        self.celsius = celsius
        self.wind_from_deg = wind_from_deg
        self.wind_ms = wind_ms
        self.rain_mm_h = rain_mm_h


class Parts:
    """What each part added over the whole route, in Wh (for the log line of the plan)."""

    def __init__(self):
        self.drive = 0.0
        self.climb = 0.0
        self.wind = 0.0
        self.climate = 0.0
        self.rain = 0.0
        # what slow pieces took beyond driving: their minutes of heating and electronics
        self.idle = 0.0
        self.weather_pieces = 0
        self.height_pieces = 0
        # metres on a ferry: the car rides along, no energy
        self.ferry_m = 0.0

    def __str__(self):
        s = "drive %.1f kWh, climb %+.1f, wind %+.1f, temperature %+.1f, rain %+.1f, slow %+.1f kWh" % (
            self.drive / 1000, self.climb / 1000, self.wind / 1000, self.climate / 1000, self.rain / 1000, self.idle / 1000)
        if self.ferry_m > 0:
            s += ", %.0f km on ferries without energy" % (self.ferry_m / 1000)
        return s


class Track:
    """The route as the planner sees it: points with distance (m), time (s) and energy (Wh) from the start."""
    __slots__ = ("points", "metres", "seconds", "wh", "parts")

    def __init__(self, points, metres, seconds, wh, parts=None):
        self.points = points
        self.metres = metres
        self.seconds = seconds
        self.wh = wh
        self.parts = parts

    @property
    def size(self):
        return len(self.points)


def headwind_ms(heading_deg, from_deg, ms):
    """Head wind in m/s for a car going [heading_deg] in a wind from [from_deg] of [ms] at 10 m."""
    return ms * GROUND * math.cos(math.radians(from_deg - heading_deg))


def bearing(a, b):
    """The direction from [a] to [b] in degrees, 0 = north, 90 = east."""
    x = (b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    y = b[0] - a[0]
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


class _Memo:
    """The model's numbers for the speeds and temperatures of one track, each worked out once."""
    __slots__ = ("car", "trip", "delta", "idle", "rain")

    def __init__(self, car):
        self.car = car
        self.trip = {}
        self.delta = {}
        self.idle = {}
        self.rain = {}

    def trip_w(self, kmh):
        w = self.trip.get(kmh)
        if w is None:
            w = self.trip[kmh] = energy.trip_w(kmh, self.car)
        return w

    def climate_delta_w(self, celsius):
        w = self.delta.get(celsius)
        if w is None:
            w = self.delta[celsius] = energy.climate_delta_w(celsius, self.car)
        return w

    def idle_w(self, celsius):
        w = self.idle.get(celsius)
        if w is None:
            w = self.idle[celsius] = energy.idle_w(celsius, self.car)
        return w

    def rain_kwh100(self, mm_h, kmh):
        k = (mm_h, kmh)
        x = self.rain.get(k)
        if x is None:
            x = self.rain[k] = rain_kwh100(mm_h, kmh, self.car)
        return x


def piece_wh(kmh, metres, climb_m, head_ms, celsius, rain_kwh100_, car, parts=None, _memo=None):
    """Wh for [metres] at [kmh] climbing [climb_m] (down: negative), with [head_ms] of head wind, at
    [celsius] (None: the temperature of now) and [rain_kwh100_] of extra for rain. Climbing takes the
    car's weight up through the drive's losses; down the car gets REGEN of it back."""
    memo = _memo if _memo is not None else _Memo(car)
    sec = metres / (kmh / 3.6)
    drive = memo.trip_w(kmh) * sec / 3600.0
    lift = car.mass_kg * 9.81 * climb_m / 3600.0
    climb = lift / car.efficiency if climb_m >= 0 else lift * REGEN
    # L-020: the air of the piece's temperature - denser when cold - for the head wind and for the drag itself
    air = car.outside_celsius if celsius is None else celsius
    # without wind its term is nought
    wind = energy.wind_w(kmh, head_ms, car, air) * sec / 3600.0 if head_ms != 0.0 else 0.0
    climate = ((memo.climate_delta_w(celsius) if celsius is not None else 0.0) + energy.air_delta_w(kmh, air, car)) * sec / 3600.0
    rain = rain_kwh100_ * metres / 100.0
    if parts is not None:
        parts.drive += drive
        parts.climb += climb
        parts.wind += wind
        parts.climate += climate
        parts.rain += rain
    # never less than standing takes - the electronics and the heating, which run by the time: slow
    # pieces and jams cost their minutes of heating, whatever the wind behind or the mild air give
    idle = memo.idle_w(celsius if celsius is not None else car.outside_celsius) * sec / 3600.0
    moving = drive + wind + climate
    if parts is not None and idle > moving:
        parts.idle += idle - moving
    return (moving if moving >= idle else idle) + climb + rain


def rain_kwh100(mm_h, kmh, car):
    """Extra kWh/100 km in rain from a forecast of [mm_h] at [kmh] where IDmate has learned nothing
    ("Regen als Aufschlag"): a wet road and spray take about RAIN_LIGHT of the drive, heavy rain RAIN_HEAVY."""
    if mm_h >= HEAVY_MM_H:
        share = RAIN_HEAVY
    elif mm_h >= LIGHT_MM_H:
        share = RAIN_LIGHT
    else:
        return 0.0
    return energy.power_w(kmh, car) / kmh / 10.0 * share


def _caller(x, name):
    """An object with [name] (as Mate's interfaces) or a plain callable."""
    if x is None:
        return None
    return getattr(x, name) if hasattr(x, name) else x


def track(points, kmh, car, heights=None, weather=None, learned_rain=None, parts=None, ferry=None,
          dists=None, heights_at=None, bearings=None):
    """The track of a route given as [points] with the speed of each piece ([kmh], one per point, the
    first unused): metres, seconds and energy from the start. [heights]: .at(p) -> metres or None;
    [weather]: .at(p, seconds_ahead) -> Conditions or None (both also plain callables). [learned_rain]:
    IDmate's extra kWh/100 km for rain at a place reached so many seconds from now (None: the forecast's
    rain counts). [dists], [heights_at] and [bearings] are the distances between the points, the heights
    at them and the direction of each piece, worked out once for routes planned more than once."""
    if parts is None:
        parts = Parts()
    h_at = _caller(heights, "at")
    w_at = _caller(weather, "at")
    n = len(points)
    m = [0.0] * n
    s = [0.0] * n
    e = [0.0] * n
    last_h = None
    if n and (heights_at is not None or h_at is not None):
        last_h = heights_at[0] if heights_at is not None else h_at(points[0])
    # the weather changes over kilometres and the hour: asked every WEATHER_M, not at every point
    cond = None
    cond_at_m = -1e9
    memo = _Memo(car)
    for i in range(1, n):
        d = dists[i] if dists is not None else distance_m(points[i - 1], points[i])
        m[i] = m[i - 1] + d
        v = kmh[i]
        v = 5.0 if v < 5.0 else (200.0 if v > 200.0 else v)
        s[i] = s[i - 1] + d / (v / 3.6)
        if d <= 0.0:
            e[i] = e[i - 1]
            continue
        if ferry is not None and ferry[i]:
            # on the ferry: distance and time without energy; the sea level is no climb
            e[i] = e[i - 1]
            parts.ferry_m += d
            last_h = None
            continue
        if heights_at is not None:
            h = heights_at[i]
        else:
            h = h_at(points[i]) if h_at is not None else None
        climb = 0.0
        if h is not None and last_h is not None:
            climb = h - last_h
            parts.height_pieces += 1
        if h is not None:
            last_h = h
        if w_at is not None and m[i] - cond_at_m >= WEATHER_M:
            cond = w_at(points[i], s[i])
            cond_at_m = m[i]
        c = cond
        if c is not None:
            parts.weather_pieces += 1
        if c is not None and c.wind_from_deg is not None:
            head = headwind_ms(bearings[i] if bearings is not None else bearing(points[i - 1], points[i]),
                               c.wind_from_deg, c.wind_ms)
        else:
            head = 0.0
        rain = None
        if learned_rain is not None:
            rain = learned_rain(points[i], s[i])
        if rain is None:
            rain = memo.rain_kwh100(c.rain_mm_h, v) if c is not None else 0.0
        e[i] = e[i - 1] + piece_wh(v, d, climb, head, c.celsius if c is not None else None, rain, car, parts, memo)
    return Track(points, m, s, e, parts)
