"""routeplan: the car's energy model and the energy of each piece of a route (Mate's EnergyModel,
EnergyTripTest and ChargeEnergyTest). Reference values worked out by hand from the model's
constants; a straight made-up road, no real places."""

import math

import pytest

from routeplan import energy, planner
from routeplan.track import Conditions, GROUND, Parts, REGEN, RAIN_LIGHT, bearing, headwind_ms, track

CAR = energy.Car(capacity_wh=77_000, soc_percent=60.0, outside_celsius=15.0)


# --- reference numbers

def test_trip_power_at_120_for_the_plain_physics():
    # 2300 kg, rolling 0.008, drag area 0.566, air 1.225, drive 0.88, electronics 400 W; 15 °C needs no extra
    v = 120 / 3.6
    wheels = 2300 * 9.81 * 0.008 * v + 0.5 * 1.225 * 0.566 * v ** 3
    assert energy.trip_w(120.0, CAR) == pytest.approx(400 + wheels / 0.88, rel=1e-12)
    assert energy.trip_w(120.0, CAR) == pytest.approx(21_828.0, abs=1.0)
    # GTX: heavier and less efficient
    gtx = CAR.copy(gtx=True)
    assert energy.trip_w(120.0, gtx) == pytest.approx(400 + (2450 * 9.81 * 0.008 * v + 0.5 * 1.225 * 0.566 * v ** 3) / 0.85)


def test_the_drivers_factor_is_kept_within_bounds():
    # the physics at the mixed speed: (driving 95 km/h + 1 kW heating) / 95 / 10 = 14.79 kWh/100 km
    v = 95 / 3.6
    model = (400 + (2300 * 9.81 * 0.008 * v + 0.5 * 1.225 * 0.566 * v ** 3) / 0.88 + 1000) / 95 / 10
    assert model == pytest.approx(14.79, abs=0.01)
    assert energy.factor(CAR.copy(consumption_kwh100=13.0)) == pytest.approx(13.0 / model)
    assert energy.factor(CAR.copy(consumption_kwh100=18.0)) == 1.10
    assert energy.factor(CAR.copy(consumption_kwh100=10.0)) == 0.85
    assert energy.factor(CAR) == 1.0
    # the factor scales what lies above the electronics
    c = CAR.copy(consumption_kwh100=13.0)
    assert energy.power_w(100.0, c) == pytest.approx(400 + (energy.driving_w(100.0, c) - 400) * 13.0 / model)


def test_climate_table():
    assert energy.climate_w(0.0) == pytest.approx(2600.0)
    assert energy.climate_w(-30.0) == pytest.approx(4600.0)
    assert energy.climate_w(50.0) == pytest.approx(3000.0)
    assert energy.climate_w(15.0) == pytest.approx(900.0)
    assert energy.climate_w(-5.0) == pytest.approx(3200.0)
    assert energy.idle_w(-5.0, CAR) == pytest.approx(3600.0)


def test_cold_costs_more_mild_as_before_curve_holds_it():
    def car(c, curve=None):
        return energy.Car(capacity_wh=86_000, soc_percent=80.0, outside_celsius=c, curve=curve)
    assert energy.trip_w(100.0, car(-5.0)) > energy.trip_w(100.0, car(15.0)) + 1_500
    # -5 °C: 3200 W heating, 1000 W of it in the physics already
    assert energy.trip_w(100.0, car(-5.0)) - energy.power_w(100.0, car(-5.0)) == pytest.approx(2200.0)
    assert energy.trip_w(100.0, car(15.0)) == energy.power_w(100.0, car(15.0))
    curve = ((50.0, 14.0), (100.0, 18.0), (130.0, 23.0))
    assert energy.trip_w(100.0, car(-5.0, curve)) == energy.power_w(100.0, car(-5.0, curve))


def test_curve_between_and_beyond_its_points():
    cv = ((50.0, 15.0), (100.0, 18.0), (130.0, 22.0))
    assert energy.curve_kwh100(cv, 30.0) == 15.0
    assert energy.curve_kwh100(cv, 115.0) == pytest.approx(20.0)
    # beyond the last point along speed squared: 18 + 4 x (160² - 100²) / (130² - 100²)
    assert energy.curve_kwh100(cv, 160.0) == pytest.approx(18 + 4 * (160 ** 2 - 100 ** 2) / (130 ** 2 - 100 ** 2))
    c = CAR.copy(curve=cv, recent_factor=1.1)
    assert energy.power_w(115.0, c) == pytest.approx(20.0 * 115 * 10 * 1.1)
    assert energy.power_w(0.0, c) == 400.0


def test_wind():
    v = 120 / 3.6
    air = v + 8.0
    assert energy.wind_w(120.0, 8.0, CAR) == pytest.approx(0.5 * 1.225 * 0.566 * (air * air - v * v) * v / 0.88)
    assert energy.wind_w(120.0, 8.0, CAR) == pytest.approx(7_844.0, abs=1.0)
    assert energy.wind_w(120.0, -8.0, CAR) < 0
    assert energy.wind_w(120.0, 0.0, CAR) == 0.0
    # L-020: the wind blows in the air of the piece's temperature - denser when cold
    assert energy.wind_w(120.0, 8.0, CAR, -5.0) / energy.wind_w(120.0, 8.0, CAR, 25.0) == pytest.approx(energy.air_share(-5.0) / energy.air_share(25.0))


def test_the_drag_goes_with_the_airs_density():
    """L-020, as Mate Navi counts it (AARE-Mate-Navi L-066): IDmate's curve holds the air of now, only the
    difference along the way counts; the physics counts the air of today against the standard air."""
    assert energy.air_share(15.0) == 1.0 and energy.air_share(0.0) == pytest.approx(288.15 / 273.15)
    served = energy.Car(capacity_wh=86_000, soc_percent=60.0, outside_celsius=15.0, curve=[(30.0, 14.0), (130.0, 23.0)])
    assert energy.air_delta_w(130.0, 15.0, served) == 0.0
    assert energy.air_delta_w(130.0, 5.0, served) == pytest.approx(energy.drag_w(130.0, served) * (288.15 / 278.15 - 1))
    assert energy.air_delta_w(130.0, 5.0, served) / 130.0 / 10.0 == pytest.approx(0.5, abs=0.1)        # kWh/100 km
    assert energy.air_delta_w(130.0, 25.0, served) < 0
    plain = energy.Car(capacity_wh=86_000, soc_percent=60.0, outside_celsius=0.0)
    assert energy.air_delta_w(130.0, 0.0, plain) == pytest.approx(energy.drag_w(130.0, plain) * (288.15 / 273.15 - 1))


def test_dc_curve_and_charging_times():
    big = energy.Car(capacity_wh=86_000, soc_percent=50.0)
    # the curve as measured on the car's own charges (AARE-Mate-System E-062): flat near 197 kW up to 35 %, then falling evenly
    assert energy.dc_curve_w(0.5 * 86_000, big) == pytest.approx(149_000.0)
    assert energy.dc_curve_w(0.275 * 86_000, big) == pytest.approx(198_500.0)
    assert energy.dc_curve_w(0.0, big) == pytest.approx(188_000.0)
    assert energy.dc_curve_w(0.8 * 86_000, big) == pytest.approx(92_000.0)
    # the smaller battery: 0.875 of it
    assert energy.dc_curve_w(0.5 * 77_000, CAR) == pytest.approx(0.875 * 149_000.0)
    # 10 -> 80 % at 150 kW: 150 kW (the charger) up to about 42 %, then the car's curve
    m = planner.charge_minutes(10.0, 80.0, 150, CAR)
    assert m == pytest.approx(25.83, abs=0.01)
    # the big battery at a charger that does not hold it back: 24 min, as the car's own charges took (23.8 and 24.4 min)
    assert planner.charge_minutes(10.0, 80.0, 400, big) == pytest.approx(24.3, abs=0.3)
    # the time tables of Google's model: 5 % losses on top
    table = energy.charge_times(150_000, CAR)
    assert table[0] == (77_000, 2953)
    assert energy.stop_seconds(table, CAR, 10, 80) / 60 == pytest.approx(m / 0.95, rel=0.02)
    # a charger slower than the car's curve all the way: 70 % of 77 kWh at 50 kW
    assert planner.charge_minutes(10.0, 80.0, 50, CAR) == pytest.approx(0.7 * 77.0 / 50.0 * 60.0)


# --- the energy of each piece (a straight road going east at 50 °N, a point every 100 m)

KM = 50
PTS = [(50.0, 10.0 + i * 100.0 / (111_320.0 * math.cos(math.radians(50.0)))) for i in range(KM * 10 + 1)]
KMH = [120.0] * len(PTS)


def total(heights=None, weather=None, car=CAR, learned=None):
    return track(PTS, KMH, car, heights, weather, learned).wh[-1]


def test_flat_without_weather_is_the_speed_curve():
    t = track(PTS, KMH, CAR)
    expected = energy.trip_w(120.0, CAR) * t.seconds[-1] / 3600.0
    assert t.wh[-1] == pytest.approx(expected, rel=1e-6)
    assert t.metres[-1] == pytest.approx(KM * 1000.0, abs=5.0)


def test_climb_costs_and_fall_gives_back_less():
    flat = total()
    up = total(heights=lambda p: (p[1] - 10.0) * 2_000.0)
    down = total(heights=lambda p: -(p[1] - 10.0) * 2_000.0)
    rise = (PTS[-1][1] - 10.0) * 2_000.0
    lift = CAR.mass_kg * 9.81 * rise / 3600.0
    assert up - flat == pytest.approx(lift / CAR.efficiency, abs=1.0)
    assert down - flat == pytest.approx(-lift * REGEN, abs=1.0)
    mid = PTS[len(PTS) // 2][1]
    assert total(heights=lambda p: 200.0 - abs(p[1] - mid) * 2_000.0) > flat


def test_head_wind_costs_tail_wind_helps():
    flat = total()
    head = total(weather=lambda p, s: Conditions(wind_from_deg=90.0, wind_ms=8.0))       # from the east
    tail = total(weather=lambda p, s: Conditions(wind_from_deg=270.0, wind_ms=8.0))
    cross = total(weather=lambda p, s: Conditions(wind_from_deg=0.0, wind_ms=8.0))
    assert head > flat * 1.08
    assert tail < flat * 0.94
    assert cross == pytest.approx(flat, rel=0.01)


def test_cold_costs_milder_is_cheaper():
    now = total()
    assert total(weather=lambda p, s: Conditions(celsius=-5.0)) > now * 1.05
    assert total(weather=lambda p, s: Conditions(celsius=15.0)) == pytest.approx(now, abs=1e-6)
    curved = CAR.copy(curve=((50.0, 15.0), (100.0, 18.0), (130.0, 22.0)), outside_celsius=0.0)
    assert total(car=curved, weather=lambda p, s: Conditions(celsius=15.0)) < total(car=curved)


def test_rain_from_the_forecast_only_without_idmate():
    dry = total()
    wet = total(weather=lambda p, s: Conditions(rain_mm_h=1.0))
    heavy = total(weather=lambda p, s: Conditions(rain_mm_h=4.0))
    assert wet == pytest.approx(dry * (1 + RAIN_LIGHT), rel=0.01)
    assert heavy > wet
    assert total(weather=lambda p, s: Conditions(rain_mm_h=4.0), learned=lambda p, s: 0.0) == pytest.approx(dry, abs=1e-6)
    assert total(learned=lambda p, s: 2.0) == pytest.approx(dry + 2.0 * KM * 10, abs=1.0)


def test_parts_add_up():
    t = track(PTS, KMH, CAR, lambda p: (p[1] - 10.0) * 1_000.0,
              lambda p, s: Conditions(celsius=5.0, wind_from_deg=90.0, wind_ms=5.0, rain_mm_h=1.0))
    p = t.parts
    assert t.wh[-1] == pytest.approx(p.drive + p.climb + p.wind + p.climate + p.rain, abs=1.0)
    assert p.weather_pieces > 0 and p.height_pieces > 0
    assert "drive" in str(p)


def test_bearing_and_headwind():
    a = (50.0, 10.0)
    assert bearing(a, (50.1, 10.0)) == pytest.approx(0.0, abs=0.5)
    assert bearing(a, (50.0, 10.1)) == pytest.approx(90.0, abs=0.5)
    assert headwind_ms(0.0, 0.0, 10.0) == pytest.approx(10.0 * GROUND)
    assert headwind_ms(0.0, 180.0, 10.0) == pytest.approx(-10.0 * GROUND)


def test_jam_costs_heating_by_the_minute():
    cold = CAR.copy(outside_celsius=-5.0)
    t = track(PTS, [5.0] * len(PTS), cold)
    idle = energy.idle_w(-5.0, cold) * t.seconds[-1] / 3600.0
    assert t.wh[-1] >= idle - 1.0
    assert energy.idle_w(-5.0, cold) > 2_500.0
    assert t.parts.idle > 0.0
    assert track(PTS, KMH, cold).parts.idle == 0.0


def test_ferry_costs_no_energy():
    ferry = [101 <= i <= 300 for i in range(len(PTS))]      # 20 km of the 50 on the ferry
    parts = Parts()
    with_ = track(PTS, KMH, CAR, parts=parts, ferry=ferry)
    without = track(PTS, KMH, CAR)
    assert with_.wh[-1] == pytest.approx(without.wh[-1] * 30.0 / 50.0, rel=0.01)
    assert parts.ferry_m == pytest.approx(20_000.0, abs=150.0)
    assert with_.seconds[-1] == pytest.approx(without.seconds[-1], abs=0.01)
    assert "20 km on ferries" in str(parts)


def test_car_from_the_json_form():
    c = energy.car_from_dict({"capacity_wh": 86_000, "outside_c": -3, "gtx": True,
                              "curve": [[130, 22.0], [50, 15.0]], "recent_factor": 1.05}, 55)
    assert (c.capacity_wh, c.soc_percent, c.outside_celsius, c.gtx, c.recent_factor) == (86_000, 55.0, -3.0, True, 1.05)
    assert c.curve == ((50.0, 15.0), (130.0, 22.0))
    assert energy.car_from_dict({"capacity_wh": 77_000, "curve": None}, 40).curve is None
