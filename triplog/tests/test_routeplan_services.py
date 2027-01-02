"""routeplan: what the planner asks of the map server and the weather service - Valhalla's route
(the request for chargers as waypoints, polyline6), the heights (ChargeHeightsTest) and
Open-Meteo's answer (ChargeWeatherTest). No network: every request goes to a stand-in."""

import json
import math

import pytest

from routeplan import heights, polyline, valhalla, weather

LINE = [(50.0, 10.0 + i * 100.0 / (111_320.0 * math.cos(math.radians(50.0)))) for i in range(41)]


@pytest.fixture(autouse=True)
def _fresh():
    heights.clear()
    weather.clear()
    yield
    heights.clear()
    weather.clear()


# --- Valhalla's route

def test_polyline6_round_trip():
    pts = [(0.0, 0.0), (52.123456, 13.654321), (-33.9, 151.2), (52.1234565, 13.6543215), (0.000001, -0.000001)]
    back = polyline.decode6(polyline.encode6(pts))
    assert len(back) == len(pts)
    for a, b in zip(pts, back):
        assert a[0] == pytest.approx(b[0], abs=1e-6) and a[1] == pytest.approx(b[1], abs=1e-6)
    # the example of the format's description, at 6 decimals
    assert polyline.decode6(polyline.encode6([(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)])) == \
        [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]
    with pytest.raises(ValueError):
        polyline.decode6("_")


def test_request_puts_chargers_on_the_road_beside_them():
    pts = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0), (0.0, 3.0)]
    body = valhalla.route_request(pts, "fast", {1, 2})
    assert body["costing"] == "auto"
    assert body["directions_options"]["units"] == "kilometers"
    assert [loc.get("search_filter") for loc in body["locations"]] == [None, {"max_road_class": "primary"},
                                                                       {"max_road_class": "primary"}, None]
    assert body["locations"][1]["search_cutoff"] == 300 and "search_cutoff" not in body["locations"][0]
    assert all(loc["type"] == "break" for loc in body["locations"])
    assert "costing_options" not in body
    # the economical route at 120 at most
    assert valhalla.route_request(pts, "eco")["costing_options"] == {"auto": {"top_speed": 120}}


def answer(legs):
    """A route answer of Valhalla: [legs] of ([(lat, lon)], [(km, s, type)])."""
    out = []
    for pts, mans in legs:
        km = sum(m[0] for m in mans)
        s = sum(m[1] for m in mans)
        out.append({"shape": polyline.encode6(pts), "summary": {"length": km, "time": s},
                    "maneuvers": [{"length": m[0], "time": m[1], "type": m[2], "instruction": "go %d" % k}
                                  for k, m in enumerate(mans)]})
    return json.dumps({"trip": {"legs": out, "summary": {"length": sum(l["summary"]["length"] for l in out),
                                                           "time": sum(l["summary"]["time"] for l in out)}}})


def test_route_from_the_answer():
    a = [(0.0, 0.0), (0.0, 0.01), (0.0, 0.02)]
    b = [(0.0, 0.02), (0.0, 0.03)]
    text = answer([(a, [(2.2, 100.0, 1), (0.0, 0.0, 4)]), (b, [(0.6, 30.0, 28), (0.5, 20.0, 1), (0.0, 0.0, 4)])])
    r = valhalla.parse_route(text)
    assert r["points"] == [(0.0, 0.0), (0.0, 0.01), (0.0, 0.02), (0.0, 0.03)]
    assert r["distance_m"] == pytest.approx(3300.0) and r["duration_s"] == pytest.approx(150.0)
    assert [s["distance_m"] for s in r["steps"]] == pytest.approx([2200.0, 0.0, 600.0, 500.0, 0.0])
    assert [s["ferry"] for s in r["steps"]] == [False, False, True, False, False]
    assert r["steps"][0]["instruction"] == "go 0"
    assert [lg["distance_m"] for lg in r["legs"]] == pytest.approx([2200.0, 1100.0])
    with pytest.raises(ValueError):
        valhalla.parse_route('{"error_code": 442, "error": "No path could be found for input"}')


def test_route_asks_the_server_given():
    asked = []

    def http(url, body, timeout):
        asked.append((url, json.loads(body)))
        return answer([([(0.0, 0.0), (0.0, 0.01)], [(1.1, 50.0, 1)])])
    r = valhalla.route("http://valhalla.test/", [(0.0, 0.0), (0.0, 0.01)], "fast", http=http)
    assert asked[0][0] == "http://valhalla.test/route"
    assert len(asked[0][1]["locations"]) == 2 and r["distance_m"] == pytest.approx(1100.0)
    with pytest.raises(valhalla.NotConfigured):
        valhalla.route("", [(0.0, 0.0), (0.0, 0.01)], http=http)


def test_the_servers_own_words():
    e = valhalla.HttpError(400, '{"error_code":442,"error":"No path could be found for input","status_code":400}')
    assert "442" in str(e) and "No path" in str(e) and e.status == 400


# --- the heights

def test_heights_from_the_server():
    samples = heights.resample(LINE)
    assert len(samples) == 11
    # a server without a height model answers 0 everywhere: no heights
    assert heights.parse(samples, json.dumps({"height": [0] * len(samples)})) is None
    assert heights.parse(samples, '{"height":[1,2]}') is None
    h = heights.parse(samples, json.dumps({"height": [k * 10 for k in range(len(samples))]}))
    assert h is not None
    # the middle of a steady rise stays as it is after smoothing, a point off the road has none
    assert h.at(samples[5]) == pytest.approx(50.0)
    assert h.at((51.0, 13.0)) is None
    # gaps take the neighbour's height
    assert heights.parse(samples, json.dumps({"height": [5, None] + [k * 10 for k in range(2, len(samples))]})) is not None
    assert '"shape"' in heights.request(samples)
    assert heights.smooth([0.0, 0.0, 10.0, 0.0, 0.0]) == pytest.approx([10 / 3, 2.5, 2.0, 2.5, 10 / 3])


def test_heights_asked_once_per_line():
    calls = []

    def http(url, body, timeout):
        calls.append(url)
        n = len(json.loads(body)["shape"])
        return json.dumps({"height": [100 + k for k in range(n)]})
    found = []
    h = heights.for_line(http, "http://valhalla.test", LINE, found.append)
    assert h is not None and calls == ["http://valhalla.test/height"] and "11 points" in found[0]
    assert heights.for_line(http, "http://valhalla.test", LINE) is h and len(calls) == 1

    def down(url, body, timeout):
        raise IOError("HTTP 502")
    heights.clear()
    said = []
    assert heights.for_line(down, "http://valhalla.test", LINE, said.append) is None
    assert said == ["failed: HTTP 502"]


# --- the weather

T0 = 1_800_000_000


def one(temp, wind, frm, rain):
    return {"hourly": {"time": [T0, T0 + 3600, T0 + 7200], "temperature_2m": [temp, temp + 1, temp + 2],
                       "wind_speed_10m": [wind] * 3, "wind_direction_10m": [frm] * 3, "precipitation": [rain, 0, None]}}


def test_points_along_the_route_rounded():
    line = [(50.0, 10.0 + k / 70.0) for k in range(301)]
    p = weather.points(line)
    assert 6 <= len(p) <= 9
    for q in p:
        assert q[0] == round(q[0], 1) and q[1] == round(q[1], 1)
    assert "hourly=temperature_2m,wind_speed_10m,wind_direction_10m,precipitation" in weather.url(p)
    assert weather.url(p).startswith("https://api.open-meteo.com/v1/forecast?latitude=50.0,")
    assert len(weather.points([(48.0 + k / 2000.0, 5.0 + k / 500.0) for k in range(10001)])) <= 20


def test_reads_the_hours_of_each_point():
    pts = [(50.0, 10.0), (50.0, 11.0)]
    w = weather.parse(pts, json.dumps([one(3.0, 6.0, 270.0, 1.2), one(-2.0, 2.0, 90.0, 0.0)]), lambda: T0 * 1000 + 600_000)
    assert w is not None
    c = w.at((50.0, 10.1), 0.0)
    assert (c.celsius, c.wind_ms, c.wind_from_deg, c.rain_mm_h) == (3.0, 6.0, 270.0, 1.2)
    # an hour later at the other point
    d = w.at((50.0, 10.9), 3600.0)
    assert d.celsius == -1.0 and d.wind_from_deg == 90.0
    # missing values are none, far off nothing, long after the last hour nothing
    assert w.at(pts[0], 7200.0).rain_mm_h == 0.0
    assert w.at((50.0, 20.0), 0.0) is None
    assert w.at(pts[0], 6 * 3600.0) is None
    assert "2 points" in w.describe()
    # one point: an object, not a list; an answer without hours: none
    assert weather.parse(pts[:1], json.dumps(one(3.0, 6.0, 270.0, 0.0))) is not None
    assert weather.parse(pts[:1], '{"error":true}') is None
    assert weather.parse(pts, json.dumps(one(3.0, 6.0, 270.0, 0.0))) is None


def test_weather_asked_once_and_failures_said(monkeypatch):
    monkeypatch.setattr(weather, "_now_ms", lambda: T0 * 1000)
    weather.clear()
    line = [(50.0, 10.0 + k / 70.0) for k in range(301)]
    n = len(weather.points(line))
    calls = []

    def http(url, body, timeout):
        calls.append(url)
        assert body is None
        return json.dumps([one(5.0, 3.0, 180.0, 0.0)] * n)
    said = []
    w = weather.along(line, http, lambda: T0 * 1000, said.append)
    assert w is not None and len(calls) == 1 and said[0].startswith("weather of Open-Meteo at %d points" % n)
    # kept for the same way; a later start reads its own hours from the same answer
    later = weather.along(line, http, lambda: (T0 + 3600) * 1000)
    assert later.celsius is w.celsius and len(calls) == 1
    assert w.now_ms() == T0 * 1000 and later.now_ms() == (T0 + 3600) * 1000
    # Crossing the forecast horizon must get a longer answer.
    assert weather.along(line, http, lambda: (T0 + 3601) * 1000) is not None
    assert len(calls) == 2 and calls[0] != calls[1]
    weather.clear()

    def down(url, body, timeout):
        raise IOError("timed out")
    said = []
    assert weather.along(line, down, said=said.append) is None
    assert said == ["weather: none (timed out) - planned without it"]


# --- the charger list

def test_the_shipped_charger_list():
    from routeplan.chargers import default_index
    idx = default_index()
    assert len(idx) > 20_000
    every = idx.all(50)
    assert all(c.kw >= 50 and c.points >= 0 for c in every)
    nets = {c.network for c in every}
    assert {"enbw", "ionity", "tesla", "aral"} <= nets
    assert idx.all(300, lambda c: c.network == "ionity")
    # its licence header stays with it
    from routeplan.chargers import DATA_FILE
    with open(DATA_FILE, encoding="utf-8") as f:
        head = [next(f) for _ in range(3)]
    assert head[0].startswith("# schnelllader") and "ODbL" in head[2]


def test_networks_and_the_grid():
    from routeplan.chargers import Charger, ChargerIndex, charger_name, network_of
    assert network_of("EnBW mobility+ AG und Co.KG") == "enbw"
    assert network_of("BP Europa SE") == "aral" and network_of("Aral pulse") == "aral"
    assert network_of("Mer Germany GmbH") == "mer" and network_of("Merkur") is None
    assert network_of("OK Plus") == "ok" and network_of("Okay") is None
    assert [network_of(x) for x in ("Q8 Danmark", "EWII Herning", "Uno-X Mobility Danmark A/S", "eviny", "Spirii", "Monta", "Montabaur")] == [
        "q8", "ewii", "unox", "eviny", "spirii", "monta", None]
    assert network_of("") is None and network_of("Stadtwerke Irgendwo") is None
    # chargers on both sides of a cell's edge, found from either side
    a = Charger((0.0999, 0.0999), 150, 4, "IONITY GmbH")
    b = Charger((0.1001, 0.1001), 50, 2, "Stadtwerke Irgendwo")
    idx = ChargerIndex([a, b])
    assert set(idx.near((0.1, 0.1), 100.0, 0)) == {a, b}
    assert idx.near((0.1, 0.1), 100.0, 100) == [a]
    assert idx.near((0.1, 0.1), 5.0, 0) == []
    assert charger_name(a) == "IONITY · 150 kW" and charger_name(b) == "Stadtwerke Irgendwo · 50 kW"


def test_alternate_lines_with_the_same_endpoints_keep_separate_heights():
    from routeplan import heights
    heights.clear()
    calls = []

    def terrain(url, body, timeout):
        points = json.loads(body)["shape"]
        calls.append(points)
        return json.dumps({"height": [n + 10 + round(1000 * (p["lat"] - 50)) for n, p in enumerate(points)]})

    north = [(50, 9), (50.2, 9.1), (50, 9.2)]
    south = [(50, 9), (49.8, 9.1), (50, 9.2)]
    for line in (north, south, south, north):
        heights.for_line(terrain, "http://local", line)
    assert len(calls) == 2
    heights.clear()
