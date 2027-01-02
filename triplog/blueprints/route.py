"""Route planner (L-017): a trip with its charging stops, planned on the server
the way Mate Navi plans it in the car (routeplan, a port of its planner) - the
route over IDmate's own Valhalla, the car's own consumption model and level,
heights, weather and the speed worth driving per stretch. A plan can be sent
to the display app: Mate takes route and stops over in the car.

Since L-036 as Mate Navi offers it before the start: up to three routes to choose
from, each with its own stops, the favourite charging networks, what to avoid, the
driving style, other chargers for a stop; what the page is set to is kept per
vehicle (route_prefs).

Pages: /route. JSON: /api/route/search, /api/route/reverse, /api/route/prefs,
/api/route/plan, /api/route/plan/<id>/way/<n>, /api/route/send. The display app
fetches what was sent through the read API (/api/v1/route-plan) and sends its own
places there (/api/v1/places, L-018): the tab offers them beside IDmate's.
"""
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone

import config
import route_prefs
from flask import Blueprint, jsonify, render_template, request
from flask_login import login_required

from app import _vehicle_state, active_vehicle, get_db, log
from input_checks import integer

route_bp = Blueprint("route", __name__)

# A plan sent to the car is taken over within this many hours, then it is stale.
SENT_KEEP_H = 24
# Plans kept per vehicle (the newest).
KEEP_PLANS = 30
SEARCH_MAX = 8
# Mate's places (L-018): at most this many lists and places, names and addresses this long.
MATE_CATEGORIES_MAX = 50
MATE_PLACES_MAX = 500
MATE_NAME_MAX = 100
MATE_ADDRESS_MAX = 200
# The driver's own stops and the chargers chosen or taken out: at most this many; a start at most this far ahead.
VIA_MAX = 8
STOPS_MAX = 20
DEPART_MAX_S = 14 * 86400
# The points of a route's line for choosing and in the database.
DB_LINE_POINTS = 1500

_last_search = [0.0]
_search_lock = threading.Lock()


def _turn():
    """The public Nominatim takes at most one request a second (search and reverse share it)."""
    with _search_lock:
        wait = 1.1 - (time.monotonic() - _last_search[0])
        if 0 < wait <= 1.1:
            time.sleep(wait)
        _last_search[0] = time.monotonic()


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _car_position(device):
    st = _vehicle_state(device) if device else {}
    lat, lon = st.get("lat"), st.get("lon")
    return (lat, lon) if lat is not None and lon is not None else None


def car_for(db, v):
    """The car as the planner takes it: IDmate's own consumption model by speed
    (the one the dashboard's range uses), its learned capacity, the outside
    temperature and the level of now."""
    from blueprints.readapi import _energy_model
    m = {}
    try:
        m = _energy_model(db, v) or {}
    except Exception:                       # no model yet: the plain physics
        log.exception("route: energy model")
    model = (v["model"] or "").lower() if "model" in v.keys() else ""
    cap = m.get("capacity")
    car = {
        "capacity_wh": int(cap * 1000) if cap else (77_000 if "pro" in model and "pro s" not in model else 86_000),
        "gtx": "gtx" in model,
        "outside_c": m.get("t_ext", 15.0),
        "curve": [[c["v"], c["kwh100"]] for c in m.get("consumption", [])] or None,
        "recent_factor": 1.0,
    }
    st = _vehicle_state(v["device"]) if v["device"] else {}
    return car, st.get("soc")


@route_bp.route("/route")
@login_required
def route_page():
    db = get_db()
    try:
        v = active_vehicle(db)
        soc = None
        pos = None
        if v is not None:
            st = _vehicle_state(v["device"]) if v["device"] else {}
            soc = st.get("soc")
            pos = _car_position(v["device"])
        places = [dict(r) for r in db.execute(
            "SELECT name, lat, lon, category FROM locations ORDER BY name").fetchall()]
        mate = mate_places(db, v["id"]) if v is not None else None
        prefs = route_prefs.load(db, v["id"]) if v is not None else route_prefs.clean(None)
        nets = route_prefs.networks(db)
    finally:
        db.close()
    return render_template("route.html", soc=soc, car_pos=pos, places=places, mate=mate, prefs=prefs, networks=nets, speeds=route_prefs.SPEEDS,
                           planner_ready=bool(config.VALHALLA_URL))


def _text(v, most):
    return v.strip()[:most] if isinstance(v, str) else ""


def clean_places(body):
    """Mate's places as the read API takes them (L-018), checked and cut to size; None when it is no such list.
    {"categories": [{"id", "name"}], "places": [{"name", "address", "lat", "lon", "category", "home", "pinned", "uses"}]}"""
    if not isinstance(body, dict) or not isinstance(body.get("places"), list):
        return None
    cats = []
    for c in (body.get("categories") or [])[:MATE_CATEGORIES_MAX]:
        if isinstance(c, dict) and _text(c.get("id"), 40) and _text(c.get("name"), MATE_NAME_MAX):
            cats.append({"id": _text(c["id"], 40), "name": _text(c["name"], MATE_NAME_MAX)})
    places = []
    for p in body["places"][:MATE_PLACES_MAX]:
        at = _point(p)
        name = _text(p.get("name"), MATE_NAME_MAX) if isinstance(p, dict) else ""
        if not at or not name:
            continue
        try:
            uses = max(0, min(10000, int(p.get("uses") or 0)))
        except (TypeError, ValueError):
            uses = 0
        places.append({"name": name, "address": _text(p.get("address"), MATE_ADDRESS_MAX), "lat": at[0], "lon": at[1],
                       "category": _text(p.get("category"), 40), "home": p.get("home") is True,
                       "pinned": p.get("pinned") is True, "uses": uses})
    return {"categories": cats, "places": places}


def save_mate_places(db, vehicle_id, clean):
    db.execute("INSERT OR REPLACE INTO mate_places (vehicle_id, updated_at, data) VALUES (?, ?, ?)",
               (vehicle_id, _now_iso(), json.dumps(clean)))
    db.commit()


def mate_places(db, vehicle_id):
    """The places Mate sent for the vehicle, for the tab: home first, then the pinned ones, then by how often used
    lately, then A-Z; the lists in Mate's order, only those with places. None while Mate sent none."""
    row = db.execute("SELECT updated_at, data FROM mate_places WHERE vehicle_id = ?", (vehicle_id,)).fetchone()
    if row is None:
        return None
    try:
        d = json.loads(row["data"])
    except ValueError:
        return None
    places = sorted(d.get("places") or [], key=lambda p: (not p.get("home"), not p.get("pinned"), -(p.get("uses") or 0),
                                                           (p.get("name") or "").casefold()))
    used = {p.get("category") for p in places}
    return {"updated_at": row["updated_at"], "places": places,
            "categories": [c for c in d.get("categories") or [] if c.get("id") in used]}


def _short_address(text):
    """The geocoder's "DE - 12345 Stadt - Straße 1" as "Straße 1, 12345 Stadt"."""
    parts = [x.strip() for x in (text or "").split(" - ") if x.strip()]
    if len(parts) > 1 and len(parts[0]) == 2 and parts[0].isupper():
        parts = parts[1:]
    return ", ".join(reversed(parts))


def _found(name, street, house, town, more, lat, lon):
    """A place found, as the tab's list and its fields show it: by its name with the address below, a house or a
    street by its address ("Musterstraße 5, 12345 Musterstadt") - a house has no name, the services give it the
    number alone (I-024)."""
    line = " ".join(x for x in (street, house) if x) if street else ""
    address = ", ".join(x for x in (line, town) if x)
    if not name or name in (house, street):
        return {"name": address or name or more or "?", "detail": more if address else "", "lat": lat, "lon": lon}
    return {"name": name, "detail": address if line else more or address, "lat": lat, "lon": lon}


def _photon_place(f):
    p = f.get("properties", {})
    lon, lat = f["geometry"]["coordinates"]
    city = p.get("city") or ""
    # a house of a village without street names stands by the village's
    street = p.get("street") or (p.get("locality") or p.get("district") or city if p.get("housenumber") else "")
    return _found(p.get("name"), street, p.get("housenumber"), " ".join(x for x in (p.get("postcode"), city) if x),
                  ", ".join(x for x in (p.get("state"), p.get("country")) if x), lat, lon)


def _nominatim_place(d):
    a = d.get("address") or {}
    city = next((a[k] for k in ("city", "town", "village", "municipality", "hamlet") if a.get(k)), "")
    house = a.get("house_number")
    street = a.get("road") or a.get("pedestrian") or (
        a.get("hamlet") or a.get("village") or a.get("suburb") or city if house else "")
    return _found(d.get("name"), street, house, " ".join(x for x in (a.get("postcode"), city) if x),
                  ", ".join(x for x in (a.get("state"), a.get("country")) if x) if street and d.get("name") in (None, "", house, street)
                  else d.get("display_name", ""), float(d["lat"]), float(d["lon"]))


def _search(q):
    """Places for [q]: an own Photon when set, else Nominatim (at most one request a second)."""
    if config.PHOTON_URL:
        url = config.PHOTON_URL + "/api?" + urllib.parse.urlencode({"q": q, "limit": SEARCH_MAX, "lang": "de"})
        req = urllib.request.Request(url, headers={"User-Agent": config.GEOCODE_USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        return [_photon_place(f) for f in data.get("features", [])]
    _turn()
    base = config.GEOCODE_URL.rsplit("/", 1)[0] + "/search"
    url = base + "?" + urllib.parse.urlencode({"q": q, "format": "jsonv2", "limit": SEARCH_MAX, "addressdetails": 1})
    req = urllib.request.Request(url, headers={"User-Agent": config.GEOCODE_USER_AGENT})
    if "openstreetmap.org" in base:
        import api_usage
        api_usage.count("nominatim")
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    return [_nominatim_place(d) for d in data]


@route_bp.route("/api/route/search")
@login_required
def search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 3:
        return jsonify({"items": []})
    try:
        return jsonify({"items": _search(q)})
    except Exception as e:
        log.warning("route: search failed: %s", e)
        return jsonify({"items": [], "error": "search"}), 502


@route_bp.route("/api/route/reverse")
@login_required
def reverse():
    """The address of a point pressed long on the tab's map (L-018), for the destination's name. Empty when unknown."""
    at = _point({"lat": request.args.get("lat"), "lon": request.args.get("lon")})
    if not at:
        return jsonify({"name": ""}), 400
    try:
        import geocoder
        if "openstreetmap.org" in config.GEOCODE_URL:
            _turn()
        name, _cc = geocoder.reverse_geocode(at[0], at[1])
    except Exception as e:
        log.warning("route: reverse geocoding failed: %s", e)
        name = ""
    return jsonify({"name": _short_address(name)})


def _point(d):
    if not isinstance(d, dict):
        return None
    try:
        lat, lon = float(d["lat"]), float(d["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


class Trip:
    """A trip just planned, kept for the other routes to choose from and for changes of its stops."""

    def __init__(self, vehicle_id, start, dest, args, req, ways):
        self.vehicle_id = vehicle_id
        self.start = start
        self.dest = dest
        self.args = args
        self.req = req
        self.ways = [{"kind": k, "route": r, "result": None, "take": [], "skip": []} for k, r in ways]

    def plan(self, n, take=(), skip=()):
        """Way [n] with its charging stops, kept to those chosen ([take]) and without those taken out ([skip])."""
        import routeplan
        w = self.ways[n]
        if w["result"] is None or w["take"] != take or w["skip"] != skip:
            t0 = time.monotonic()
            r = routeplan.plan_trip(self.start, self.dest, base=w["route"], kind=w["kind"], take=take, skip=skip, **self.args)
            w["result"], w["take"], w["skip"] = r, take, skip
            log.info("route: %s planned, %.0f km, %d stop(s), %.0f %% at the end, %.1f s", w["kind"],
                     (r.get("route") or {}).get("distance_m", 0) / 1000, len(r.get("stops") or []), r.get("arrive_pct") or 0,
                     time.monotonic() - t0)
        return w["result"]

    def figures(self):
        """Each way's length, time and names - with the charging stops once all of them are planned."""
        from routeplan import choices
        full = all(w["result"] for w in self.ways)
        km = [((w["result"]["route"] if full else w["route"])["distance_m"] or 0) / 1000 for w in self.ways]
        mins = [w["result"]["trip_min"] if full else w["route"]["duration_s"] / 60 for w in self.ways]
        names = choices.roles(km, mins)
        idle = choices.idle([choices.Way.of(w["route"]) for w in self.ways], names, mins) if full else [False] * len(km)
        return [{"kind": w["kind"], "roles": r, "km": round(k, 1), "min": round(m, 1), "planned": w["result"] is not None, "idle": x}
                for w, r, k, m, x in zip(self.ways, names, km, mins, idle)]


# plan id -> Trip, the newest last; only what the page is working on
_trips = OrderedDict()
_trips_lock = threading.Lock()
TRIPS_KEEP = 8


def _trip(db, plan_id):
    """The trip [plan_id] of the active vehicle, None when it is no longer kept."""
    v = active_vehicle(db)
    with _trips_lock:
        t = _trips.get(plan_id)
    return t if t is not None and v is not None and t.vehicle_id == v["id"] else None


def _number(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _named(d, at):
    return {"lat": at[0], "lon": at[1], "name": _text(d.get("name"), MATE_NAME_MAX) or None if isinstance(d, dict) else None}


def _lines_for_db(result):
    """The plan as kept: its line thinned - the car gets a few hundred points of it - and without what only the
    page's map shows."""
    from routeplan import thin
    return {**{k: v for k, v in result.items() if k not in ("stations", "networks")}, "route": {**result["route"], "points": thin(result["route"]["points"], DB_LINE_POINTS)}}


@route_bp.route("/api/route/prefs", methods=["POST"])
@login_required
def prefs_save():
    """What the page is set to, kept for the vehicle (route_prefs)."""
    db = get_db()
    try:
        v = active_vehicle(db)
        if v is None:
            return jsonify({"error": "no_vehicle"}), 400
        p = route_prefs.clean(request.get_json(silent=True), route_prefs.load(db, v["id"]))
        route_prefs.save(db, v["id"], p)
        return jsonify({"ok": True, "prefs": p})
    finally:
        db.close()


@route_bp.route("/api/route/plan", methods=["POST"])
@login_required
def plan():
    """The routes to choose from, the first of them with its charging stops; the page asks for the others
    after it (/api/route/plan/<id>/way/<n>)."""
    if not config.VALHALLA_URL:
        return jsonify({"error": "no_valhalla"}), 503
    body = request.get_json(silent=True) or {}
    db = get_db()
    try:
        v = active_vehicle(db)
        if v is None:
            return jsonify({"error": "no_vehicle"}), 400
        car, soc_now = car_for(db, v)
        start = _point(body.get("from")) or (_car_position(v["device"]) if not body.get("from") else None)
        dest = _point(body.get("to"))
        if not start or not dest:
            return jsonify({"error": "no_places"}), 400
        soc = _number(body.get("soc"))
        soc = soc_now if soc is None else soc
        if soc is None:
            return jsonify({"error": "no_soc"}), 400
        prefs = route_prefs.clean(body.get("settings"), route_prefs.load(db, v["id"]))
        stops = [(x, p) for x, p in ((x, _point(x)) for x in (body.get("via") or [])[:VIA_MAX]) if p]
        via = [p for _, p in stops]
        # a later start: the weather of then, the clock times from then
        depart = _number(body.get("depart"))
        now = time.time()
        depart = min(depart, now + DEPART_MAX_S) if depart is not None and depart > now + 60 else None
        import routeplan
        notes = []
        ways = routeplan.choose(start, dest, via=via, avoid=prefs["avoid"], valhalla_url=config.VALHALLA_URL, notes=notes)
        rules = route_prefs.rules(prefs)
        args = {"soc_percent": max(1.0, min(100.0, soc)), "car": car, "rules": rules, "via": via,
                "valhalla_url": config.VALHALLA_URL, "use_weather": prefs["weather"], "use_heights": prefs["heights"],
                "speed_advice": prefs["speed"], "avoid": prefs["avoid"], "style": prefs["style"], "speed_kmh": prefs["kmh"],
                "now": depart}
        req = {"from": _named(body.get("from"), start), "to": _named(body.get("to"), dest),
               "via": [_named(x, p) for x, p in stops], "soc": soc, "rules": rules, "kind": ways[0][0], "avoid": prefs["avoid"],
               "style": prefs["style"], "kmh": prefs["kmh"],
               "depart": datetime.fromtimestamp(depart, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if depart else None}
        trip = Trip(v["id"], start, dest, args, req, ways)
        first = trip.plan(0, [], [])
        log.info("route: %s", "; ".join(notes))
        cur = db.execute("INSERT INTO route_plans (vehicle_id, created_at, request, result) VALUES (?, ?, ?, ?)",
                         (v["id"], _now_iso(), json.dumps(req), json.dumps(_lines_for_db(first))))
        plan_id = cur.lastrowid
        db.execute("DELETE FROM route_plans WHERE vehicle_id = ? AND id NOT IN "
                   "(SELECT id FROM route_plans WHERE vehicle_id = ? ORDER BY id DESC LIMIT ?)", (v["id"], v["id"], KEEP_PLANS))
        db.commit()
        with _trips_lock:
            _trips[plan_id] = trip
            while len(_trips) > TRIPS_KEEP:
                _trips.popitem(last=False)
        out = trip.figures()
        for c, w in zip(out, trip.ways):
            c["line"] = routeplan.thin(w["route"]["points"], DB_LINE_POINTS)
        return jsonify({"id": plan_id, "request": req, "choices": out, "plan": first})
    except Exception as e:
        log.exception("route: plan failed")
        return jsonify({"error": "plan", "detail": str(e)[:200]}), 502
    finally:
        db.close()


@route_bp.route("/api/route/plan/<int:plan_id>/way/<int:n>", methods=["POST"])
@login_required
def plan_way(plan_id, n):
    """Route [n] of the plan with its charging stops. {"take": [places of chargers to stop at], "skip": [not to]}."""
    body = request.get_json(silent=True) or {}
    db = get_db()
    try:
        trip = _trip(db, plan_id)
        if trip is None:
            return jsonify({"error": "gone"}), 410
        if n >= len(trip.ways):
            return jsonify({"error": "not_found"}), 404
        take, skip = ([p for p in (_point(x) for x in (body.get(k) or [])[:STOPS_MAX]) if p] for k in ("take", "skip"))
        result = trip.plan(n, take, skip)
        return jsonify({"id": plan_id, "n": n, "choices": trip.figures(), "plan": result})
    except Exception as e:
        log.exception("route: plan of way %d failed", n)
        return jsonify({"error": "plan", "detail": str(e)[:200]}), 502
    finally:
        db.close()


@route_bp.route("/api/route/send", methods=["POST"])
@login_required
def send():
    """The plan [id], its route [way], for the car: the display app (Mate) takes it over at the next start of its
    navigation."""
    body = request.get_json(silent=True) or {}
    db = get_db()
    try:
        v = active_vehicle(db)
        if v is None:
            return jsonify({"error": "no_vehicle"}), 400
        row = db.execute("SELECT id FROM route_plans WHERE id = ? AND vehicle_id = ?", (integer(body.get("id")), v["id"])).fetchone()
        if row is None:
            return jsonify({"error": "not_found"}), 404
        n = body.get("way", 0)
        trip = _trip(db, row["id"])
        way = trip.ways[n] if trip is not None and isinstance(n, int) and 0 <= n < len(trip.ways) else None
        if way is None or way["result"] is None:
            return jsonify({"error": "gone"}), 410
        db.execute("UPDATE route_plans SET request = ?, result = ? WHERE id = ?",
                   (json.dumps({**trip.req, "kind": way["kind"]}), json.dumps(_lines_for_db(way["result"])), row["id"]))
        # one plan for the car at a time
        db.execute("UPDATE route_plans SET sent_at = NULL WHERE vehicle_id = ? AND taken_at IS NULL", (v["id"],))
        db.execute("UPDATE route_plans SET sent_at = ?, taken_at = NULL WHERE id = ?", (_now_iso(), row["id"]))
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()


def _when(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def sent_plan(db, vehicle_id):
    """The plan sent to the car and not yet taken over, until SENT_KEEP_H after it was sent or, for a later
    start, after that (read API)."""
    row = db.execute("SELECT * FROM route_plans WHERE vehicle_id = ? AND sent_at IS NOT NULL AND taken_at IS NULL "
                     "ORDER BY sent_at DESC LIMIT 1", (vehicle_id,)).fetchone()
    if row is None:
        return None
    sent = _when(row["sent_at"])
    if sent is None:
        return None
    try:
        depart = _when(json.loads(row["request"]).get("depart"))
    except ValueError:
        depart = None
    counts_from = max(sent, depart) if depart else sent
    return row if (datetime.now(timezone.utc) - counts_from).total_seconds() <= SENT_KEEP_H * 3600 else None
