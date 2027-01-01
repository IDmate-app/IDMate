"""Tibber: the household's consumption, its cost and every hour's price.

What the statement of the home charges (ladekosten.py) can use of it:

* finished months: kWh and energy cost of the household. Tibber's cost is with
  VAT but WITHOUT the monthly fees, so the fees are added from the settings,
  worked out for the length of each month. The
  figures prefill the electricity bill; the bill itself stays the document.
* hours: price and consumption, also of the hours without charging.
* quarter hours: the price only (Tibber gives the consumption by the hour).

Only read queries are sent, and never name or address. The token is stored
encrypted (settings, tibber_token). Prices never change, so stored hours are
kept and only new ones are fetched, about once a day.
"""

import calendar
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import api_usage

log = logging.getLogger("triplog.tibber")

URL = "https://api.tibber.com/v1-beta/gql"
PAGE = 744                      # hours per request, the most Tibber gives
MAX_PAGES = 30                  # about two and a half years
FIRST_DAYS = 400                # first fetch without older charges
EVERY_H = 20                    # background: at most once in this time

MONTHS = """{ viewer { homes { id currentSubscription { status }
  consumption(resolution: MONTHLY, last: 12) { nodes { from consumption cost } } } } }"""
HOURS = """query($home: ID!, $before: String) { viewer { home(id: $home) {
  consumption(resolution: HOURLY, last: %d, before: $before) {
    pageInfo { startCursor hasPreviousPage } nodes { from consumption unitPrice } } } } }""" % PAGE

QUARTER_PAGE = 672              # a week, the most Tibber gives per request
QUARTER_PAGES = 90              # not quite two years; the limit is 100 requests in 5 minutes
QUARTERS = """query($home: ID!, $before: String) { viewer { home(id: $home) { currentSubscription {
  priceInfoRange(resolution: QUARTER_HOURLY, last: %d, before: $before) {
    pageInfo { startCursor hasPreviousPage } nodes { total startsAt } } } } } }""" % QUARTER_PAGE


class TibberError(Exception):
    """str() is a key of the translations (err_tibber_…)."""


def ask(token, query, variables=None, opener=None):
    req = urllib.request.Request(
        URL, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token, "User-Agent": "IDmate"})
    api_usage.count("tibber")
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise TibberError("err_tibber_token" if e.code in (400, 401, 403) else "err_tibber_down") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TibberError("err_tibber_down") from e
    if d.get("errors") or not (d.get("data") or {}).get("viewer"):
        log.warning("Tibber: %s", json.dumps(d.get("errors"))[:300])
        raise TibberError("err_tibber_token" if "UNAUTHENTICATED" in json.dumps(d) else "err_tibber_down")
    return d["data"]["viewer"]


def _utc(iso):
    return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync(db, token, opener=None, now=None):
    """Fetch the finished months and the hours that are still missing."""
    now = now or datetime.now(timezone.utc)
    homes = ask(token, MONTHS, opener=opener)["homes"] or []
    # several homes: the one with a running contract
    homes = [h for h in homes if (h.get("currentSubscription") or {}).get("status") == "running"] or homes
    if not homes:
        raise TibberError("err_tibber_home")
    home = homes[0]
    for n in (home.get("consumption") or {}).get("nodes") or []:
        if n and n["consumption"] and n["cost"]:
            db.execute("INSERT INTO tibber_months (ym, kwh, cost) VALUES (?, ?, ?) ON CONFLICT(ym) DO UPDATE SET "
                       "kwh = excluded.kwh, cost = excluded.cost, fetched_at = datetime('now')",
                       (n["from"][:7], n["consumption"], n["cost"]))
    db.commit()                 # never hold the database while waiting for an answer

    # Hours: backwards from now to the last stored one. The meter values arrive
    # late, so hours of the last two weeks without a value are asked for again.
    two_weeks = (now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stop = db.execute("SELECT MIN(start) FROM tibber_hours WHERE kwh IS NULL AND start >= ?", (two_weeks,)).fetchone()[0] \
        or db.execute("SELECT MAX(start) FROM tibber_hours").fetchone()[0]
    if not stop:
        first = db.execute("SELECT MIN(start_time) FROM charge_sessions WHERE is_external = 0").fetchone()[0]
        stop = min(first[:10] if first else "9999", (now - timedelta(days=FIRST_DAYS)).strftime("%Y-%m-%d"))
    before = None
    for _ in range(MAX_PAGES):
        c = (ask(token, HOURS, {"home": home["id"], "before": before}, opener).get("home") or {}).get("consumption") or {}
        nodes = [n for n in c.get("nodes") or [] if n and n["unitPrice"] is not None]
        for n in nodes:
            db.execute("INSERT INTO tibber_hours (start, local, price, kwh) VALUES (?, ?, ?, ?) "
                       "ON CONFLICT(start) DO UPDATE SET price = excluded.price, kwh = COALESCE(excluded.kwh, kwh)",
                       (_utc(n["from"]), n["from"][:16], n["unitPrice"], n["consumption"]))
        db.commit()
        before = (c.get("pageInfo") or {}).get("startCursor")
        if not nodes or _utc(nodes[0]["from"]) <= stop or not before or not c["pageInfo"].get("hasPreviousPage"):
            break
    db.commit()
    try:
        _quarters(db, token, home["id"], opener)
    except TibberError as e:    # the hours alone are enough to go on with
        log.warning("Tibber: prices by the quarter hour failed: %s", e)


def _quarters(db, token, home, opener):
    """The prices by the quarter hour, backwards to the last stored one, the
    first time to the first charge at home. A first fetch that broke off has
    a gap below its oldest page: tibber_quarters_done says it once got there."""
    done = _get(db, "tibber_quarters_done")
    first = db.execute("SELECT MIN(start_time) FROM charge_sessions WHERE is_external = 0").fetchone()[0]
    stop = done or (first[:10] if first else (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%d"))
    before, newest = None, None
    for _ in range(QUARTER_PAGES):
        sub = (ask(token, QUARTERS, {"home": home, "before": before}, opener).get("home") or {}).get("currentSubscription") or {}
        c = sub.get("priceInfoRange") or {}
        nodes = [n for n in c.get("nodes") or [] if n and n["total"] is not None]
        for n in nodes:
            db.execute("INSERT INTO tibber_quarters (start, price) VALUES (?, ?) "
                       "ON CONFLICT(start) DO UPDATE SET price = excluded.price", (_utc(n["startsAt"]), n["total"]))
        db.commit()
        if not nodes:
            break
        newest = newest or _utc(nodes[-1]["startsAt"])
        before = (c.get("pageInfo") or {}).get("startCursor")
        if _utc(nodes[0]["startsAt"]) <= stop or not before or not c["pageInfo"].get("hasPreviousPage"):
            break
    if newest:
        put(db, "tibber_quarters_done", newest)
        db.commit()


# ── Settings and background ─────────────────────────────────

def _get(db, key):
    r = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else ""


def put(db, key, value):
    if value in (None, ""):
        db.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (key, str(value)))


def fees(db):
    """The entered fees (EUR, gross) of a month with 30 and with 31 days,
    None = not entered. The second one is optional."""
    out = []
    for key in ("tibber_monthly_fee", "tibber_monthly_fee_31"):
        try:
            out.append(float(_get(db, key)))
        except ValueError:
            out.append(None)
    return tuple(out)


def fee(db, ym):
    """Monthly fees of the electricity bill for the month 'YYYY-MM', None = not
    entered. Part of a bill's fees is charged per day. With the amount for 31
    days known, the difference is the price of one day; without it the whole
    fee is taken as a daily one."""
    f30, f31 = fees(db)
    if f30 is None:
        return None
    day = f31 - f30 if f31 is not None else f30 / 30
    return round(f30 + (calendar.monthrange(int(ym[:4]), int(ym[5:7]))[1] - 30) * day, 2)


def meter_fee(db, ym=None):
    """What the metering operator charges apart from the electricity bill (EUR,
    gross): per year as entered, or its share of the month 'YYYY-MM'. None =
    not entered."""
    try:
        year = float(_get(db, "metering_fee_year"))
    except ValueError:
        return None
    if ym is None:
        return year
    y, m = int(ym[:4]), int(ym[5:7])
    return year * calendar.monthrange(y, m)[1] / (366 if calendar.isleap(y) else 365)


def run(db, token, opener=None):
    """sync() with its outcome kept for the settings page. → error key or ''"""
    err = ""
    try:
        sync(db, token, opener)
        put(db, "tibber_last_sync", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    except TibberError as e:
        db.rollback()
        err = str(e)
    put(db, "tibber_last_error", err)
    db.commit()
    return err


def loop(get_db, read_token):
    """Background thread: once a day while a token is stored."""
    time.sleep(120)
    while True:
        try:
            db = get_db()
            try:
                token = read_token(_get(db, "tibber_token"))
                due = (datetime.now(timezone.utc) - timedelta(hours=EVERY_H)).strftime("%Y-%m-%dT%H:%M:%SZ")
                if token and _get(db, "tibber_last_sync") < due:
                    err = run(db, token)
                    log.info("Tibber: %s", err or "fetched")
            finally:
                db.close()
        except Exception:
            log.exception("Tibber: fetch failed")
        time.sleep(3 * 3600)


# ── What the other modules read ─────────────────────────────

def months(db):
    """{ym: {kwh, cost, complete}} of the household, cost without monthly fees.
    Finished months as Tibber gives them, the running one from its hours."""
    out = {r["ym"]: {"kwh": r["kwh"], "cost": r["cost"], "complete": True}
           for r in db.execute("SELECT ym, kwh, cost FROM tibber_months")}
    for r in db.execute("SELECT substr(local, 1, 7) AS ym, SUM(kwh) AS kwh, SUM(kwh * price) AS cost "
                        "FROM tibber_hours WHERE kwh IS NOT NULL GROUP BY ym"):
        if r["ym"] not in out and r["kwh"]:
            out[r["ym"]] = {"kwh": r["kwh"], "cost": r["cost"], "complete": False}
    return out


def elapsed(db, ym):
    """Share of the month 'YYYY-MM' that the stored hours cover, 0…1. Of a month
    that is still running only this share of the monthly fees has come up so far."""
    n = db.execute("SELECT COUNT(*) FROM tibber_hours WHERE kwh IS NOT NULL AND substr(local, 1, 7) = ?", (ym,)).fetchone()[0]
    return min(1.0, n / (calendar.monthrange(int(ym[:4]), int(ym[5:7]))[1] * 24))


def status(db):
    h = db.execute("SELECT COUNT(*) AS n, MIN(local) AS a, MAX(CASE WHEN kwh IS NOT NULL THEN local END) AS b "
                   "FROM tibber_hours").fetchone()
    return {"configured": bool(_get(db, "tibber_token")), "fee": fees(db)[0], "fee31": fees(db)[1],
            "meter_fee": meter_fee(db),
            "last_sync": _get(db, "tibber_last_sync"), "last_error": _get(db, "tibber_last_error"),
            "hours": h["n"], "from": (h["a"] or "")[:10], "to": (h["b"] or "")[:10],
            "months": [{"ym": ym, **{k: round(v, 2) if k != "complete" else v for k, v in m.items()},
                        "ct": round(m["cost"] / m["kwh"] * 100, 2), "fee": fee(db, ym)}
                       for ym, m in sorted(months(db).items(), reverse=True)[:13]]}
