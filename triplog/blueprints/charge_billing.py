"""Billing of home charging: choice of the method per year, the supplier's
monthly electricity bill, and the export of the charges with every stored value.
The calculation is in ladekosten.py, the statement itself in charges.py."""

import csv
import io
from datetime import datetime, timezone

import charge_guard
import charge_parts
import fahrzeugmodell as fm
import ladekosten
from input_checks import day
from flask import Blueprint, Response, jsonify, request
from flask_login import current_user

from app import (_translations, active_vehicle, admin_required,
                 allowed_vehicle_ids, get_db, get_language)

charge_billing_bp = Blueprint("charge_billing", __name__)


def _err(key, status=400):
    t = _translations.get(get_language(), _translations["DE"])
    return jsonify({"error": t[key]}), status


@charge_billing_bp.route("/api/charge/billing-method", methods=["POST"])
@admin_required
def set_billing_method():
    """{year, method}: 'flat' or 'actual', for the whole calendar year."""
    d = request.get_json(silent=True) or {}
    db = get_db()
    year = str(d.get("year", ""))
    if (len(year) == 4 and year.isdigit() and d.get("method") in ladekosten.METHODS
            and d["method"] != ladekosten.method_for(db, year) and charge_guard.locked(db, year + "-01-01")):
        return charge_guard.conflict(db)
    try:
        ladekosten.set_method(db, d.get("year"), d.get("method"))
        db.commit()
    except ValueError:
        return _err("err_billing_method")
    finally:
        db.close()
    return jsonify({"ok": True})


@charge_billing_bp.route("/api/charge/electricity-bill", methods=["POST"])
@admin_required
def save_electricity_bill():
    """{ym, amount, kwh, fees, ref}: the supplier's bill of one month; fees is
    optional. Amount and kWh both empty removes it."""
    d = request.get_json(silent=True) or {}
    ym = str(d.get("ym") or "")
    db = get_db()
    if len(ym) == 7 and charge_guard.locked(db, ym + "-01"):
        return charge_guard.conflict(db)
    try:
        if not str(d.get("amount") or "").strip() and not str(d.get("kwh") or "").strip():
            ladekosten.delete_bill(db, ym)
        else:
            ladekosten.save_bill(db, ym, ladekosten.parse_amount(d.get("amount")),
                                 ladekosten.parse_amount(d.get("kwh")), str(d.get("ref") or ""),
                                 ladekosten.parse_amount(d["fees"]) if str(d.get("fees") or "").strip() else None)
        db.commit()
        return jsonify({"ok": True, "bill": ladekosten.bill_for(db, ym)})
    except ValueError:
        return _err("err_bill_values")
    finally:
        db.close()


# ── Export with all stored values ───────────────────────────

EXPORT_HEAD = [
    "Zeile", "Ladung-ID", "Nr", "Fahrzeug", "Art", "Ort", "Anbieter", "Beginn", "Ende", "Beginn UTC",
    "Dauer (min)", "kWh", "Ø kW", "Zähler Start", "Zähler Ende", "km-Stand", "Strecke (km)",
    "SoC Start (%)", "SoC Ende (%)", "Preis (EUR/kWh)", "Grundgebühr (EUR je Messung)", "Dynamisch (EUR)",
    "Pauschale (EUR)", "Betrag (EUR)", "Breite", "Länge", "Von Hand geändert", "Notiz"]


def _dec(v):
    return "" if v is None or v == "" else str(v).replace(".", ",")


def _text(v):
    """Free text for a spreadsheet: no line breaks, never read as a formula."""
    s = " ".join(str(v or "").split())
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def _utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if epoch is not None else ""


@charge_billing_bp.route("/charges/export/all")
def export_all():
    """Every charge of the vehicle with all stored values, below each charge its
    single readings (time, kWh, meter, price), the electricity bills and the
    household's hours from Tibber (price and kWh, also without charging). The
    whole history unless from/to are given; the shared date range of the lists
    is neither used nor changed. Column 'Zeile' tells the kinds apart, so sums
    over one kind stay right."""
    db = get_db()
    try:
        v = active_vehicle(db)
        plate = request.args.get("vehicle") or (v["plate"] if v else "")
        allowed = allowed_vehicle_ids(db, current_user)
        row = db.execute("SELECT id FROM vehicles WHERE plate = ?", (plate,)).fetchone()
        if not plate or (allowed is not None and (row is None or row["id"] not in allowed)):
            return _err("err_admin_required", 403)
        date_from, date_to = day(request.args.get("from")), day(request.args.get("to"))
        lo, hi = date_from or "0000", (date_to + "T23:59:59") if date_to else "9999"

        sessions = charge_parts.sessions_with_distances(
            db, "vehicle_plate = ? AND start_time >= ? AND start_time <= ?", (plate, lo, hi))
        ids = {s["id"] for s in sessions}
        readings, orphans = {}, []
        for r in fm.order_readings(db.execute(
                "SELECT * FROM charge_readings WHERE vehicle_plate = ? OR session_id IN "
                "(SELECT id FROM charge_sessions WHERE vehicle_plate = ?)", (plate, plate)).fetchall()):
            if r["session_id"] in ids:
                readings.setdefault(r["session_id"], []).append(r)
            elif r["session_id"] is None and lo <= (r["timestamp"] or "") <= hi:
                orphans.append(r)
        places = {r["name"]: r for r in db.execute(
            "SELECT cl.name, cl.is_home, COALESCE(op.name, cl.operator, '') AS op_name FROM charge_locations cl "
            "LEFT JOIN operators op ON cl.operator_id = op.id").fetchall()}
        rate = fm.flat_rates(db.execute("SELECT valid_from, pauschale_kwh FROM charge_tariffs").fetchall())
        bills = db.execute("SELECT * FROM electricity_bills WHERE ym >= ? AND ym <= ? ORDER BY ym",
                           (lo[:7], hi[:7])).fetchall() if allowed is None else []
        hours = db.execute("SELECT * FROM tibber_hours WHERE local >= ? AND local <= ? ORDER BY start",
                           (lo, hi)).fetchall() if allowed is None else []
    finally:
        db.close()

    out = io.StringIO()
    w = csv.DictWriter(out, EXPORT_HEAD, delimiter=";", restval="")
    w.writeheader()

    def reading(r, s=None):
        dyn = None if r["tibber_price"] is None else round(
            (r["kwh"] or 0) * r["tibber_price"] + (r["tibber_grundgebuehr"] or 0), 4)
        w.writerow({
            "Zeile": "Messung", "Ladung-ID": s["id"] if s else "", "Nr": (s["session_number"] or "") if s else "",
            "Fahrzeug": _text(r["vehicle_plate"]), "Beginn": r["timestamp"] or "", "Beginn UTC": _utc(r["_utc"]),
            "kWh": _dec(r["kwh"]), "Zähler Start": _dec(r["meter_start"]), "Zähler Ende": _dec(r["meter_end"]),
            "km-Stand": _dec(r["odometer"]), "SoC Start (%)": _dec(r["soc"]),
            "Preis (EUR/kWh)": _dec(r["tibber_price"]),
            "Grundgebühr (EUR je Messung)": _dec(r["tibber_grundgebuehr"]), "Dynamisch (EUR)": _dec(dyn)})

    for s in sessions:
        rs = readings.get(s["id"], [])
        place = places.get(s["location_name"])
        ext, home = bool(s["is_external"]), bool(place and place["is_home"])
        flat = s["cost_pauschale"]
        if flat is None and (home or not ext) and s["total_kwh"]:
            flat = round(s["total_kwh"] * rate(s["start_time"]), 4)
        # A low-energy handshake may precede the displayed start. Use
        # the matching reading's DST fold, including in the repeated hour.
        visible = charge_parts.visible_readings(rs) if rs else []
        start = next((r["_utc"] for r in visible if r["timestamp"] == s["start_time"]), None)
        if start is None:
            start = fm.order_readings([{"timestamp": s["start_time"]}])[0]["_utc"]
        w.writerow({
            "Zeile": "Ladung", "Ladung-ID": s["id"], "Nr": s["session_number"] or "",
            "Fahrzeug": _text(s["vehicle_plate"]), "Art": "Wallbox" if not ext else ("Zuhause" if home else "Extern"),
            "Ort": _text(s["location_name"]), "Anbieter": _text(s["operator"] or (place["op_name"] if place else "")),
            "Beginn": s["start_time"] or "", "Ende": s["end_time"] or "", "Beginn UTC": _utc(start),
            "Dauer (min)": _dec(s["duration_minutes"]), "kWh": _dec(s["total_kwh"]), "Ø kW": _dec(s["avg_kw"]),
            "Zähler Start": _dec(s["meter_start"]), "Zähler Ende": _dec(s["meter_end"]),
            "km-Stand": _dec(s["odometer"]), "Strecke (km)": _dec(s["distance"]),
            "SoC Start (%)": _dec(s["soc_start"]), "SoC Ende (%)": _dec(s["soc_end"]),
            "Preis (EUR/kWh)": _dec(s["avg_tibber_price"]), "Dynamisch (EUR)": _dec(s["cost_tibber"]),
            "Pauschale (EUR)": _dec(flat), "Betrag (EUR)": _dec(s["cost_total"]),
            "Breite": _dec(s["lat"]), "Länge": _dec(s["lon"]),
            "Von Hand geändert": _text(s["manual_fields"]), "Notiz": _text(s["note"])})
        for r in rs:
            reading(r, s)
    for r in orphans:
        reading(r)
    for b in bills:
        w.writerow({"Zeile": "Stromrechnung", "Beginn": b["ym"], "kWh": _dec(b["kwh"]),
                    "Preis (EUR/kWh)": _dec(round(b["amount"] / b["kwh"], 6)), "Betrag (EUR)": _dec(b["amount"]),
                    "Notiz": _text(b["ref"])})

    for h in hours:
        w.writerow({"Zeile": "Haushalt-Stunde", "Beginn": h["local"] + ":00", "Beginn UTC": h["start"],
                    "kWh": _dec(h["kwh"]), "Preis (EUR/kWh)": _dec(h["price"])})

    label = "_".join(x for x in (plate, date_from, date_to) if x).replace(" ", "-")
    label = "".join(c for c in label if c.isascii() and (c.isalnum() or c in "-_")) or "alle"
    return Response(b"\xef\xbb\xbf" + out.getvalue().encode("utf-8"), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=ladungen_alle-daten_{label}.csv"})
