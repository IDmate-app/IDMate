"""Regression cases for metered energy, invoice consistency and charging times."""

import csv
import io
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

import config
import ladekosten


@pytest.fixture
def admin(app_module, db, monkeypatch):
    monkeypatch.setattr(config, "CHARGE_WEBHOOK_TOKEN", "test-token")
    db.execute("INSERT INTO vehicles (id,plate,device) VALUES (1,'EV1','')")
    db.execute("INSERT INTO users (id,username,password_hash,is_admin,active_vehicle_id) VALUES (1,'test','x',1,1)")
    db.execute("INSERT INTO charge_tariffs(valid_from,pauschale_kwh) VALUES ('2025-01-01',0.34)")
    db.commit()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as client:
        with client.session_transaction() as s:
            s["_user_id"] = "1"
        yield client


def meter(db, start, amounts, initial=100):
    for i, kwh in enumerate(amounts):
        stamp = datetime.fromisoformat(start) + timedelta(minutes=i * 15)
        db.execute("INSERT INTO charge_readings (timestamp, vehicle_plate, kwh, meter_start, meter_end, tibber_price) "
                   "VALUES (?, 'EV1', ?, ?, ?, 0.25)", (stamp.isoformat(), kwh, initial, initial + kwh))
        initial += kwh
    db.commit()


def freeze(db):
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('charge_billed_until','2026-01-31')")
    db.commit()


def sessions(db):
    return [dict(r) for r in db.execute("SELECT * FROM charge_sessions ORDER BY start_time")]


@pytest.mark.parametrize("start,amounts", [("23:30", [2] * 6), ("23:45", [.1, 2, 2, 2])])
def test_rebuild_keeps_both_sides_of_midnight(admin, db, app_module, start, amounts):
    meter(db, "2026-01-31T" + start, amounts)
    app_module.rebuild_charge_sessions(db)
    original, = sessions(db)
    freeze(db)
    for since in (None, "2026-02-01T00:15:00", None):
        app_module.rebuild_charge_sessions(db, since=since)
        current, = sessions(db)
        assert current["total_kwh"] == sum(amounts)
        assert current["cost_pauschale"] == original["cost_pauschale"]
        assert db.execute("SELECT count(*) FROM charge_readings WHERE session_id=?",
                          (current["id"],)).fetchone()[0] == len(amounts)
        if start == "23:30":
            assert current == original


def test_overlapping_months_warn_without_rewriting(admin, db):
    db.executemany("INSERT INTO charge_sessions (vehicle_plate, session_number, start_time, end_time, "
                   "meter_start, meter_end, total_kwh) VALUES ('EV1', ?, ?, '2026-02-01T01:00:00', ?, 112, ?)",
                   [("41", "2026-01-31T23:30:00", 100, 12), ("42", "2026-02-01T00:00:00", 104, 8)])
    freeze(db)
    before = sessions(db)
    html = admin.get("/charges/statement?year=2026&month=02").get_data(as_text=True)
    assert "41 / 42" in html and 'id="reconOk"' not in html
    assert sessions(db) == before


def test_tariff_change_and_deletion_only_affect_open_charges(admin, db, app_module):
    meter(db, "2026-01-04T08:00", [2] * 5)
    meter(db, "2026-02-04T08:00", [2] * 5, 110)
    app_module.rebuild_charge_sessions(db)
    freeze(db)
    before, after = sessions(db)
    for price in (.38, .32):
        assert admin.post("/api/charge/tariffs", json={"valid_from": "2026-01-01",
                                                       "pauschale_kwh": price}).status_code == 200
        frozen, changed = sessions(db)
        assert frozen == before and changed["id"] == after["id"]
        assert changed["cost_pauschale"] == pytest.approx(10 * price)
        assert changed["cost_diff"] == pytest.approx(10 * price - 2.50)
    key = db.execute("SELECT id FROM charge_tariffs WHERE valid_from='2026-01-01'").fetchone()[0]
    assert admin.delete(f"/api/charge/tariffs/{key}").status_code == 200
    assert sessions(db) == [before, after]


@pytest.mark.parametrize("field,value", [("total_kwh", 4.92), ("total_kwh", 5.07),
                                         ("cost_pauschale", 1.90), ("cost_tibber", 1.29)])
def test_split_refuses_changed_totals_before_writing(admin, db, app_module, field, value):
    meter(db, "2026-01-10T10:00", [2.5, 2.5])
    app_module.rebuild_charge_sessions(db)
    db.execute(f"UPDATE charge_sessions SET {field} = ?", (value,))
    freeze(db)
    before = sessions(db)
    r = admin.post("/api/charge/sessions/1/split", json={"at": ["2026-01-10T10:15:00"]})
    assert r.status_code == 409 and r.json["error"]
    assert sessions(db) == before
    assert not db.execute("SELECT 1 FROM charge_splits").fetchone()
    assert db.execute("SELECT count(*) FROM charge_readings WHERE session_id=1").fetchone()[0] == 2


@pytest.mark.parametrize("day,end", [("2026-03-29", "05:00"), ("2026-10-25", "03:00")])
def test_metadata_and_corrected_duration(admin, db, day, end):
    db.execute("INSERT INTO charge_sessions (vehicle_plate,start_time,end_time,total_kwh,duration_minutes,avg_kw) "
               "VALUES ('EV1',?,?,24,180,8)", (day + "T01:00", day + "T" + end))
    db.commit()
    for payload, expected in [({"note": "OK", "total_kwh": "24"}, (180, 8)),
                              ({"end_time": day + "T" + end[:2] + ":30"}, (210, 6.86))]:
        assert admin.post("/api/charge/sessions/1", json=payload).status_code == 200
        row, = sessions(db)
        assert (row["duration_minutes"], row["avg_kw"]) == expected


def test_export_uses_visible_start_and_skips_negative_distance(admin, db, app_module):
    meter(db, "2026-01-04T08:00", [.1, 2, 2])
    db.execute("UPDATE charge_readings SET odometer=1000")
    db.execute("INSERT INTO charge_sessions (vehicle_plate, is_external, start_time, odometer) "
               "VALUES ('EV1',1,'2026-01-05T08:00:00',998)")
    db.commit()
    app_module.rebuild_charge_sessions(db)
    text = admin.get("/charges/export/all").data.decode("utf-8-sig")
    row = next(csv.DictReader(io.StringIO(text), delimiter=";"))
    assert row["Beginn"] == "2026-01-04T08:15:00"
    assert row["Beginn UTC"] == "2026-01-04T07:15:00Z"
    assert not row["Strecke (km)"]
    assert "km prüfen" in admin.get("/charges?from=2026-01-01&to=2026-01-04").get_data(as_text=True)


def test_print_lines_and_actual_statistic(admin, db, app_module):
    for i in range(3):
        meter(db, f"2026-01-0{i+2}T08:00", [10.01], 100 + 10.01 * i)
    app_module.rebuild_charge_sessions(db)
    own = sessions(db)
    bill = ladekosten.statement(db, "2026", "01", own, .34, [], {})
    assert sum(Decimal(str(v)) for v in bill["rows"].values()) == Decimal("10.21")
    assert sessions(db) == own
    meter(db, "2026-01-06T08:00", [10.47], 130.03)
    app_module.rebuild_charge_sessions(db)
    assert admin.post("/api/charge/billing-method", json={"year": "2026", "method": "actual"}).status_code == 200
    assert admin.post("/api/charge/electricity-bill",
                      json={"ym": "2026-01", "kwh": "400", "amount": "100"}).status_code == 200
    from blueprints import charge_statement
    from unittest.mock import patch
    with patch.object(charge_statement, "render_template", wraps=charge_statement.render_template) as render:
        html = admin.get("/charges/print?year=2026&month=01&stats=1").get_data(as_text=True)
    stats = render.call_args.kwargs["stats_data"]
    january = next(m for m in stats["monthly"] if m["label"] == "01/2026")
    assert january["cost"] == stats["month_cost"] == 10.13
    assert html.count("<b>10,13 €</b>") == 2                    # statement and statistics


def post_reading(admin, **values):
    return admin.post("/api/charge/reading", json={"vehicle": "EV1", "kwh": 2, **values},
                      headers={"Authorization": "Bearer test-token"})


@pytest.mark.parametrize("timestamp", [None, "", "2026-01-01", "nonsense", "2026-13-03T08:00:00Z"])
def test_invalid_timestamp_cannot_create_a_reading(admin, db, timestamp):
    r = post_reading(admin, timestamp=timestamp)
    assert r.status_code == 400 and r.json["field"] == "timestamp"
    assert not sessions(db) and not db.execute("SELECT 1 FROM charge_readings").fetchone()


@pytest.mark.parametrize("fields,expected", [({}, None), ({"tibber_price": None}, None),
                                              ({"tibber_price": 0}, 0), ({"tibber_price": -.1}, -.2)])
def test_price_unknown_or_zero_and_legacy_utc(admin, db, fields, expected):
    assert post_reading(admin, timestamp="2026-01-31 23:30", **fields).status_code == 200
    row, = sessions(db)
    assert row["start_time"] == "2026-02-01T00:30:00"
    assert row["cost_tibber"] == expected


def test_tariff_change_inside_month_shows_both_rates(admin, db, app_module):
    meter(db, "2026-01-04T08:00", [2] * 5)
    meter(db, "2026-01-24T08:00", [2] * 5, 110)
    app_module.rebuild_charge_sessions(db)
    assert admin.post("/api/charge/tariffs", json={"valid_from": "2026-01-15", "pauschale_kwh": .38}).status_code == 200
    freeze(db)
    for price in (.38, .45):
        assert admin.post("/api/charge/tariffs", json={"valid_from": "2026-01-15",
                                                       "pauschale_kwh": price}).status_code == 200
        html = admin.get("/charges/print?year=2026&month=01").get_data(as_text=True)
        assert '<td class="num">34,0</td>' in html and '<td class="num">38,0</td>' in html
        assert 'Ø Strompreis</span><b>36,00 ct/kWh' in html and '7,20 €' in html


@pytest.mark.parametrize("unknown,estimate", [(3, None), (2, 24.50), (1, 24.75)])
def test_partial_price_coverage_uses_only_priced_energy(admin, db, app_module, monkeypatch, unknown, estimate):
    meter(db, "2026-01-04T08:00", [100 - unknown, unknown])
    db.execute("UPDATE charge_readings SET tibber_price=NULL WHERE id=2")
    db.commit()
    app_module.rebuild_charge_sessions(db)
    original = ladekosten.statement
    result = {}

    def capture(*args):
        result.update(original(*args))
        return result

    monkeypatch.setattr(ladekosten, "statement", capture)
    assert admin.get("/charges/print?year=2026&month=01").status_code == 200
    assert result["months"][0]["estimate"] == estimate


def test_open_csv_reading_on_first_day_after_cutoff(admin, db, app_module):
    freeze(db)
    csv_bytes = b"Datum,Auto,Verbrauch_kWh\n2026-02-01 00:00,EV1,2\n"
    r = admin.post("/api/charge/import", data={"file": (io.BytesIO(csv_bytes), "sample.csv")})
    assert r.json["imported"] == 1
    for since in (None, "2026-02-01T00:00:00"):
        app_module.rebuild_charge_sessions(db, since=since)
        row, = sessions(db)
        assert row["total_kwh"] == 2
        assert db.execute("SELECT session_id FROM charge_readings").fetchone()[0] == row["id"]


def test_tariff_update_survives_undo_and_csv_timestamp(admin, db, app_module):
    freeze(db)
    meter(db, "2026-02-01T10:00", [2.5, 2.5])
    db.execute("UPDATE charge_readings SET timestamp=replace(timestamp,'T',' ')")
    db.commit()
    app_module.rebuild_charge_sessions(db)
    url = "/api/charge/sessions/1"
    assert admin.post(url + "/split", json={"at": ["2026-02-01 10:15:00"]}).status_code == 200
    assert admin.post("/api/charge/tariffs", json={"valid_from": "2026-02-01", "pauschale_kwh": .38}).status_code == 200
    assert sum(s["cost_pauschale"] for s in sessions(db)) == pytest.approx(1.90)
    assert admin.post(url + "/unsplit", json={}).status_code == 200
    restored, = sessions(db)
    assert restored["cost_pauschale"] == pytest.approx(1.90)
    assert restored["cost_diff"] == pytest.approx(.65)


def test_split_keeps_four_decimal_cost_even_after_rebuild(admin, db, app_module):
    meter(db, "2026-03-04T10:00", [2.5, 2.5])
    db.execute("UPDATE charge_readings SET tibber_price=.25182")
    db.commit()
    app_module.rebuild_charge_sessions(db)
    original, = sessions(db)
    assert original["cost_tibber"] == 1.2591
    r = admin.post("/api/charge/sessions/1/split", json={"at": ["2026-03-04T10:15:00"]})
    assert r.status_code == 200
    for _ in range(2):
        parts = sessions(db)
        assert len(parts) == 2
        for key in ("total_kwh", "cost_tibber", "cost_pauschale", "cost_diff"):
            assert sum(Decimal(str(part[key])) for part in parts) == Decimal(str(original[key]))
        app_module.rebuild_charge_sessions(db)


def test_changed_odometer_hides_stale_distance_across_export_boundary(admin, db):
    db.executemany("INSERT INTO charge_sessions(vehicle_plate,start_time,odometer,distance,is_external) "
                   "VALUES('EV1', ?, ?, ?, 1)", [("2026-03-31T12:00", 1000, 20), ("2026-04-01T10:00", 1020, None)])
    db.commit()
    assert admin.post("/api/charge/sessions/2", json={"odometer": 998}).status_code == 200
    text = admin.get("/charges/export/all?to=2026-03-31").data.decode("utf-8-sig")
    row, = csv.DictReader(io.StringIO(text), delimiter=";")
    assert not row["Strecke (km)"]
    assert "km prüfen" in admin.get("/charges?from=2026-03-01&to=2026-03-31").get_data(as_text=True)


@pytest.mark.parametrize("i", range(48))
def test_tariff_cannot_reprice_billed_rows_without_amounts(admin, db, i):
    from blueprints.charge_statement import _billing
    kind = i % 6
    db.execute("DELETE FROM charge_tariffs")
    db.execute("INSERT INTO charge_tariffs(valid_from,pauschale_kwh) VALUES ('2025-01-01',0.34)")
    kwh = Decimal(125 + 875 * i) / 1000
    day = f"2026-01-{i % 31 + 1:02d}"
    stamp = day + "T23:59:00"
    price = Decimal("0.34")
    if kind == 2:
        db.execute("INSERT INTO charge_tariffs(valid_from,pauschale_kwh) VALUES ('2026-01-01',0.42)")
        price = Decimal("0.42")
    if kind == 3:
        # Even adding the very first tariff can price earlier dates.
        db.execute("DELETE FROM charge_tariffs")
    db.execute("INSERT INTO charge_sessions (vehicle_plate,start_time,total_kwh,is_external) "
               "VALUES ('EV1',?,?,?)", (stamp, float(kwh), (i // 6) % 2))
    freeze(db)
    before = sessions(db)

    def printed():
        rows = sessions(db)
        _billing(db, "2026", "01", "EV1", rows, {rows[0]["id"]: "1"})
        return rows[0]["cost_pauschale"]

    expected = float(price * kwh)
    assert printed() == pytest.approx(expected)
    old = list(map(tuple, db.execute("SELECT * FROM charge_tariffs ORDER BY id")))
    if kind == 2:
        r = admin.delete(f"/api/charge/tariffs/{old[-1][0]}")
    else:
        start = ["2025-01-01", day, None, "2026-02-01", "2026-02-01", day][kind]
        rate = 0.34 if kind == 5 else 0.51
        r = admin.post("/api/charge/tariffs", json={"valid_from": start, "pauschale_kwh": rate})
    assert printed() == pytest.approx(expected)
    assert before == sessions(db)
    if kind < 4:
        assert r.status_code == 409 and r.json["blocked"]
        assert list(map(tuple, db.execute("SELECT * FROM charge_tariffs ORDER BY id"))) == old
    else:
        assert r.status_code == 200
        assert db.execute("SELECT pauschale_kwh FROM charge_tariffs WHERE valid_from=?", (start,)).fetchone()[0] == rate
