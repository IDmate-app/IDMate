"""Route planner (L-017): a trip with its charging stops, planned on the server
the way Mate Navi plans it in the car (routeplan, a port of its planner) - the
route over IDmate's own Valhalla, the car's own consumption model and level,
heights, weather and the speed worth driving per stretch. A plan can be sent
to the display app: Mate takes route and stops over in the car.

Pages: /route. JSON: /api/route/search, /api/route/reverse, /api/route/plan,
/api/route/send. The display app fetches what was sent through the read API
(/api/v1/route-plan) and sends its own places there (/api/v1/places, L-018):
the tab offers them beside IDmate's.
"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import config
from flask import Blueprint, jsonify, render_template, request
from flask_login import login_required

from app import _vehicle_state, active_vehicle, get_db, log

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
# Defaults as Mate Navi's (Settings): least level at a charger and at the destination, charged up to.
DEFAULT_RULES = {"at_charger": 10.0, "at_destination": 15.0, "charge_up_to": 80.0, "min_kw": 100}

_last_search = [0.0]


def _turn():
    """The public Nominatim takes at most one request a second (search and reverse share it)."""
    wait = 1.1 - (time.time() - _last_search[0])
    if wait > 0:
        time.sleep(wait)
    _last_search[0] = time.time()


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
    finally:
        db.close()
    return render_template("route.html", soc=soc, car_pos=pos, places=places, mate=mate, rules=DEFAULT_RULES,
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


def _search(q):
    """Places for [q]: an own Photon when set, else Nominatim (at most one request a second)."""
    if config.PHOTON_URL:
        url = config.PHOTON_URL + "/api?" + urllib.parse.urlencode({"q": q, "limit": SEARCH_MAX, "lang": "de"})
        req = urllib.request.Request(url, headers={"User-Agent": config.GEOCODE_USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        out = []
        for f in data.get("features", []):
            p = f.get("properties", {})
            lon, lat = f["geometry"]["coordinates"]
            line2 = ", ".join(x for x in (" ".join(y for y in (p.get("street"), p.get("housenumber")) if y),
                                          " ".join(y for y in (p.get("postcode"), p.get("city")) if y)) if x)
            out.append({"name": p.get("name") or line2 or p.get("city") or "?", "detail": line2, "lat": lat, "lon": lon})
        return out
    _turn()
    base = config.GEOCODE_URL.rsplit("/", 1)[0] + "/search"
    url = base + "?" + urllib.parse.urlencode({"q": q, "format": "jsonv2", "limit": SEARCH_MAX, "addressdetails": 1})
    req = urllib.request.Request(url, headers={"User-Agent": config.GEOCODE_USER_AGENT})
    if "openstreetmap.org" in base:
        import api_usage
        api_usage.count("nominatim")
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.loads(r.read())
    return [{"name": d.get("name") or d.get("display_name", "?").split(",")[0], "detail": d.get("display_name", ""),
             "lat": float(d["lat"]), "lon": float(d["lon"])} for d in data]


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


@route_bp.route("/api/route/plan", methods=["POST"])
@login_required
def plan():
    if not config.VALHALLA_URL:
        return jsonify({"error": "no_valhalla"}), 503
    body = request.get_json(silent=True) or {}
    db = get_db()
    try:
        v = active_vehicle(db)
        if v is None:
            return jsonify({"error": "no_vehicle"}), 400
        car, soc_now = car_for(db, v)
        start = _point(body.get("from")) or _car_position(v["device"])
        dest = _point(body.get("to"))
        if not start or not dest:
            return jsonify({"error": "no_places"}), 400
        try:
            soc = float(body.get("soc")) if body.get("soc") not in (None, "") else soc_now
        except (TypeError, ValueError):
            soc = soc_now
        if soc is None:
            return jsonify({"error": "no_soc"}), 400
        rules = dict(DEFAULT_RULES)
        for k in ("at_charger", "at_destination", "charge_up_to"):
            if body.get(k) not in (None, ""):
                try:
                    rules[k] = max(0.0, min(100.0, float(body[k])))
                except (TypeError, ValueError):
                    pass
        via = [p for p in (_point(x) for x in (body.get("via") or [])) if p]
        import routeplan
        t0 = time.monotonic()
        result = routeplan.plan_trip(start, dest, soc_percent=max(1.0, min(100.0, soc)), car=car, rules=rules, via=via,
                                     kind="eco" if body.get("kind") == "eco" else "fast",
                                     valhalla_url=config.VALHALLA_URL,
                                     use_weather=bool(body.get("weather", True)), use_heights=bool(body.get("heights", True)),
                                     speed_advice=bool(body.get("speed", True)))
        log.info("route: planned %.0f km, %d stop(s), %.0f %% at the end, %.1f s",
                 (result.get("route") or {}).get("distance_m", 0) / 1000, len(result.get("stops") or []),
                 result.get("arrive_pct") or 0, time.monotonic() - t0)
        req = {"from": {"lat": start[0], "lon": start[1], "name": (body.get("from") or {}).get("name") if isinstance(body.get("from"), dict) else None},
               "to": {"lat": dest[0], "lon": dest[1], "name": (body.get("to") or {}).get("name")},
               "via": [{"lat": p[0], "lon": p[1]} for p in via], "soc": soc, "rules": rules, "kind": body.get("kind") or "fast"}
        cur = db.execute("INSERT INTO route_plans (vehicle_id, created_at, request, result) VALUES (?, ?, ?, ?)",
                         (v["id"], _now_iso(), json.dumps(req), json.dumps(result)))
        plan_id = cur.lastrowid
        db.execute("DELETE FROM route_plans WHERE vehicle_id = ? AND id NOT IN "
                   "(SELECT id FROM route_plans WHERE vehicle_id = ? ORDER BY id DESC LIMIT ?)", (v["id"], v["id"], KEEP_PLANS))
        db.commit()
        return jsonify({"id": plan_id, "request": req, **result})
    except Exception as e:
        log.exception("route: plan failed")
        return jsonify({"error": "plan", "detail": str(e)[:200]}), 502
    finally:
        db.close()


@route_bp.route("/api/route/send", methods=["POST"])
@login_required
def send():
    """The plan [id] for the car: the display app (Mate) takes it over at the next start of its navigation."""
    body = request.get_json(silent=True) or {}
    db = get_db()
    try:
        v = active_vehicle(db)
        if v is None:
            return jsonify({"error": "no_vehicle"}), 400
        row = db.execute("SELECT id FROM route_plans WHERE id = ? AND vehicle_id = ?", (body.get("id"), v["id"])).fetchone()
        if row is None:
            return jsonify({"error": "not_found"}), 404
        # one plan for the car at a time
        db.execute("UPDATE route_plans SET sent_at = NULL WHERE vehicle_id = ? AND taken_at IS NULL", (v["id"],))
        db.execute("UPDATE route_plans SET sent_at = ?, taken_at = NULL WHERE id = ?", (_now_iso(), row["id"]))
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()


def sent_plan(db, vehicle_id):
    """The plan sent to the car and not yet taken over, at most SENT_KEEP_H old (read API)."""
    row = db.execute("SELECT * FROM route_plans WHERE vehicle_id = ? AND sent_at IS NOT NULL AND taken_at IS NULL "
                     "ORDER BY sent_at DESC LIMIT 1", (vehicle_id,)).fetchone()
    if row is None:
        return None
    try:
        sent = datetime.strptime(row["sent_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if (datetime.now(timezone.utc) - sent).total_seconds() > SENT_KEEP_H * 3600:
        return None
    return row
