"""Long ferries on request (map button "Fähren").

Short crossings (≤ wind_range.MAX_FERRY_KM) are part of the normal range
area anyway. Long ones (Travemünde–Trelleborg/Helsinki, Kiel–Oslo, …) only
when the user asks: one search, then shown until switched off.

Valhalla knows the ferries but has no request that lists them, so they come
from OpenStreetMap: preferably from FERRY_FILE, extracted once with osmium
from the same .osm.pbf Valhalla was built from (no request leaves the
house); otherwise from Overpass: car ferries (route=ferry, motor vehicles
allowed) in a box around the car, rounded outward to whole degrees, so the
service only learns the region. Per terminal in reach a
Valhalla route gives the energy left there; the remaining range is drawn
around the port of arrival.
"""

import logging
import math
import threading
import time

import bms_learn as bl
import config
import wind_range as wr

log = logging.getLogger("triplog.ferries")

MAX_FERRIES = 8
DUP_KM = 10                      # same ports: terminals closer than this
CACHE_S = 3 * 3600

_lock = threading.Lock()
_jobs = {}                       # device -> {"status", "ts", "ferries", "error"}


def status(device):
    with _lock:
        j = _jobs.get(device)
        return dict(j) if j else {"status": "none"}


def start(device, lat, lon, cruise, points):
    """Start the search in the background unless one is running or a fresh
    result for about this position exists."""
    with _lock:
        j = _jobs.get(device)
        if j and j["status"] == "running":
            return dict(j)
        if j and j["status"] == "ok" and time.time() - j["ts"] < CACHE_S \
                and abs(j.get("lat", 0) - lat) < 0.05 and abs(j.get("lon", 0) - lon) < 0.05:
            return dict(j)
        _jobs[device] = {"status": "running", "ts": time.time(), "lat": lat, "lon": lon}
    threading.Thread(target=_run, args=(device, lat, lon, cruise, points),
                     name="ferries", daemon=True).start()
    return status(device)


def _km(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, h)))


def bbox(lat, lon, radius_km):
    """(south, west, north, east) around a position, rounded outward to whole degrees."""
    dlat = radius_km / wr.KY
    dlon = radius_km / (wr.KX0 * math.cos(math.radians(lat)))
    return (math.floor(lat - dlat), math.floor(lon - dlon), math.ceil(lat + dlat), math.ceil(lon + dlon))


def _urls():
    """FERRY_URL may list several Overpass servers, comma separated: the
    public ones are often overloaded (502/504), then the next one is asked."""
    return [u.strip() for u in (config.FERRY_URL or "").split(",") if u.strip()]


def _motor(tags):
    return tags.get("route") == "ferry" and \
        (tags.get("motor_vehicle") == "yes" or tags.get("motorcar") == "yes")


_file_cache = {"key": None, "chains": None}


def file_chains(path=None):
    """Long car ferries (> MAX_FERRY_KM) from the local file, or None."""
    allc = _file_all(path)
    return None if allc is None else [c for c in allc if c["km"] > wr.MAX_FERRY_KM]


def short_ferries(path=None):
    """Short car ferries (≤ MAX_FERRY_KM) from the local file, or None."""
    allc = _file_all(path)
    return None if allc is None else [c for c in allc if c["km"] <= wr.MAX_FERRY_KM]


def _file_all(path=None):
    """All car ferries from the local osmium export (GeoJSON, also
    line-delimited), joined once, kept until the file changes. None when
    there is no such file."""
    import json
    import os
    path = path if path is not None else config.FERRY_FILE
    if not path or not os.path.isfile(path):
        return None
    st = os.stat(path)
    key = (path, st.st_mtime, st.st_size)
    with _lock:
        if _file_cache["key"] == key:
            return _file_cache["chains"]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        feats = (json.loads(text) or {}).get("features") or []
    except ValueError:                                    # GeoJSON sequence
        feats = []
        for line in text.splitlines():
            line = line.strip().lstrip("\x1e")
            if line:
                try:
                    feats.append(json.loads(line))
                except ValueError:
                    pass
    els = []
    for ft in feats:
        tags = (ft or {}).get("properties") or {}
        geom = ft.get("geometry") or {}
        if not _motor(tags):
            continue
        lines = ([geom.get("coordinates")] if geom.get("type") == "LineString"
                 else geom.get("coordinates") if geom.get("type") == "MultiLineString" else [])
        for ln in lines or []:
            els.append({"tags": tags, "geometry": [{"lat": c[1], "lon": c[0]} for c in ln or [] if len(c) >= 2]})
    chains = crossings({"elements": els}, min_km=0)
    log.info("ferries: %d long car ferries loaded from %s",
             sum(1 for c in chains if c["km"] > wr.MAX_FERRY_KM), os.path.basename(path))
    with _lock:
        _file_cache.update(key=key, chains=chains)
    return chains


def enabled():
    import os
    return bool(config.FERRY_URL) or bool(config.FERRY_FILE and os.path.isfile(config.FERRY_FILE))


def _overpass(box, opener=None):
    import json
    import urllib.error
    import urllib.parse
    import urllib.request
    s, w, n, e = box
    q = ("[out:json][timeout:60];("
         f'way["route"="ferry"]["motor_vehicle"="yes"]({s},{w},{n},{e});'
         f'way["route"="ferry"]["motorcar"="yes"]({s},{w},{n},{e});'
         ");out tags geom;")
    body = urllib.parse.urlencode({"data": q}).encode()
    opener = opener or urllib.request.urlopen
    errors = []
    for url in _urls():
        req = urllib.request.Request(url, data=body, headers={"User-Agent": "IDmate"})
        if opener is urllib.request.urlopen:
            import api_usage
            api_usage.count("overpass")
        try:
            with opener(req, timeout=90) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as ex:
            if ex.code not in (429, 500, 502, 503, 504):
                raise
            errors.append(f"{urllib.parse.urlsplit(url).hostname}: HTTP {ex.code}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as ex:
            errors.append(f"{urllib.parse.urlsplit(url).hostname}: {ex}")
        log.info("ferries: overpass %s", errors[-1])
    raise OSError("overpass busy (" + "; ".join(errors) + ")")


def crossings(osm, min_km=None):
    """Overpass answer → [{"pts": [(lat, lon)], "km", "name", "h"}]: ways
    joined at shared ends (a long ferry is often split), only > min_km
    (default MAX_FERRY_KM)."""
    min_km = wr.MAX_FERRY_KM if min_km is None else min_km
    ways = []
    for el in (osm or {}).get("elements") or []:
        g = [(p["lat"], p["lon"]) for p in el.get("geometry") or [] if p]
        if len(g) >= 2:
            ways.append({"pts": g, "tags": el.get("tags") or {}})
    key = lambda p: (round(p[0], 5), round(p[1], 5))
    ends = {}                                     # endpoint → indices of ways ending there
    for i, w in enumerate(ways):
        for p in (w["pts"][0], w["pts"][-1]):
            ends.setdefault(key(p), []).append(i)
    used = [False] * len(ways)

    def name(t):
        return t.get("name") or t.get("ref")

    def take(p, tags):
        """The other way ending at p — not at a port where several ferries
        meet, and not one with a different name (Kiel–Oslo ≠ Kiel–Göteborg)."""
        at = ends.get(key(p), ())
        if len(at) != 2:
            return None
        for i in at:
            if not used[i]:
                a, b = name(tags), name(ways[i]["tags"])
                if a and b and a != b:
                    return None
                used[i] = True
                return ways[i]
        return None

    chains = []
    for i0 in range(len(ways)):
        if used[i0]:
            continue
        used[i0] = True
        pts, tags = list(ways[i0]["pts"]), dict(ways[i0]["tags"])
        for at_end in (True, False):                  # grow at the end, then at the start
            while True:
                tip = pts[-1] if at_end else pts[0]
                w = take(tip, tags)
                if w is None:
                    break
                seg = w["pts"] if key(w["pts"][0]) == key(tip) else w["pts"][::-1]
                pts = pts + seg[1:] if at_end else seg[::-1][:-1] + pts
                for k, v in w["tags"].items():
                    tags.setdefault(k, v)
        km = sum(_km(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        if km <= min_km:
            continue
        h = None
        dur = tags.get("duration") or ""
        try:
            parts = [int(x) for x in dur.split(":")]
            h = parts[0] + (parts[1] / 60 if len(parts) > 1 else 0)
        except ValueError:
            h = None
        chains.append({"pts": pts, "km": round(km), "name": tags.get("name") or tags.get("ref") or "",
                       "h": round(h if h else km / 30.0, 1)})
    return chains


ROAD_NEAR_KM = 200               # ports this close by road: nobody takes a long ferry between them


def _coast_hop(a, b, land_fn):
    """Both ports lie on the same coast, a short drive apart (Travemünde–
    Rostock): the ferry is no way to get further, whatever the charge."""
    try:
        prof = wr.route_profile(land_fn(a[0], a[1], b[0], b[1]))
    except Exception as error:
        raise RuntimeError("routing service unavailable") from error
    return bool(prof) and (prof.get("ferry_km") or 0) <= wr.MAX_FERRY_KM and prof["km"] <= ROAD_NEAR_KM


def _by_road(lat, lon, b, cruise, points, land_fn):
    """Is the port of arrival reachable by car anyway (no long ferry)? Then
    the ferry is a detour along the coast (Travemünde–Rostock) and only
    clutters the map."""
    try:
        prof = wr.route_profile(land_fn(lat, lon, b[0], b[1]))
    except Exception as error:
        raise RuntimeError("routing service unavailable") from error
    if not prof or (prof.get("ferry_km") or 0) > wr.MAX_FERRY_KM:
        return False
    left = wr.range_along_route(cruise["left"], cruise["model"], cruise.get("temp"),
                                prof, points, time.time(), until_km=prof["km"])
    return left is not None and left > 0


def _area_on_land(lat, lon, kms):
    """Range area around the port of arrival without any further ferry —
    otherwise the area from Göteborg jumps to Frederikshavn, from Helsinki
    to Tallinn (the isochrone takes every ferry within the distance)."""
    import json
    import urllib.request
    import range_area
    if time.time() < range_area._down_until:
        return None
    body = range_area.request_body(lat, lon, kms)
    body["costing_options"] = {"auto": {"exclude_ferries": True}}
    req = urllib.request.Request(config.VALHALLA_URL + "/isochrone", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=range_area.TIMEOUT_S) as r:
            gj = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        log.info("ferries: area around the port failed: %s", e)
        return None
    return gj if isinstance(gj, dict) and gj.get("features") else None


NEAR_KM = 3.0                    # ferry end counts as "in" an area this close to its edge


def _inside(pt, ring):
    x, y = pt
    c = False
    n = len(ring)
    for i in range(n):
        (ax, ay), (bx, by) = ring[i], ring[i - 1]
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            c = not c
    return c


def _near(pt, ring, km=NEAR_KM):
    if _inside(pt, ring):
        return True
    x, y = pt
    for i in range(len(ring)):
        (ax, ay), (bx, by) = ring[i], ring[i - 1]
        dx, dy = bx - ax, by - ay
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
        if math.hypot(ax + t * dx - x, ay + t * dy - y) <= km:
            return True
    return False


def keep_by_road(isochrone, lat0, lon0, land, short):
    """Drop the parts of an isochrone that are only reached over a long
    ferry (> MAX_FERRY_KM) — Valhalla's isochrone takes every ferry.

    land: the same isochrone without any ferry (connected by road). A part
    stays when it holds land area of its contour, or when a short car ferry
    (short: [{"pts"}], ≤ MAX_FERRY_KM) links it to a part that stays."""
    if not isochrone or not land:
        return isochrone
    xy = lambda la, lo: wr._xy(lat0, lon0, la, lo)
    land_pts = {}
    for f in land.get("features") or []:
        c = (f.get("properties") or {}).get("contour")
        if c is not None:
            land_pts.setdefault(float(c), []).extend(xy(r[0][1], r[0][0]) for r in wr._outer_rings(f) if r)
    out = {**isochrone, "features": []}
    dropped = 0
    for f in isochrone.get("features") or []:
        c = (f.get("properties") or {}).get("contour")
        rings = wr._outer_rings(f)
        if c is None or not rings:
            out["features"].append(f)
            continue
        loc = [[xy(la, lo) for lo, la in r] for r in rings]
        # bounding box of every part, widened by NEAR_KM: cheap first test
        bbs = [(min(p[0] for p in r) - NEAR_KM, min(p[1] for p in r) - NEAR_KM,
                max(p[0] for p in r) + NEAR_KM, max(p[1] for p in r) + NEAR_KM) for r in loc]
        inbb = lambda p, i: bbs[i][0] <= p[0] <= bbs[i][2] and bbs[i][1] <= p[1] <= bbs[i][3]
        seeds = land_pts.get(float(c), []) + [(0.0, 0.0)]
        keep = [any(inbb(p, i) and _inside(p, r) for p in seeds) for i, r in enumerate(loc)]
        if all(keep):
            out["features"].append(f)
            continue
        # short ferries: which parts each end touches (only ferries in the area)
        X0, Y0 = min(b[0] for b in bbs), min(b[1] for b in bbs)
        X1, Y1 = max(b[2] for b in bbs), max(b[3] for b in bbs)
        edges = []
        for ch in short or []:
            a = xy(*ch["pts"][0])
            b = xy(*ch["pts"][-1])
            if not (X0 <= a[0] <= X1 and Y0 <= a[1] <= Y1 and X0 <= b[0] <= X1 and Y0 <= b[1] <= Y1):
                continue
            ra = [i for i in range(len(loc)) if inbb(a, i) and _near(a, loc[i])]
            rb = [i for i in range(len(loc)) if inbb(b, i) and _near(b, loc[i])] if ra else []
            if ra and rb:
                edges.append((ra, rb))
        grown = True
        while grown:                      # islands reached over short ferries, also chained
            grown = False
            for ra, rb in edges:
                for x, y in ((ra, rb), (rb, ra)):
                    if any(keep[i] for i in x):
                        for j in y:
                            if not keep[j]:
                                keep[j] = grown = True
        dropped += keep.count(False)
        kept = [rings[i] for i in range(len(rings)) if keep[i]]
        if kept:
            out["features"].append({**f, "geometry": {"type": "MultiPolygon", "coordinates": [[r] for r in kept]}})
    if dropped:
        log.info("range area: %d part(s) only reached over long ferries left out", dropped)
    return out


def drop_long_ferry_parts(isochrone, lat, lon, kms):
    """keep_by_road with the land isochrone from Valhalla and the short
    ferries from the local file; unchanged without the file."""
    short = short_ferries()
    if short is None or not isochrone:
        return isochrone
    land = _area_on_land(lat, lon, kms)
    if land is None:
        raise RuntimeError("land contour unavailable")
    return keep_by_road(isochrone, lat, lon, land, short)


def union_areas(areas):
    """Areas behind several ports overlap (Malmö, Trelleborg, Ystad …): one
    common outline, the single areas stay for the port under the mouse."""
    polys, pts = [], []
    for a in areas:
        for f in (a or {}).get("features") or []:
            g = f.get("geometry") or {}
            if (f.get("properties") or {}).get("kind") != "fill":
                continue
            for poly in (g.get("coordinates") or []) if g.get("type") == "MultiPolygon" else [g.get("coordinates")]:
                if poly and poly[0]:
                    polys.append([poly[0]])
                    pts.extend(poly[0])
    if not polys:
        return None
    lat0 = sum(p[1] for p in pts) / len(pts)
    lon0 = sum(p[0] for p in pts) / len(pts)
    iso = {"features": [{"properties": {"contour": 1},
                         "geometry": {"type": "MultiPolygon", "coordinates": polys}}]}
    return wr.compose(iso, None, lat0, lon0)


def _run(device, lat, lon, cruise, points, route_fn=None, area_fn=None, osm_fn=None, land_fn=None):
    import range_area
    try:
        if land_fn is None:
            land_fn = route_fn or (lambda a, b, c, d: wr._route(a, b, c, d, use_ferry=0.0))
        route_fn = route_fn or wr._route
        reach = cruise["km"] if cruise.get("km") else 300
        local = file_chains() if osm_fn is None else None
        if local is not None:
            found = [dict(c) for c in local]
        else:
            found = crossings((osm_fn or _overpass)(bbox(lat, lon, reach)))
        cands = []
        for c in found:
            a, b = c["pts"][0], c["pts"][-1]
            if _km((lat, lon), b) < _km((lat, lon), a):
                c["pts"] = c["pts"][::-1]                 # terminal = the end nearer to the car
                a, b = b, a
            if _km((lat, lon), a) <= reach:
                cands.append(c)
        cands.sort(key=lambda c: _km((lat, lon), c["pts"][0]))
        # OSM often maps both directions (Helsinki–Tallinn and Tallinn–Helsinki)
        # or two operators on the same crossing: keep one per pair of ports
        uniq = []
        for c in cands:
            a, b = c["pts"][0], c["pts"][-1]
            if not any(_km(a, u["pts"][0]) < DUP_KM and _km(b, u["pts"][-1]) < DUP_KM for u in uniq):
                uniq.append(c)
        cands = uniq
        energy_at = {}                                    # terminal → kWh left (one route each)
        ferries = []
        skipped = 0
        hop = {}                                          # (terminal, port) → ports a short drive apart
        for c in cands:
            if len(ferries) >= MAX_FERRIES:
                break
            a, b = c["pts"][0], c["pts"][-1]
            tk = (round(a[0], 3), round(a[1], 3))
            if tk not in energy_at:
                left, via = None, None
                try:
                    prof = wr.route_profile(route_fn(lat, lon, a[0], a[1]))
                    if prof:
                        via = prof["km"]
                        left = wr.range_along_route(cruise["left"], cruise["model"], cruise.get("temp"),
                                                    prof, points, time.time(), until_km=via)
                except Exception as error:
                    raise RuntimeError("terminal route unavailable") from error
                energy_at[tk] = (left, via)
            left, via = energy_at[tk]
            if left is None or left <= 0:
                continue                                  # terminal out of reach
            pk = (tk, round(b[0], 3), round(b[1], 3))
            if pk not in hop:
                hop[pk] = _coast_hop(a, b, land_fn)
            if hop[pk]:
                skipped += 1
                continue                                  # a short drive along the coast
            if _by_road(lat, lon, b, cruise, points, land_fn):
                skipped += 1
                continue                                  # port reachable by road anyway
            ride = bl.cruise_range(left, cruise["model"], cruise.get("temp"), v=bl.CRUISE_AVG_KMH)
            km_after = ride["km"] if ride else 0
            item = {"from": [round(a[0], 5), round(a[1], 5)], "to": [round(b[0], 5), round(b[1], 5)],
                    "sea_km": c["km"], "hours": c["h"], "name": c["name"],
                    "to_terminal_km": round(via), "kwh_left": round(left, 1), "km_after": km_after,
                    "line": [[round(la, 5), round(lo, 5)] for la, lo in c["pts"][::max(1, len(c["pts"]) // 200)]],
                    "area": None}
            if km_after >= 20:
                res_area = (area_fn or _area_on_land)(b[0], b[1], [min(int(km_after), 800)])
                gj = res_area[0] if isinstance(res_area, tuple) else res_area
                if gj:
                    item["area"] = wr.compose(gj, None, b[0], b[1]) or gj
            ferries.append(item)
        res = {"status": "ok", "ts": time.time(), "lat": lat, "lon": lon, "ferries": ferries,
               "union": union_areas([f["area"] for f in ferries])}
        log.info("ferries: %d long crossings found, %d reachable, %d skipped (port reachable by road or a short drive away)",
                 len(cands), len(ferries), skipped)
    except Exception as e:
        log.warning("ferries: search failed: %s", e, exc_info=True)
        res = {"status": "error", "ts": time.time(), "lat": lat, "lon": lon, "error": str(e)}
    with _lock:
        _jobs[device] = res
