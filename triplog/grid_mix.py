"""How green the electricity in the grid was, hour by hour: share of renewables
in the load and grams of CO2 per kWh, from Energy-Charts (Fraunhofer ISE,
CC BY 4.0).

It is the mix of the whole country at that hour, not what a supplier promises
in the contract. Asked for are whole months of a country, once; after that the
last days, about once a day. Nothing about the user goes out.
"""

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

import api_usage
import config

log = logging.getLogger("triplog.grid_mix")

BASE = "https://api.energy-charts.info"
EVERY_H = 12
REDO_DAYS = 3                   # the last days are still being completed
PAUSE_S = 3
FMT = "%Y-%m-%dT%H:00:00Z"


def _get(path, day0, day1, opener=None):
    """The answer of the route, of its /v2 form where the old one is gone."""
    for prefix in ("", "/v2"):
        url = f"{BASE}{prefix}/{path}?country={config.GRID_MIX_COUNTRY}&start={day0}&end={day1}"
        api_usage.count("energy-charts")
        try:
            with (opener or urllib.request.urlopen)(
                    urllib.request.Request(url, headers={"User-Agent": "IDmate"}), timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code not in (404, 410) or prefix:
                raise
    return {}


def series(d, wanted):
    """[(epoch, value)] of the series wanted(name) accepts. Two forms of answer:
    unix_seconds beside production_types or a bare list, and v2 with one record
    per time, whose values are keyed by the series' id."""
    if "unix_seconds" in d:
        lists = [(p.get("name", ""), p.get("data")) for p in d.get("production_types") or []] \
            + [(k, v) for k, v in d.items() if isinstance(v, list) and k not in ("unix_seconds", "production_types")]
        vals = next((v for n, v in lists if wanted(n)), None) or []
        return [(t, v) for t, v in zip(d["unix_seconds"], vals) if v is not None]
    ids = [s["id"] for s in d.get("series") or [] if wanted(s.get("name", "")) or wanted(s["id"])]
    out = []
    for r in (d.get("data") or []) if ids else []:
        v = (r.get("values") or {}).get(ids[0])
        if v is not None:
            out.append((datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp(), v))
    return out


def _is_ren(name):
    return name.lower().replace("_", " ") == "renewable share of load"


def _is_co2(name):
    n = name.lower()
    return n.startswith("co2") and "forecast" not in n


def hourly(points):
    acc = {}
    for t, v in points:
        acc.setdefault(datetime.fromtimestamp(t, timezone.utc).strftime(FMT), []).append(float(v))
    return {h: sum(v) / len(v) for h, v in acc.items()}


def fetch(db, day0, day1, opener=None):
    ren = hourly(series(_get("public_power", day0, day1, opener), _is_ren))
    try:
        co2 = hourly(series(_get("co2eq", day0, day1, opener), _is_co2))
    except (urllib.error.URLError, OSError, ValueError) as e:      # the share alone is worth keeping
        log.warning("grid mix: CO2 failed: %s", e)
        co2 = {}
    for h in ren.keys() | co2.keys():
        r = ren.get(h)
        db.execute("INSERT INTO grid_hours (start, ren, co2) VALUES (?, ?, ?) ON CONFLICT(start) DO UPDATE SET "
                   "ren = COALESCE(excluded.ren, ren), co2 = COALESCE(excluded.co2, co2)",
                   (h, None if r is None else round(max(0.0, min(100.0, r)), 1),     # above 100 %: surplus sold abroad
                    round(co2[h], 1) if h in co2 else None))
    db.commit()
    return len(ren)


def missing(db, today=None):
    """[(first day, last day)] still to fetch: whole months since the first
    charge at home, then the last days."""
    today = today or date.today()
    first = db.execute("SELECT MIN(start_time) FROM charge_sessions WHERE is_external = 0 AND start_time >= '2015'").fetchone()[0]
    if not first:
        return []
    have = {r[0]: r[1] for r in db.execute("SELECT substr(start, 1, 10), COUNT(ren) FROM grid_hours GROUP BY 1")}
    fresh = today - timedelta(days=REDO_DAYS)
    out, d = [], date.fromisoformat(first[:10])
    while d < today:
        end = min((d.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1), today - timedelta(days=1))
        days = [d + timedelta(days=i) for i in range((end - d).days + 1)]
        gaps = [x for x in days if x >= fresh or not have.get(x.isoformat())]
        if gaps:
            out.append((gaps[0].isoformat(), gaps[-1].isoformat()))
        d = end + timedelta(days=1)
    return out[::-1]                    # newest first


def sync(db, opener=None, today=None, pause=PAUSE_S):
    n = 0
    for day0, day1 in missing(db, today):
        n += fetch(db, day0, day1, opener)
        time.sleep(pause)
    return n


def loop(get_db):
    time.sleep(180)
    while config.GRID_MIX_COUNTRY:
        wait = EVERY_H * 3600
        try:
            db = get_db()
            try:
                log.info("grid mix: %d hours", sync(db))
            finally:
                db.close()
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("grid mix: %s", e)
            wait = 3600
        except Exception:
            log.exception("grid mix: failed")
        time.sleep(wait)
