"""What the route planner is set to (L-036), kept per vehicle: the levels, the favourite charging networks,
what the route avoids, how it is driven. The page sends the same form with each plan, so a trip can go by
something else than what is kept.
"""
import json
from datetime import datetime, timezone

from routeplan.chargers import NETWORKS, network_of
from routeplan.speed import STYLES
from routeplan.valhalla import AVOID

# which chargers a trip takes: the favourites (others only where they do not reach), rather the favourites, any
STATIONS = ("only", "prefer", "all")
SPEEDS = (110, 120, 130, 140, 150)
DEFAULTS = {"at_charger": 10, "at_destination": 15, "charge_up_to": 80, "min_kw": 100, "min_minutes": 0,
            "favorites": [], "off": [], "stations": "only", "avoid": [], "style": "optimal", "kmh": None,
            "weather": True, "heights": True, "speed": True}
LIMITS = {"at_charger": (0, 50), "at_destination": (0, 100), "charge_up_to": (30, 100), "min_kw": (50, 350),
          "min_minutes": (0, 60)}
IDS = [n.id for n in NETWORKS]
# those at home in Denmark, the biggest first: a group of their own in the list
DANISH = ("clever", "norlys", "ok", "circlek", "q8", "ewii", "unox", "spirii", "eviny", "monta")


def clean(given, kept=None):
    """[given] checked; what it lacks or has wrong as [kept] has it (default: DEFAULTS)."""
    out = {**DEFAULTS, **(kept or {})}
    d = given if isinstance(given, dict) else {}
    for k, (lo, hi) in LIMITS.items():
        v = d.get(k)
        if v in (None, "") or isinstance(v, bool):
            continue
        try:
            out[k] = int(round(max(lo, min(hi, float(v)))))
        except (TypeError, ValueError, OverflowError):
            pass
    for k, allowed in (("favorites", IDS), ("off", IDS), ("avoid", list(AVOID))):
        if isinstance(d.get(k), list):
            out[k] = [x for x in allowed if x in d[k]]
    for k, allowed in (("stations", STATIONS), ("style", tuple(STYLES))):
        if d.get(k) in allowed:
            out[k] = d[k]
    if "kmh" in d:
        out["kmh"] = d["kmh"] if d["kmh"] in SPEEDS and not isinstance(d["kmh"], bool) else None
    for k in ("weather", "heights", "speed"):
        if isinstance(d.get(k), bool):
            out[k] = d[k]
    return out


def load(db, vehicle_id):
    row = db.execute("SELECT data FROM route_prefs WHERE vehicle_id = ?", (vehicle_id,)).fetchone()
    try:
        return clean(json.loads(row["data"]) if row else None)
    except ValueError:
        return clean(None)


def save(db, vehicle_id, prefs):
    db.execute("INSERT OR REPLACE INTO route_prefs (vehicle_id, updated_at, data) VALUES (?, ?, ?)",
               (vehicle_id, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), json.dumps(prefs)))
    db.commit()


def rules(prefs):
    """The charging rules of the planner (routeplan.planner.rules_from_dict)."""
    wanted = [] if prefs["stations"] == "all" else [x for x in prefs["favorites"] if x not in prefs["off"]]
    return {**{k: float(prefs[k]) for k in ("at_charger", "at_destination", "charge_up_to", "min_minutes")},
            "min_kw": prefs["min_kw"], "preferred": wanted, "only": prefs["stations"] == "only" and bool(wanted)}


def networks(db):
    """The networks to choose favourites from: those charged at, the most often first, then the Danish ones by
    their size, then the others by name."""
    used = {}
    for r in db.execute(
            "SELECT COALESCE(op.name, NULLIF(cl.operator, ''), cs.location_name) AS who, COUNT(*) AS n FROM charge_sessions cs "
            "LEFT JOIN charge_locations cl ON cl.name = cs.location_name LEFT JOIN operators op ON op.id = cl.operator_id "
            "WHERE cs.is_external = 1 GROUP BY who").fetchall():
        who = r["who"] or ""
        net = who if who in IDS else network_of(who)
        if net:
            used[net] = used.get(net, 0) + r["n"]
    return sorted(({"id": n.id, "name": n.name, "used": used.get(n.id, 0), "danish": n.id in DANISH} for n in NETWORKS),
                  key=lambda n: (-n["used"], DANISH.index(n["id"]) if n["danish"] else len(DANISH), n["name"].casefold()))
