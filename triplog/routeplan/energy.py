"""The car's energy model (Mate's EnergyModel): power by speed from IDmate's own
curve or from the physics of a VW ID.7, heating and cooling by the outside
temperature, head wind, and the fast-charging curve.

Only what the route planner needs; the protobuf model for Google Maps is left out.
"""

import math
from dataclasses import dataclass, replace


@dataclass
class Car:
    """What the model is made from."""
    # usable battery in Wh (ID.7 Pro 77 kWh, Pro S / GTX 86 kWh)
    capacity_wh: int
    # state of charge in percent
    soc_percent: float
    # average consumption in kWh/100 km from the car's trips, or None: the plain physics then
    consumption_kwh100: float = None
    # outside temperature in degrees Celsius, for heating and cooling
    outside_celsius: float = 15.0
    # the GTX: two motors, heavier, a little less efficient
    gtx: bool = False
    # IDmate's own model of this car: [(km/h, kWh/100 km)], km/h rising, heating included;
    # it takes the place of the physics and of the heating table
    curve: tuple = None
    # what the last hours really took against the curve (1 = as the model says)
    recent_factor: float = 1.0

    @property
    def mass_kg(self):
        return 2450.0 if self.gtx else 2300.0

    @property
    def efficiency(self):
        return 0.85 if self.gtx else 0.88

    def copy(self, **changes):
        return replace(self, **changes)


def car_from_dict(d, soc_percent):
    """A Car from the planner's JSON form: capacity_wh, consumption_kwh100, outside_c, gtx,
    curve [[kmh, kwh100], ...], recent_factor."""
    d = d or {}
    curve = None
    if d.get("curve"):
        # km/h rising, each speed once (the model's interpolation divides by the steps between them)
        by_speed = {}
        for v, c in d["curve"]:
            v, c = float(v), float(c)
            if math.isfinite(v) and math.isfinite(c) and v > 0 and v not in by_speed:
                by_speed[v] = c
        curve = tuple(sorted(by_speed.items())) or None
    cons = d.get("consumption_kwh100")
    outside = d.get("outside_c")
    return Car(capacity_wh=int(d.get("capacity_wh") or 77_000), soc_percent=float(soc_percent),
               consumption_kwh100=float(cons) if cons not in (None, "") else None,
               outside_celsius=float(outside) if outside is not None else 15.0,
               gtx=bool(d.get("gtx", False)), curve=curve,
               recent_factor=float(d.get("recent_factor") or 1.0))


# VW ID.7: rolling resistance, drag area (cd 0.23 x 2.46 m2)
ROLLING = 0.008
DRAG_AREA = 0.566
AIR_DENSITY = 1.225
# electronics while driving, without heating and cooling (those are in the temperature table)
BASE_W = 400.0
# the speed the physics is compared to the trips' average at: a mix of town, road and motorway
MIX_KMH = 95.0
MIX_AUX_W = 1000.0


def curve_kwh100(curve, kmh):
    """kWh/100 km of [curve] at [kmh]: between its points in a line, beyond them along speed squared."""
    if kmh <= curve[0][0]:
        return curve[0][1]
    if len(curve) < 2:
        return curve[0][1]
    i = max(k for k, p in enumerate(curve) if p[0] <= kmh)
    i = min(i, len(curve) - 2)
    v0, c0 = curve[i]
    v1, c1 = curve[i + 1]
    if kmh <= v1:
        return c0 + (c1 - c0) * (kmh - v0) / (v1 - v0)
    return c0 + (c1 - c0) * (kmh * kmh - v0 * v0) / (v1 * v1 - v0 * v0)      # drag grows with the square


def power_w(kmh, car):
    """Power the car takes at [kmh] in W: IDmate's curve when there is one, else the physics."""
    if car.curve is None:
        return BASE_W + (driving_w(kmh, car) - BASE_W) * factor(car)
    # kWh/100 km x km/h x 10 = W; standing still the electronics remain
    return max(BASE_W, curve_kwh100(car.curve, kmh) * kmh * 10.0 * car.recent_factor)


def trip_w(kmh, car):
    """Power for the planning at [kmh] in W (as ABRP counts the weather): power_w, and without IDmate's
    curve (which holds the heating of now) the heating or cooling the outside temperature asks for beyond
    the little that factor() already counts."""
    return power_w(kmh, car) + (0.0 if car.curve is not None else max(0.0, climate_w(car.outside_celsius) - MIX_AUX_W))


def climate_delta_w(celsius, car):
    """What heating or cooling at [celsius] takes beyond what trip_w counts for the temperature of now
    ("the temperature along the way at the time the car gets there"); negative where it is milder."""
    if car.curve is not None:
        return climate_w(celsius) - climate_w(car.outside_celsius)
    return max(0.0, climate_w(celsius) - MIX_AUX_W) - max(0.0, climate_w(car.outside_celsius) - MIX_AUX_W)


def idle_w(celsius, car):
    """What the car takes standing or creeping at [celsius] ("Heizung steckt in kWh/100 km, läuft aber nach
    Zeit"): the electronics and the heating or cooling, which run by the minute whatever the speed."""
    return BASE_W + climate_w(celsius)


# The air the drag figures hold for: the standard air of 15 °C (1.225 kg/m3).
STANDARD_AIR_C = 15.0


def air_share(celsius):
    """The air's density at [celsius] against the standard air (L-020, as Mate Navi counts it): the drag goes
    with it. Air at one pressure: at 0 °C 5.5 % denser than at 15 °C, at 30 °C 5 % thinner."""
    return (273.15 + STANDARD_AIR_C) / (273.15 + min(50.0, max(-40.0, celsius)))


def drag_w(kmh, car):
    """Power against the air alone at [kmh] in standard air, in W at the battery."""
    v = kmh / 3.6
    return 0.5 * AIR_DENSITY * DRAG_AREA * v * v * v / car.efficiency


def air_delta_w(kmh, celsius, car):
    """What the air's density at [celsius] changes against what trip_w counts, in W: IDmate's curve holds the
    air of now, as it holds the heating of now; the physics the standard air. Negative in warmer air."""
    counted = car.outside_celsius if car.curve is not None else STANDARD_AIR_C
    return drag_w(kmh, car) * (air_share(celsius) / air_share(counted) - 1)


def wind_w(kmh, head_ms, car, celsius=None):
    """Extra power in W for a head wind of [head_ms] (negative: from behind) at [kmh], from the ID.7's drag,
    in the air of [celsius] (the outside temperature of now when none is given)."""
    v = kmh / 3.6
    air = v + head_ms
    share = air_share(car.outside_celsius if celsius is None else celsius)
    return 0.5 * AIR_DENSITY * share * DRAG_AREA * (air * abs(air) - v * v) * v / car.efficiency


# heating and cooling in W by the outside temperature
CLIMATE = ((-22.5, 4600), (-17.5, 4400), (-12.5, 4000), (-7.5, 3500), (-2.5, 2900), (2.5, 2300),
           (7.5, 1700), (12.5, 1100), (17.5, 700), (22.5, 600), (27.5, 900), (32.5, 1500), (37.5, 2200), (42.5, 3000))


def climate_w(celsius):
    """Heating and cooling in W by the outside temperature, between the table's points."""
    t = CLIMATE
    if celsius <= t[0][0]:
        return float(t[0][1])
    if celsius >= t[-1][0]:
        return float(t[-1][1])
    i = max(k for k, p in enumerate(t) if p[0] <= celsius)
    t0, w0 = t[i]
    t1, w1 = t[i + 1]
    return w0 + (w1 - w0) * ((celsius - t0) / (t1 - t0))


def driving_w(kmh, car):
    """Power at the wheels and for the electronics at [kmh], in W."""
    v = kmh / 3.6
    return BASE_W + (car.mass_kg * 9.81 * ROLLING * v + 0.5 * AIR_DENSITY * DRAG_AREA * v * v * v) / car.efficiency


def factor(car):
    """How much the driver's real consumption lies above or below the physics, kept within 0.85 .. 1.10
    so that a winter of short trips does not spoil the motorway."""
    real = car.consumption_kwh100
    if real is None:
        return 1.0
    model = (driving_w(MIX_KMH, car) + MIX_AUX_W) / MIX_KMH / 10.0      # W / (km/h) = Wh/km; /10 = kWh/100 km
    return min(1.10, max(0.85, real / model))


# level in percent to W
# AARE-Mate-System E-062 (03.12.2026): as measured on the car's own fast charges (ID.7 with 86 kWh, ten charges of
# 22.-29.11.2026 from the model data, per 5 % the middle of the rows at chargers that did not hold it back) - the same
# table as Mate Navi's. Before, it fell to 159 kW at 30 % already and lay 7-15 kW too high from 55 % on.
DC_CURVE = (
    (5.0, 188_000.0), (10.0, 192_000.0), (15.0, 194_000.0), (20.0, 196_000.0), (25.0, 198_000.0), (30.0, 199_000.0),
    (35.0, 192_000.0), (40.0, 178_000.0), (45.0, 163_000.0), (50.0, 149_000.0), (55.0, 141_000.0), (60.0, 130_000.0),
    (65.0, 119_000.0), (70.0, 110_000.0), (75.0, 100_000.0), (80.0, 92_000.0), (85.0, 73_000.0), (90.0, 64_000.0),
    (95.0, 52_000.0), (100.0, 36_000.0),
)


def dc_curve_w(level_wh, car):
    """Fast-charging power in W at a level in Wh, into the battery: the ID.7's curve with a warm battery as
    measured on the car's own charges (86 kWh: about 197 kW up to 35 %, 149 kW at 50 %, 92 kW at 80 %; the smaller
    battery scaled by 0.875, not measured)."""
    scale = 1.0 if car.capacity_wh > 80_000 else 0.875
    x = min(100.0, max(0.0, 100.0 * level_wh / car.capacity_wh))
    if x <= DC_CURVE[0][0]:
        return DC_CURVE[0][1] * scale
    i = max(k for k, p in enumerate(DC_CURVE) if p[0] <= x)
    i = min(max(i, 0), len(DC_CURVE) - 2)
    x0, y0 = DC_CURVE[i]
    x1, y1 = DC_CURVE[i + 1]
    return scale * (y0 + (y1 - y0) * (x - x0) / (x1 - x0))


# what a charger delivers ends up in the battery by this much (losses, ramping up)
CHARGE_ETA = 0.95
# energy still missing to full, in percent of the battery, the time tables have points at
HEADROOM = tuple(float(h) for h in range(100, 9, -5)) + tuple(float(h) for h in range(9, 0, -1)) + (0.5,)


def _round(x):
    """Kotlin's roundToInt: half up."""
    return int(math.floor(x + 0.5))


def charge_times(charger_w, car):
    """One charging time table for a charger of [charger_w]: (Wh still missing to full, seconds until full
    from there), the most missing first, none at zero. Summed up from dc_curve_w in steps of an eighth of
    a percent."""
    n = 800
    step = car.capacity_wh / n
    until = [0.0] * (n + 1)                          # seconds from empty up to step i
    for i in range(n):
        until[i + 1] = until[i] + 3600.0 * step / (min(float(charger_w), dc_curve_w((i + 0.5) * step, car)) * CHARGE_ETA)
    return [(_round(car.capacity_wh * h / 100.0), _round(until[n] - until[_round(n * (1 - h / 100.0))])) for h in HEADROOM]


def stop_seconds(table, car, from_pct, to_pct):
    """Seconds a stop from [from_pct] to [to_pct] percent takes by a table of charge_times."""
    pts = list(table) + [(0, 0)]

    def until_full(missing_wh):
        if missing_wh >= pts[0][0]:
            return float(pts[0][1])
        i = next((k for k, p in enumerate(pts) if p[0] <= missing_wh), -1)
        i = max(i, 1)
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        return y1 + (y0 - y1) * (missing_wh - x1) / (x0 - x1)

    return until_full(car.capacity_wh * (1 - from_pct / 100)) - until_full(car.capacity_wh * (1 - to_pct / 100))
