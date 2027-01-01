"""What the home-charging statement bills with: the flat rate or the actual
electricity cost of the month.

Tax rules behind it (German company cars charged at home):

* BMF letter of 11 Nov 2025 (IV C 5 - S 2334/00087/014/013), Rn. 26-30.
  Rn. 28: with a dynamic tariff the average monthly cost per kWh including the
  pro-rata base fee may be used; the price must not be proven by a document of
  one's own, so the supplier's bill counts, not the 15-minute prices stored with
  the readings. Rn. 30: flat rate or actual cost, the same for the whole
  calendar year.
* actual cost = bill amount / kWh of the bill x kWh on the wallbox meter.

Pure functions and small DB helpers, no Flask in here.
"""

import re
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

import fahrzeugmodell as fm
import tibber_api

FLAT, ACTUAL = "flat", "actual"
METHODS = (FLAT, ACTUAL)

# Official flat rate per calendar year (Rn. 30: Destatis 61243-0001, first half
# of the previous year, 5,000 to under 15,000 kWh, rounded down to full cents).
# A year that is not listed is never called official on the statement.
OFFICIAL_FLAT = {2026: 0.34, 2027: 0.32}

CENT = Decimal("0.01")

# A charge is a HOME charge when the wallbox metered it (is_external = 0) OR it
# happened at a charge location flagged is_home. Charges reconstructed from
# trips/SoC before the wallbox existed are stored with is_external = 1 but sit at
# the home location — they are home charges on own electricity, not public ones.
# `is_external` keeps its original meaning ("not metered by the wallbox") and is
# still the right filter for meter reconciliation, rebuild and gap detection.
IS_HOME_SQL = (
    "(is_external = 0 OR COALESCE("
    "(SELECT cl.is_home FROM charge_locations cl WHERE cl.name = location_name), 0) = 1)"
)


def parse_amount(value):
    """'1.234,56', '1234.56', '337,70' → float > 0. ValueError for everything
    else, also for '1.234', which could be either 1234 or 1.234."""
    s = str(value if value is not None else "").strip().replace(" ", "").replace("\u00a0", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d+", s) or re.fullmatch(r"\d+,\d+", s):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(,\d{3})+\.\d+", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", s) or not re.fullmatch(r"\d+(\.\d+)?", s):
        raise ValueError(value)
    v = float(s)
    if v <= 0:
        raise ValueError(value)
    return v


# ── Stored choice and bills ─────────────────────────────────

def method_for(db, year):
    row = db.execute("SELECT method FROM billing_methods WHERE year = ?", (str(year),)).fetchone()
    return row["method"] if row and row["method"] in METHODS else FLAT


def set_method(db, year, method):
    if method not in METHODS or not re.fullmatch(r"\d{4}", str(year)):
        raise ValueError((year, method))
    db.execute("INSERT INTO billing_methods (year, method) VALUES (?, ?) "
               "ON CONFLICT(year) DO UPDATE SET method = excluded.method", (str(year), method))


def _bill(row):
    return {"ym": row["ym"], "amount": row["amount"], "kwh": row["kwh"], "fees": row["fees"],
            "ref": row["ref"] or "", "price": row["amount"] / row["kwh"]}


def bill_for(db, ym):
    row = db.execute("SELECT * FROM electricity_bills WHERE ym = ?", (ym,)).fetchone()
    return _bill(row) if row else None


def save_bill(db, ym, amount, kwh, ref="", fees=None):
    """fees: the monthly fees contained in the amount, only shown, optional."""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(ym)) or (fees is not None and fees > amount):
        raise ValueError(ym)
    db.execute("INSERT INTO electricity_bills (ym, amount, kwh, fees, ref) VALUES (?, ?, ?, ?, ?) "
               "ON CONFLICT(ym) DO UPDATE SET amount = excluded.amount, kwh = excluded.kwh, "
               "fees = excluded.fees, ref = excluded.ref, updated_at = datetime('now')",
               (ym, float(amount), float(kwh), fees, (ref or "").strip()[:200]))


def delete_bill(db, ym):
    db.execute("DELETE FROM electricity_bills WHERE ym = ?", (ym,))


def actual_bills(db):
    """Monthly bills for years set to actual cost. Keep the two operands
    so totals can use the same decimal calculation as the statement."""
    return {r["ym"]: _bill(r) for r in db.execute(
        "SELECT b.* FROM electricity_bills b "
        "JOIN billing_methods m ON m.year = substr(b.ym, 1, 4) WHERE m.method = ?", (ACTUAL,))}


# ── Calculation ─────────────────────────────────────────────

def cost(kwh, amount, house_kwh):
    """Cost of kwh (two decimals, as printed) to the cent, so that anyone can
    check it with the figures on the statement."""
    k = Decimal(f"{kwh or 0:.2f}")
    return (Decimal(str(amount)) * k / Decimal(str(house_kwh))).quantize(CENT, ROUND_HALF_UP)


def split(kwhs, amount, house_kwh):
    """(total, [cost per charge]): the total is calculated from the summed kWh,
    the charges get whole cents that add up to exactly this total."""
    total = cost(sum(k or 0 for k in kwhs), amount, house_kwh)
    price = Decimal(str(amount)) / Decimal(str(house_kwh))
    raw = [Decimal(str(k or 0)) * price for k in kwhs]
    return total, _line_amounts(total, raw)


def _line_amounts(total, raw):
    """Distribute the printed total in cents, largest remainders first."""
    out = [r.quantize(CENT, ROUND_FLOOR) for r in raw]
    rest = int((total - sum(out, Decimal(0))) / CENT)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - out[i], reverse=True)
    for n in range(abs(rest)):
        if order:
            i = order[n % len(order)] if rest > 0 else order[-1 - n % len(order)]
            out[i] += CENT if rest > 0 else -CENT
    return out


def readings_annex(db, own, labels):
    """The stored single readings below their charges, for the annex on demand:
    [{label, rows, kwh, cost, price, unpriced}], in true time order. The base
    fee is stored per reading (EUR). kwh and cost count priced readings only, so
    that cost / kWh is right; unpriced says how many had no price. labels: {session id:
    number in the statement's table}."""
    if not own:
        return []
    by_session = {}
    marks = ",".join("?" * len(own))
    for r in fm.order_readings(db.execute(
            f"SELECT * FROM charge_readings WHERE session_id IN ({marks})", [s["id"] for s in own]).fetchall()):
        fee, price = r["tibber_grundgebuehr"] or 0, r["tibber_price"]
        by_session.setdefault(r["session_id"], []).append({
            "day": f"{r['timestamp'][8:10]}.{r['timestamp'][5:7]}.", "time": r["timestamp"][11:16],
            "meter_start": r["meter_start"], "meter_end": r["meter_end"], "kwh": r["kwh"] or 0,
            "price": price, "fee": fee, "cost": None if price is None else (r["kwh"] or 0) * price + fee})
    out = []
    for s in own:
        rows = by_session.get(s["id"], [])
        priced = [r for r in rows if r["cost"] is not None]
        kwh, eur = sum(r["kwh"] for r in priced), sum(r["cost"] for r in priced)
        out.append({"label": labels[s["id"]], "rows": rows, "kwh": kwh, "cost": eur,
                    "price": eur / kwh if kwh else None, "unpriced": len(rows) - len(priced)})
    return out


def _flat_cost(s, rate):
    return s["cost_pauschale"] if s["cost_pauschale"] is not None else (s["total_kwh"] or 0) * rate


def statement(db, year, month, own, flat_rate, year_rows, labels):
    """Everything the statement and its 'basis' page need for one month.

    own: the vehicle's home charges of the month. flat_rate: EUR/kWh of the
    tariff table. year_rows: [(ym, kWh, flat-rate cost, cost at the stored
    15-minute prices, kWh of that cost)] of the vehicle's home charges in this
    year, for the comparison of both methods. labels: see readings_annex."""
    method = method_for(db, year) if year and month else FLAT
    bill = bill_for(db, f"{year}-{month.zfill(2)}") if year and month else None
    kwhs = [s["total_kwh"] or 0 for s in own]
    flat_total = sum(_flat_cost(s, flat_rate) for s in own)
    actual_total, parts = split(kwhs, bill["amount"], bill["kwh"]) if bill else (None, [])

    billed = method == ACTUAL and bill is not None
    if not billed:
        raw = [Decimal(str(_flat_cost(s, flat_rate))) for s in own]
        parts = _line_amounts(Decimal(f"{flat_total:.2f}"), raw)
    rows = {s["id"]: float(c) for s, c in zip(own, parts)}

    # Estimate of the months without a bill. With Tibber it is what the bill will
    # say: the household's average of the month plus the monthly fees. Otherwise
    # the stored prices while the car charged, which is only close to it.
    house, this_month = tibber_api.months(db), date.today().strftime("%Y-%m")
    months = []
    for ym, kwh, flat, dyn, dyn_kwh in year_rows:
        b, h = bill_for(db, ym), house.get(ym)
        if h:
            part = 1.0 if h["complete"] else tibber_api.elapsed(db, ym)
            est = (h["cost"] + (tibber_api.fee(db, ym) or 0) * part) / h["kwh"] * (kwh or 0)
        else:
            est = dyn if dyn is not None and (dyn_kwh or 0) >= 0.98 * (kwh or 0) else None
        months.append({
            "label": f"{ym[5:]}/{ym[:4]}", "kwh": kwh or 0, "flat": flat or 0, "estimate": est, "tibber": bool(h),
            "running": not b and (not h["complete"] if h else ym >= this_month),
            "actual": float(cost(kwh, b["amount"], b["kwh"])) if b and kwh else None})
    # The year is judged by its finished months: a few days say nothing about a month.
    known = [m for m in months if not m["running"] and (m["actual"] is not None or m["estimate"] is not None)]
    this = house.get(f"{year}-{month.zfill(2)}") if year and month else None
    fee = tibber_api.fee(db, f"{year}-{month.zfill(2)}") if this else None

    official = OFFICIAL_FLAT.get(int(year)) if year and str(year).isdigit() else None
    is_official = official is not None and abs(official - flat_rate) < 1e-9
    unmetered = [s for s in own if s["meter_start"] is None or s["meter_end"] is None]
    # Energy that is not what the meter says (typed in by hand): the basis page
    # names it. Same tolerance as the reconciliation of the statement.
    edited = [s for s in own if s not in unmetered
              and abs((s["total_kwh"] or 0) - (s["meter_end"] - s["meter_start"])) > 0.05]
    return {
        "method": method,
        "missing_bill": method == ACTUAL and bill is None,
        "bill": bill,
        "price": bill["price"] if billed else flat_rate,
        "total": float(actual_total) if billed else flat_total,
        "rows": rows,
        "flat_total": flat_total,
        "actual_total": float(actual_total) if bill else None,
        "months": months,
        "year": {"months": len(known), "flat": sum(m["flat"] for m in known),
                 "actual": sum(m["actual"] if m["actual"] is not None else m["estimate"] for m in known)},
        "tibber": any(m["tibber"] for m in months), "fee_missing": tibber_api.fees(db)[0] is None,
        "prefill": {"amount": round(this["cost"] + (fee or 0), 2), "kwh": round(this["kwh"], 3), "fees": fee}
                   if this and this["complete"] and not bill else None,
        "flat_official": is_official,
        "flat_should_be": official if official is not None and not is_official else None,
        "over_house": bool(bill and sum(kwhs) > bill["kwh"]),
        "unmetered": {"n": len(unmetered), "kwh": sum(s["total_kwh"] or 0 for s in unmetered),
                      "ids": ", ".join(labels[s["id"]] for s in unmetered)},
        "edited": {"n": len(edited), "kwh": sum(s["total_kwh"] or 0 for s in edited),
                   "ids": ", ".join(labels[s["id"]] for s in edited)},
    }
