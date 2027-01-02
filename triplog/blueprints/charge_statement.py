"""The statement of the home-charging cost of one month.

/charges/statement  the editor: price, supplier's bill, charges, statistics and
                    texts in the design of the app, for phone and computer.
/charges/print      the document itself on A4. The editor loads it out of sight
                    and makes the PDF from it, so both always show the same
                    figures (_collect).

What is billed is worked out in ladekosten.py, the statistics in
statement_stats.py, saving a bill or the method in charge_billing.py."""

import calendar
import html
from datetime import datetime

from flask import Blueprint, g, render_template, request
from flask_login import login_required

import access
import charge_parts
import fahrzeugmodell as fm
import ladekosten
import statement_stats
from input_checks import BadValue
from app import (ENCRYPTED_SETTINGS, _billed_floor, _decrypt_setting, _invoice_safe, _settings_fernet,
                 active_device, active_vehicle, get_db, get_language)
from ladekosten import IS_HOME_SQL

charge_statement_bp = Blueprint("charge_statement", __name__)

MONTH_NAMES = {
    "DE": ['', 'Januar', 'Februar', 'März', 'April', 'Mai', 'Juni',
           'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'],
    "EN": ['', 'January', 'February', 'March', 'April', 'May', 'June',
           'July', 'August', 'September', 'October', 'November', 'December'],
}
RTOL = 0.05     # kWh, rounding of the meter

# Texts of the statement when none are saved. {…} is filled in for each month.
TEXTS = {
    "EN": {
        "invoice_sender": "Company / Name<br>Street No.<br>ZIP City",
        "invoice_recipient": "Recipient Name<br>Street No.<br>ZIP City",
        "invoice_intro": "Dear Sir or Madam,<br><br>please find below the charging cost statement for the "
                         "above-mentioned electric vehicle for the period from {date_from} to {date_to}.",
        "invoice_meter_text": "Charging sessions are assigned to the vehicle by technical identification at the "
                              "charging location.",
        "invoice_meter_info": "Meter type / serial number",
        "invoice_tariff_ref": "Electricity tariff as agreed",
        "invoice_data_info": "Energy consumption is recorded by the electricity meter at the charging station. "
                             "Meter readings are collected automatically and assigned to the vehicle. "
                             "Costs are calculated based on the agreed electricity rate.",
    },
    "DE": {
        "invoice_sender": "Firma / Name<br>Straße Nr.<br>PLZ Ort",
        "invoice_recipient": "Empfänger Name<br>Straße Nr.<br>PLZ Ort",
        "invoice_intro": "Sehr geehrte Damen und Herren,<br><br>hiermit erfolgt die Abrechnung der Stromkosten für "
                         "das oben genannte Elektrofahrzeug im Zeitraum vom {date_from} bis zum {date_to}.",
        "invoice_meter_text": "Die Zuordnung der Ladevorgänge erfolgt durch technische Identifizierung des "
                              "Fahrzeugs am Ladestandort.",
        "invoice_meter_info": "Zähler Typ / Seriennummer",
        "invoice_tariff_ref": "Stromtarif laut Vereinbarung",
        "invoice_data_info": "Die Energiemenge wird über den Stromzähler an der Ladestation erfasst. "
                             "Zählerstände werden automatisch ausgelesen und dem Fahrzeug zugeordnet. "
                             "Die Kosten werden auf Basis des vereinbarten Strompreises berechnet.",
    },
}
FILLED_TEXTS = ("invoice_intro", "invoice_meter_text")      # the ones with {…}


def _reconcile(db, all_sessions):
    """Billing reconciliation for the whole month across ALL vehicles (shared
    wallbox meter): overcount and undercount must both be 0 for the period to
    be cleanly billed.
      overcount  = Sum (session kWh > own meter span)   -> double-count
      undercount = Sum (meter jump between sessions)     -> missing charge"""
    recon_over = 0.0
    own = [s for s in all_sessions if not s["is_external"]]
    for s in own:
        ms, me, tk = s["meter_start"], s["meter_end"], s["total_kwh"]
        if ms is not None and me is not None and tk is not None:
            excess = float(tk) - (float(me) - float(ms))
            if excess > RTOL:
                recon_over += excess
    # A previous rebuild may have counted the same meter interval on
    # both sides of midnight. Report the two numbers for review, also
    # across months, without touching either record or estimating a loss.
    overlaps = []
    for s in own:
        if s["meter_start"] is None or s["meter_end"] is None:
            continue
        earlier = db.execute(
            """SELECT id, session_number FROM charge_sessions
               WHERE vehicle_plate = ? AND is_external = 0 AND start_time < ?
                 AND datetime(end_time) > datetime(?)
                 AND meter_start < ? AND meter_end > ?
                 AND ABS(total_kwh - (meter_end - meter_start)) <= ?
               ORDER BY start_time DESC LIMIT 1""",
            (s["vehicle_plate"], s["start_time"], s["start_time"],
             s["meter_end"] - RTOL, s["meter_start"] + RTOL, RTOL)
        ).fetchone()
        if earlier and abs((s["total_kwh"] or 0) - (s["meter_end"] - s["meter_start"])) <= RTOL:
            overlaps.append((earlier["session_number"] or earlier["id"], s["session_number"] or s["id"],
                             s["vehicle_plate"]))
    # Gaps against the highest meter reached so far (fm.meter_gaps, as in the
    # gaps tab): when both cars charge on one day, one session can span the
    # other's, and "the previous session's end" is then not the meter.
    recon_gap = sum(d for _, _, d in fm.meter_gaps(
        [{"first_meter": s["meter_start"], "last_meter": s["meter_end"]} for s in own], min_kwh=RTOL))
    return {
        "over_kwh": round(recon_over, 3),
        "gap_kwh": round(recon_gap, 3),
        "overlaps": overlaps,
        "ok": recon_over <= RTOL and recon_gap <= RTOL,
    }


def _billing(db, year, month, plate, own_sessions, labels):
    """Price, cost per charge and total (ladekosten.statement), with the rate of
    each line. → (billing, flat rate)"""
    rate_at = fm.flat_rates(db.execute("SELECT valid_from, pauschale_kwh FROM charge_tariffs"))
    pauschale_kwh = rate_at(f"{year}-{month.zfill(2)}-01" if year and month else None)
    own_total_kwh = sum(s["total_kwh"] or 0 for s in own_sessions)
    # Price each line on its charging date. A locked line keeps the rate
    # implied by its stored amount even after a retroactive tariff change.
    floor = _billed_floor(db)
    line_rates = {}
    for s in own_sessions:
        rate = rate_at(s["start_time"])
        if s["cost_pauschale"] is None:
            s["cost_pauschale"] = (s["total_kwh"] or 0) * rate
        elif floor and charge_parts.time_key(s["start_time"]) < floor and s["total_kwh"]:
            # Amounts have four decimal places. Inverting that rounding
            # invents a second rate for small deliveries at the same price.
            if round(rate * s["total_kwh"], 4) != s["cost_pauschale"]:
                rate = round(s["cost_pauschale"] / s["total_kwh"], 4)
        line_rates[s["id"]] = rate
    mixed_rates = len(set(line_rates.values())) > 1
    if mixed_rates and own_total_kwh:
        pauschale_kwh = sum(s["cost_pauschale"] for s in own_sessions) / own_total_kwh
    elif line_rates:
        pauschale_kwh = next(iter(line_rates.values()))
    # Flat rate or actual cost (supplier's bill of the month), chosen per
    # calendar year: price, cost per charge and total come from ladekosten.
    year_rows = [tuple(r) for r in db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym, SUM(total_kwh) AS kwh, "
        "SUM(COALESCE(cost_pauschale, COALESCE(total_kwh, 0) * ?)) AS flat, "
        "SUM(CASE WHEN p.missing > 0 THEN p.priced_cost ELSE cost_tibber END) AS dyn, "
        "SUM(CASE WHEN p.missing > 0 THEN p.priced_kwh WHEN cost_tibber IS NOT NULL THEN total_kwh END) AS dyn_kwh "
        "FROM charge_sessions LEFT JOIN ("
        " SELECT session_id, SUM(CASE WHEN tibber_price IS NULL THEN kwh ELSE 0 END) AS missing, "
        " SUM(CASE WHEN tibber_price IS NOT NULL THEN kwh END) AS priced_kwh, "
        " SUM(kwh * tibber_price + COALESCE(tibber_grundgebuehr, 0)) AS priced_cost "
        " FROM charge_readings GROUP BY session_id) p ON p.session_id = charge_sessions.id "
        "WHERE strftime('%Y', start_time) = ? AND (? = '' OR vehicle_plate = ?) AND " + IS_HOME_SQL +
        " GROUP BY ym ORDER BY ym",
        (pauschale_kwh, year, plate, plate)).fetchall()]
    billing = ladekosten.statement(db, year, month, own_sessions, pauschale_kwh, year_rows, labels)
    billing["line_rates"] = line_rates
    billing["mixed_rates"] = mixed_rates and billing["method"] == ladekosten.FLAT
    if mixed_rates:
        billing["flat_official"] = False
        billing["flat_should_be"] = None
    return billing, pauschale_kwh


def _with_times(s):
    """A charge with its date and times as printed."""
    d = dict(s)
    start = None
    try:
        start = datetime.fromisoformat(s["start_time"])
        d["day_fmt"] = start.strftime("%d.%m.")
        d["start_time_fmt"] = start.strftime("%H:%M")
    except Exception:
        d["day_fmt"] = s["start_time"][:10] if s["start_time"] else "--"
        d["start_time_fmt"] = None
    d["end_next_day"] = False
    try:
        end = datetime.fromisoformat(s["end_time"])
        d["end_time_fmt"] = end.strftime("%H:%M")
        # Charge ends on a later calendar day -> mark the end time
        d["end_next_day"] = start is not None and end.date() != start.date()
    except Exception:
        d["end_time_fmt"] = None
    return d


def _collect(db, year, month, stats=False, readings=False):
    """Everything the document and the editor show for one month of the active
    vehicle (the pick in the header). year 'YYYY' and month '1'…'12', or ''."""
    if year and (len(year) != 4 or not year.isdecimal() or not int(year)):
        raise BadValue("year")
    if month and (len(month) > 2 or not month.isdecimal() or not 1 <= int(month) <= 12):
        raise BadValue("month")
    v = active_vehicle()
    plate = v["plate"] if v else ""
    plates = access.allowed_plates(db)          # None: all
    own = plate or ("" if plates is None else access.NO_DEVICE)     # "": every vehicle
    vehicle = db.execute("SELECT * FROM vehicles WHERE plate = ?", (plate,)).fetchone() if plate else None

    # ALL sessions in the month (all vehicles) for excluded hint
    query, params = f"SELECT *, {IS_HOME_SQL} AS is_home_charge FROM charge_sessions WHERE 1=1", []
    if year:
        query += " AND strftime('%Y', start_time) = ?"
        params.append(year)
    if month:
        query += " AND strftime('%m', start_time) = ?"
        params.append(month.zfill(2))
    all_sessions = db.execute(query + " ORDER BY datetime(start_time)", params).fetchall()
    sessions = [s for s in all_sessions if s["vehicle_plate"] == own] if own else all_sessions
    others = [s for s in all_sessions if own and s["vehicle_plate"] != own and not s["is_external"]]
    excluded = [s["session_number"] or str(s["id"]) for s in others if plates is None or s["vehicle_plate"] in plates]

    # Totals for own HOME sessions — including the ones reconstructed from
    # trips/SoC at the home location, which carry no meter span but did consume
    # own electricity. Their flat-rate cost falls out of the cost_pauschale
    # fallback in _billing.
    own_sessions = [dict(s) for s in sessions if s["is_home_charge"]]
    # the numbers of the statement's table, also used by its other pages
    labels = {s["id"]: str(s["session_number"] or i) for i, s in enumerate(sessions, 1)}
    billing, pauschale_kwh = _billing(db, year, month, own, own_sessions, labels)
    own_total_kwh = sum(s["total_kwh"] or 0 for s in own_sessions)

    # Month/year display
    month_int = int(month) if month else datetime.now().month
    names = MONTH_NAMES["EN" if get_language() == "EN" else "DE"]
    year_str = year or str(datetime.now().year)
    mm = month.zfill(2)
    last_day = calendar.monthrange(int(year_str), month_int)[1]
    date_from = f"01.{mm}.{year_str}" if month and year else ""
    date_to = f"{last_day}.{mm}.{year_str}" if month and year else ""

    settings = {}
    fernet = _settings_fernet()
    for r in db.execute("SELECT key, value FROM settings WHERE key LIKE 'invoice_%'"):
        settings[r["key"]] = _decrypt_setting(fernet, r["value"]) if r["key"] in ENCRYPTED_SETTINGS else r["value"]
    texts = {k: settings.get(k, d) for k, d in TEXTS["EN" if get_language() == "EN" else "DE"].items()}
    variables = {
        "{date_from}": date_from, "{date_to}": date_to,
        "{month}": names[month_int], "{year}": year_str,
        "{plate}": plate or "", "{model}": (vehicle["model"] if vehicle else "") or "",
        "{kwh}": _number(own_total_kwh), "{cost}": _number(billing["total"]),
        "{pauschale}": _number(billing["price"], 4) if billing["method"] == ladekosten.ACTUAL else _number(pauschale_kwh),
    }

    recon = _reconcile(db, all_sessions)
    if plates is not None:          # no numbers and no plate of a vehicle the user may not see
        recon["overlaps"] = sorted({o if o[2] in plates else (None, None, None) for o in recon["overlaps"]}, key=str)
    visible, params = access.where_in("vehicle_plate", plates)
    sessions_fmt = [_with_times(s) for s in sessions]
    return {
        "sessions": sessions_fmt,
        "any_end_next_day": any(d["end_next_day"] for d in sessions_fmt),
        "vehicle": vehicle,
        "filter_vehicle": plate,
        "month": month,
        "year": year_str,
        "years": [r["y"] for r in db.execute(
            f"SELECT DISTINCT strftime('%Y', start_time) AS y FROM charge_sessions WHERE {visible} ORDER BY y DESC", params)],
        "month_name": names[month_int],
        "month_names": names,
        "month_num": f"{month_int:02d}",
        "pauschale_kwh": pauschale_kwh,
        "billing": billing,
        "labels": labels,
        "own_total_kwh": own_total_kwh,
        "own_total_cost": billing["total"],
        "excluded_sessions": excluded,
        "excluded_other": len(excluded) < len(others),
        "texts": texts,
        "variables": variables,
        # Annex with the 15-minute values: only on demand, the statement does not need it
        "annex": ladekosten.readings_annex(db, own_sessions, labels) if readings else None,
        "stats_data": statement_stats.collect(db, vehicle, active_device(), year_str, month, pauschale_kwh,
                                              billing["price"], billing["total"])
                      if stats and vehicle and year and month else {},
        "recon": recon,
        "now": datetime.now().strftime("%d.%m.%Y"),
    }


# ── Document ────────────────────────────────────────────────

def _number(value, digits=2):
    """1234.5 → '1.234,50' (German) or '1,234.50'."""
    s = f"{value:,.{digits}f}"
    return s if get_language() == "EN" else s.translate(str.maketrans(",.", ".,"))


def _ct(rate, least=1):
    """EUR/kWh as cents, more decimals than `least` only where the price has them: 0.34 → '34,0', 0.2845 → '28,45'."""
    return next((_number(rate * 100, d) for d in range(least, 4) if abs(round(rate * 100, d) - rate * 100) < 1e-6),
                _number(rate * 100, 4))


def _price_shown(billing, kwh):
    """The price between kWh and amount, with as many decimals as it takes for
    the three printed figures to be right as a calculation.
    → {text, exact}; not exact: average of several rates, or amounts kept from before."""
    if billing["missing_bill"]:
        return {"text": "–", "exact": True}
    price, first = billing["price"] * 100, 2 if billing["method"] == ladekosten.ACTUAL or billing["mixed_rates"] else 1
    for digits in range(first, 5):
        if abs(round(price, digits) * round(kwh, 2) / 100 - round(billing["total"], 2)) <= 0.005 + 1e-9:
            return {"text": _number(price, digits), "exact": True}
    return {"text": _number(price, first), "exact": False}


def _heat(values):
    """Shade of each month in the table, 0 (lowest) to 4 (highest); no value: 0."""
    known = [v for v in values if v is not None]
    low, span = min(known, default=0), max(known, default=0) - min(known, default=0)
    return [0 if v is None or not span else min(4, int((v - low) / span * 5)) for v in values]


@charge_statement_bp.route("/charges/print")
@login_required
def charges_print():
    """The document. Sections: basis (on unless 0), readings, infos, stats, ext_stats, excluded (on unless 0)."""
    def on(name):
        return request.args.get(name) == "1"
    db = get_db()
    try:
        c = _collect(db, request.args.get("year", ""), request.args.get("month", ""),
                     stats=on("stats") or on("ext_stats"), readings=on("readings"))
    finally:
        db.close()
    for k in c["texts"]:
        for name, val in c["variables"].items() if k in FILLED_TEXTS else ():
            c["texts"][k] = c["texts"][k].replace(name, val)
    if request.args.get("excluded") == "0":
        c["excluded_sessions"], c["excluded_other"] = [], False
    g.frame_self = True                 # the editor loads it in a frame
    return render_template("charge_print.html", num=_number, ct=_ct, price_shown=_price_shown, heat=_heat, show_infos=on("infos"), show_basis=request.args.get("basis") != "0",
                           show_stats=on("stats"), show_ext_stats=on("ext_stats"), **c)


# ── Editor ──────────────────────────────────────────────────

def _plain(value):
    """A stored text (lines separated by <br>) for a text field."""
    return html.unescape(str(_invoice_safe(value)).replace("<br>", "\n"))


def _picked_month(now):
    """(year, month) of the address, the current month if there is none or it is not one."""
    y, m = request.args.get("year", ""), request.args.get("month", "")
    if len(y) == 4 and y.isdecimal() and int(y) and len(m) <= 2 and m.isdecimal() and 1 <= int(m) <= 12:
        return y, str(int(m))
    return str(now.year), str(now.month)


@charge_statement_bp.route("/charges/statement")
@login_required
def charges_statement():
    now = datetime.now()
    year, month = _picked_month(now)
    db = get_db()
    try:
        c = _collect(db, year, month, stats=True)
    finally:
        db.close()
    at, today = int(year) * 12 + int(month) - 1, now.year * 12 + now.month - 1

    def address(n):
        return f"/charges/statement?year={n // 12}&month={n % 12 + 1:02d}"
    c["texts"] = {k: _plain(v) for k, v in c["texts"].items()}
    c.update(years=sorted({*c["years"], year, str(now.year)} - {None}, reverse=True),
             home=[s for s in c["sessions"] if s["is_home_charge"]])
    return render_template("charge_statement.html", filled_texts=FILLED_TEXTS, num=_number, running=at == today,
                           prev_url=address(at - 1), next_url=address(at + 1) if at < today else None, **c)
