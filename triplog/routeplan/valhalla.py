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


def route_request(points, kind="fast", charger_points=(), language=None):
    """The request for a route over [points] ((lat, lon), start first, destination last). A planned charger
    ([charger_points]: indexes of [points]) only on a road right by it, and never the motorway or a fast
    road beside it ("Ich wurde an der Ladestation vorbei navigiert … die Route ging einfach die Autobahn
    weiter geradeaus"): put on the carriageway, the stop is a point the route drives by at full speed.
    The economical route is reckoned with a top speed of 120, so it stays on the motorway instead of
    crawling over country roads ("sparsam soll nicht bewirken dass er über land kriechen will")."""
    chargers = set(charger_points)
    locs = []
    for i, p in enumerate(points):
        loc = {"lat": p[0], "lon": p[1], "type": "break"}
        if i in chargers:
            loc["search_cutoff"] = CHARGER_CUTOFF_M
            loc["search_filter"] = {"max_road_class": "primary"}
        locs.append(loc)
    directions = {"units": "kilometers"}
    if language:
        directions["language"] = language
    body = {"locations": locs, "costing": "auto", "directions_options": directions}
    if kind == "eco":
        body["costing_options"] = {"auto": {"top_speed": 120}}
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


def route(base_url, points, kind="fast", charger_points=(), http=None, language=None, timeout=ROUTE_TIMEOUT_S):
    """One route of [kind] ("fast" or "eco") over [points]."""
    http = http or default_http
    body = json.dumps(route_request(points, kind, charger_points, language))
    return parse_route(http(check_url(base_url) + "/route", body, timeout))
