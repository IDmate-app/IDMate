"""Statement at actual cost: average price of the supplier's monthly bill x kWh
of the wallbox, chosen per calendar year; the basis page with its sources; the
export with all stored values."""

import csv
import io

import pytest

import ladekosten as lk


@pytest.fixture
def client(app_module, db):
    db.execute("INSERT INTO vehicles (id, plate, device) VALUES (1, 'EV1', 'dev1'), (2, 'EV2', 'dev2')")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) "
               "VALUES (1, 'admin', 'x', 1, 1), (2, 'gast', 'x', 0, 1)")
    db.execute("INSERT INTO user_vehicle_access (user_id, vehicle_id) VALUES (2, 1)")
    db.execute("INSERT INTO charge_tariffs (valid_from, pauschale_kwh) VALUES ('2027-01-01', 0.32)")
    rows = [  # id, plate, start, end, ext, m0, m1, kwh, dyn, flat, total, note
        (1, 'EV1', '2027-01-03T01:00:00', '2027-01-03T03:00:00', 0, 1000.0, 1010.01, 10.01, 3.10, 3.2032, None, '=1+1'),
        (2, 'EV1', '2027-01-09T01:00:00', '2027-01-09T03:00:00', 0, 1010.01, 1020.02, 10.01, 3.30, 3.2032, None, None),
        (3, 'EV1', '2027-01-19T01:00:00', '2027-01-19T03:00:00', 0, 1020.02, 1030.03, 10.01, 3.60, 3.2032, None, None),
        (4, 'EV1', '2027-02-02T01:00:00', '2027-02-02T03:00:00', 0, 1030.03, 1050.03, 20.0, None, 6.4, None, None),
        (5, 'EV1', '2027-01-20T12:00:00', '2027-01-20T12:30:00', 1, None, None, 40.0, None, None, 23.60, 'Schnelllader'),
        (6, 'EV2', '2027-02-05T01:00:00', '2027-02-05T03:00:00', 0, 1050.03, 1055.03, 5.0, 1.0, 1.6, None, None),
    ]
    for r in rows:
        db.execute("INSERT INTO charge_sessions (id, vehicle_plate, start_time, end_time, is_external, meter_start, "
                   "meter_end, total_kwh, cost_tibber, cost_pauschale, cost_total, note, odometer) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1000 + 100 * ?)", (*r, r[0]))
    for i, (ts, a, b, kwh, price) in enumerate([
            ('2027-01-03T01:00:00', 1000.0, 1005.0, 5.0, 0.25), ('2027-01-03T01:15:00', 1005.0, 1010.01, 5.01, 0.2612)]):
        db.execute("INSERT INTO charge_readings (timestamp, vehicle_plate, meter_start, meter_end, kwh, tibber_price, "
                   "tibber_grundgebuehr, odometer, soc, session_id) VALUES (?, 'EV1', ?, ?, ?, ?, 0.02, 1100, ?, 1)",
                   (ts, a, b, kwh, price, 40 + i))
    db.commit()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as c:
        with c.session_transaction() as s:
            s["_user_id"] = "1"
        yield c


def _bill(client, **kw):
    return client.post("/api/charge/electricity-bill",
                       json={"ym": "2027-01", "amount": "1.234,50", "kwh": "3000", **kw})


def _print(client, month="01", **kw):
    r = client.get("/charges/print", query_string={"year": "2027", "month": month, **kw})
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _edit(client, month="01", **kw):
    r = client.get("/charges/statement", query_string={"year": "2027", "month": month, **kw})
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_amounts_are_read_the_german_way_and_never_guessed():
    assert lk.parse_amount("1.234,50") == lk.parse_amount("1234.50") == lk.parse_amount("1,234.50") == 1234.5
    assert lk.parse_amount("812,375") == 812.375 and lk.parse_amount("0.321") == 0.321
    for bad in ("", None, "0", "-5", "abc", "1.234", "1,2,3"):   # 1.234: thousand or one?
        with pytest.raises(ValueError):
            lk.parse_amount(bad)


def test_cents_of_the_charges_add_up_to_the_total():
    total, parts = lk.split([10.01, 10.01, 10.01], 1234.5, 3000)
    assert str(total) == "12.36"                                  # 30.03 x 0.4115 = 12.357
    assert sum(parts) == total and [str(p) for p in parts] == ["4.12", "4.12", "4.12"]
    for kwhs in ([0.1] * 37, [7.77, 0, 13.13, 22.2], [None, 1.5], []):
        total, parts = lk.split(kwhs, 337.7, 812.37)
        assert sum(parts) == total and all(p >= 0 for p in parts)


def test_flat_rate_stays_the_default_and_names_its_source(client):
    html = _print(client)
    assert "Strompreispauschale 2027: 32 ct/kWh" in html and "<b>32,0 ct/kWh</b>" in html
    assert "Grundlagen der Abrechnung" in html and "Rn. 30" in html
    assert "61243-0001" in html and "1. Halbjahr 2026" in html
    assert "IV C 5 - S 2334/00087/014/013" in html and "BStBl I 2025 S. 1929" in html
    assert "S 2334.1.1-73/11 St36" in html
    assert "Grundlagen der Abrechnung" not in _print(client, basis="0")


def test_agreed_price_is_not_called_the_official_flat_rate(client, db):
    db.execute("UPDATE charge_tariffs SET pauschale_kwh = 0.40 WHERE valid_from = '2027-01-01'")
    db.commit()
    html = _print(client)
    assert "vereinbarten Strompreis von 40 ct/kWh" in html and "61243-0001" not in html
    assert "Die Strompreispauschale 2027 beträgt 32 ct/kWh" in _edit(client)


def test_actual_cost_replaces_price_rows_and_total(client):
    assert client.post("/api/charge/billing-method", json={"year": "2027", "method": "actual"}).status_code == 200
    html = _edit(client)
    assert "Für Januar 2027 fehlt die Stromrechnung" in html and 'id="printBtn" disabled' in html
    html = _print(client)
    assert "Grundlagen der Abrechnung" not in html                 # nothing to explain without a bill
    assert _bill(client, fees="24,50", ref="Muster-Rechnung 4711").status_code == 200
    html = _print(client)
    assert 'id="printBtn" disabled' not in _edit(client)
    assert "41,1500 ct/kWh" in html and html.count("4,12 €") == 3 and "<b>12,36 €</b>" in html
    assert "1.210,00 €" in html and "24,50 €" in html           # energy and monthly fees
    assert "Muster-Rechnung 4711" in html and "dynamischem Stromtarif" in html
    assert "61243-0001" not in html
    # for orientation: flat rate, bill, stored prices
    html = _edit(client)
    assert "9,61&nbsp;€<small>32,0 ct" in html and "12,36&nbsp;€<small>41,2 ct" in html and "≈ 12,36" not in html
    # February has no bill: blocked, January does not change
    assert "Für Februar 2027 fehlt die Stromrechnung" in _edit(client, "02")
    # the statistics page uses the same price: 100 km with 10.01 kWh x 0.4115
    stats = _print(client, stats="1")
    line = next(l for l in stats.splitlines() if "const dataCost = [" in l)
    assert line.rstrip().endswith("4.12];")


def test_energy_that_is_not_from_the_meter_is_named(client, db):
    db.execute("UPDATE charge_sessions SET total_kwh = 9.0 WHERE id = 2")
    db.execute("DELETE FROM charge_sessions WHERE id = 1")
    db.commit()
    # the number is the one in the statement's table, not the database id
    assert "Abweichend von der Zählerdifferenz angesetzt: 9,00 kWh (Ladung 1)" in _print(client)


def test_quarter_hour_values_only_on_demand(client):
    assert "Anhang: Viertelstundenwerte" not in _print(client)
    html = _print(client, readings="1")
    assert "Anhang: Viertelstundenwerte" in html
    assert ">26,12<" in html and ">1,2700<" in html                # price in ct, 5 kWh x 0.25 + 0.02
    assert ">10,010<" in html and ">25,96<" in html and ">2,60<" in html   # sum of charge 1 with base fee
    assert "Keine Viertelstundenwerte mit Preis gespeichert." in html      # charges 2 and 3


def test_bill_input_is_checked_and_can_be_removed(client, db):
    assert _bill(client, kwh="0").status_code == 400
    assert _bill(client, amount="1.234").status_code == 400
    assert _bill(client, ym="2027-13").status_code == 400
    assert _bill(client, fees="2000").status_code == 400           # more than the bill
    assert client.post("/api/charge/billing-method", json={"year": "2027", "method": "x"}).status_code == 400
    assert _bill(client).status_code == 200
    assert _bill(client, amount="", kwh="").status_code == 200
    assert db.execute("SELECT COUNT(*) FROM electricity_bills").fetchone()[0] == 0


def test_only_admins_change_the_billing(client):
    with client.session_transaction() as s:
        s["_user_id"] = "2"
    assert _bill(client).status_code == 403
    assert client.post("/api/charge/billing-method", json={"year": "2027", "method": "actual"}).status_code == 403


def _export(client, **q):
    r = client.get("/charges/export/all", query_string=q)
    assert r.status_code == 200 and r.get_data().startswith(b"\xef\xbb\xbf")
    return r, list(csv.DictReader(io.StringIO(r.get_data()[3:].decode()), delimiter=";"))


def test_export_has_every_charge_with_its_readings(client):
    _bill(client)
    r, rows = _export(client)
    assert "ladungen_alle-daten_EV1.csv" in r.headers["Content-Disposition"]
    assert [x["Zeile"] for x in rows] == ["Ladung", "Messung", "Messung"] + ["Ladung"] * 4 + ["Stromrechnung"]
    first, m1, m2 = rows[:3]
    assert first["Beginn UTC"] == "2027-01-03T00:00:00Z" and first["kWh"] == "10,01"
    assert first["Notiz"] == "'=1+1"                               # never a formula
    assert m2["Beginn"] == "2027-01-03T01:15:00" and m2["Preis (EUR/kWh)"] == "0,2612"
    assert m1["Dynamisch (EUR)"] == "1,27" and m2["Zähler Ende"] == "1010,01" and m2["SoC Start (%)"] == "41,0"
    ext = next(x for x in rows if x["Art"] == "Extern")
    assert ext["Betrag (EUR)"] == "23,6" and ext["Pauschale (EUR)"] == ""
    assert rows[-1]["Beginn"] == "2027-01" and rows[-1]["Betrag (EUR)"] == "1234,5"


def test_export_period_and_access(client):
    _, rows = _export(client, **{"from": "2027-02-01", "to": "2027-02-28"})
    assert [x["Ladung-ID"] for x in rows] == ["4"]
    _, rows = _export(client, vehicle="EV2")
    assert [x["Ladung-ID"] for x in rows if x["Zeile"] == "Ladung"] == ["6"]
    _bill(client)
    with client.session_transaction() as s:
        s["_user_id"] = "2"
    assert client.get("/charges/export/all?vehicle=EV2").status_code == 403
    _, rows = _export(client)
    assert not [x for x in rows if x["Zeile"] == "Stromrechnung"]   # household data: not for restricted users
