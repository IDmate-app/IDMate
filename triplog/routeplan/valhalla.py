"""The map server's routes (Valhalla's /route JSON API, costing "auto") as the planner takes
them, and the plain HTTP every request of the package goes through.

A route is a dict: "points" [(lat, lon)], "distance_m", "duration_s", "steps"
[{"distance_m", "duration_s", "instruction", "ferry"}], "legs" [{"distance_m", "duration_s"}].
"""

import json
import urllib.error
import urllib.request

from .polyline import decode6

ROUTE_TIMEOUT_S = 30.0
# a charger's stop is put on a road no further off than this (Valhalla's search_cutoff, metres)
CHARGER_CUTOFF_M = 300
# Valhalla's maneuver type "take the ferry"
FERRY_ENTER = 28
# how much the distance weighs against the time (Valhalla's use_distance, 0..1) for the kinds of route that
# weigh it: 0.33 is half a minute per kilometre (choices.MIN_PER_KM). The shortest is not asked with 1.0 nor
# with "shortest": those lead over farm tracks for a few metres less (Mate Navi L-081)
BY_DISTANCE = {"best": 0.33, "short": 0.9}
# what the driver can avoid, and the costing value that does it
AVOID = {"ferries": ("use_ferry", 0.0), "motorways": ("use_highways", 0.0), "tolls": ("use_tolls", 0.0),
         "borders": ("country_crossing_penalty", 3600)}


class HttpError(IOError):
    """An answer other than 2xx, with the server's own words where it gave any."""

    def __init__(self, status, body=""):
        self.status = status
        self.body = body or ""
        words = self.body[:160]
        try:
            j = json.loads(self.body)
            if isinstance(j, dict) and ("error" in j or "error_code" in j):
                words = "error %s: %s" % (j.get("error_code"), j.get("error"))
        except ValueError:
            pass
        super().__init__("HTTP %d%s" % (status, (" - " + words) if words else ""))


class NotConfigured(RuntimeError):
    pass


def default_http(url, body=None, timeout=ROUTE_TIMEOUT_S):
    """GET [url], or POST [body] (JSON text) to it; the answer as text."""
    data = body.encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode("utf-8", "replace")
        except Exception:
            text = ""
        raise HttpError(e.code, text) from None


def configured_url():
    """The map server of the configuration (config.VALHALLA_URL)."""
    import config
    url = (getattr(config, "VALHALLA_URL", "") or "").strip().rstrip("/")
    if not url:
        raise NotConfigured("no map server: VALHALLA_URL is not set")
    return url


def check_url(base_url):
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise NotConfigured("no map server: VALHALLA_URL is not set")
    return url


def route_request(points, kind="fast", charger_points=(), language=None, avoid=(), alternates=0, through=()):
    """The request for a route over [points] ((lat, lon), start first, destination last). A planned charger
    ([charger_points]: indexes of [points]) only on a road right by it, and never the motorway or a fast
    road beside it ("Ich wurde an der Ladestation vorbei navigiert … die Route ging einfach die Autobahn
    weiter geradeaus"): put on the carriageway, the stop is a point the route drives by at full speed.
    The economical route is reckoned with a top speed of 120, so it stays on the motorway instead of
    crawling over country roads ("sparsam soll nicht bewirken dass er über land kriechen will").
    [avoid]: keys of AVOID. [alternates]: so many other routes besides. [through]: points to drive through
    without a stop, each with the index of the point it comes before (direction.anchors)."""
    chargers = set(charger_points)
    locs = []
    for i, p in enumerate(points):
        loc = {"lat": p[0], "lon": p[1], "type": "break"}
        if i in chargers:
            loc["search_cutoff"] = CHARGER_CUTOFF_M
            loc["search_filter"] = {"max_road_class": "primary"}
        for k, p2 in through:
            if k == i:
                locs.append({"lat": p2[0], "lon": p2[1], "type": "through"})
        locs.append(loc)
    directions = {"units": "kilometers"}
    if language:
        directions["language"] = language
    body = {"locations": locs, "costing": "auto", "directions_options": directions}
    auto = {AVOID[a][0]: AVOID[a][1] for a in AVOID if a in avoid}
    if kind == "eco":
        auto["top_speed"] = 120
    if kind in BY_DISTANCE:
        auto["use_distance"] = BY_DISTANCE[kind]
    if auto:
        body["costing_options"] = {"auto": auto}
    if alternates:
        body["alternates"] = alternates
    return body


def parse_route(text):
    """Valhalla's answer as a route dict (see the module's description)."""
    data = json.loads(text) if isinstance(text, str) else text
    trip = data.get("trip") if isinstance(data, dict) else None
    if not isinstance(trip, dict) or not trip.get("legs"):
        raise ValueError("no route in the answer")
    points = []
    steps = []
    legs = []
    for leg in trip["legs"]:
        shape = decode6(leg.get("shape") or "")
        # each leg starts where the last one ended
        points.extend(shape[1:] if points and shape and shape[0] == points[-1] else shape)
        for m in leg.get("maneuvers") or []:
            steps.append({"distance_m": float(m.get("length") or 0.0) * 1000.0, "duration_s": float(m.get("time") or 0.0),
                          "instruction": m.get("instruction") or "",
                          "ferry": m.get("type") == FERRY_ENTER or m.get("travel_type") == "ferry" or bool(m.get("ferry"))})
        s = leg.get("summary") or {}
        legs.append({"distance_m": float(s.get("length") or 0.0) * 1000.0, "duration_s": float(s.get("time") or 0.0)})
    s = trip.get("summary") or {}
    return {"points": points,
            "distance_m": float(s.get("length") or 0.0) * 1000.0 if s.get("length") is not None else sum(x["distance_m"] for x in legs),
            "duration_s": float(s.get("time") or 0.0) if s.get("time") is not None else sum(x["duration_s"] for x in legs),
            "steps": steps, "legs": legs}


def parse_routes(text):
    """Every route of the answer: the first, then its alternatives (those that can be read)."""
    data = json.loads(text) if isinstance(text, str) else text
    out = [parse_route(data)]
    for a in data.get("alternates") or []:
        try:
            out.append(parse_route(a))
        except ValueError:
            continue
    return out


def route(base_url, points, kind="fast", charger_points=(), http=None, language=None, timeout=ROUTE_TIMEOUT_S,
          avoid=(), through=()):
    """One route of [kind] ("fast", "eco", "best", "short") over [points]."""
    http = http or default_http
    body = json.dumps(route_request(points, kind, charger_points, language, avoid, through=through))
    return parse_route(http(check_url(base_url) + "/route", body, timeout))


def routes(base_url, points, kind="fast", http=None, language=None, timeout=ROUTE_TIMEOUT_S, avoid=(), alternates=0):
    """The route of [kind] over [points] and up to [alternates] others."""
    http = http or default_http
    body = json.dumps(route_request(points, kind, (), language, avoid, alternates))
    return parse_routes(http(check_url(base_url) + "/route", body, timeout))


def time_at(route, at_m):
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
