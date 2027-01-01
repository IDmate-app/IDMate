"""Tibber (tibber_api.py, blueprints/tibber_admin.py): fetch of months and hours,
prefilled bill, comparison of both methods, and that no token ever leaves."""

import io
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

import tibber_api as tb

NOW = datetime(2027, 2, 10, 12, tzinfo=timezone.utc)


class Fake:
    """Answers like api.tibber.com: 3000 hours up to NOW, the last 5 without a
    meter value yet, price 0.30 EUR, 1 kWh per hour."""

    def __init__(self, total=3000, late=5):
        self.asked, self.total, self.late = [], total, late

    def _node(self, i):                              # i = hours before the newest
        t = (NOW - timedelta(hours=i)).astimezone(timezone(timedelta(hours=1)))
        return {"from": t.isoformat(timespec="milliseconds"), "unitPrice": 0.30, "consumption": None if i < self.late else 1.0}

    def __call__(self, req, timeout):
        assert req.full_url == tb.URL and req.get_header("Authorization") == "Bearer geheim"
        q = json.loads(req.data)
        self.asked.append(q)
        if "MONTHLY" in q["query"]:
            home = {"id": "h1", "currentSubscription": {"status": "running"}, "consumption": {"nodes": [
                {"from": "2026-12-01T00:00:00.000+01:00", "consumption": 900.0, "cost": 270.0},
                {"from": "2027-01-01T00:00:00.000+01:00", "consumption": 1000.0, "cost": 380.0},
                {"from": "2027-02-01T00:00:00.000+01:00", "consumption": None, "cost": None}]}}
            old = {"id": "h0", "currentSubscription": None, "consumption": {"nodes": []}}
            d = {"viewer": {"homes": [old, home]}}
        else:
            assert q["variables"]["home"] == "h1"
            a = int(q["variables"]["before"] or 0)
            b = min(a + tb.PAGE, self.total)
            d = {"viewer": {"home": {"consumption": {
                "pageInfo": {"startCursor": str(b), "hasPreviousPage": b < self.total},
                "nodes": [self._node(i) for i in range(b - 1, a - 1, -1)]}}}}
        return io.BytesIO(json.dumps({"data": d}).encode())


@pytest.fixture
def client(app_module, db):
    db.execute("INSERT INTO vehicles (id, plate, device) VALUES (1, 'EV1', 'dev1')")
    db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) "
               "VALUES (1, 'admin', 'x', 1, 1), (2, 'gast', 'x', 0, 1)")
    db.execute("INSERT INTO charge_tariffs (valid_from, pauschale_kwh) VALUES ('2027-01-01', 0.32)")
    db.execute("INSERT INTO charge_sessions (vehicle_plate, start_time, end_time, is_external, meter_start, meter_end, "
               "total_kwh, cost_tibber, cost_pauschale) VALUES ('EV1', '2027-01-03T01:00:00', '2027-01-03T10:00:00', 0, "
               "1000, 1100, 100, 25, 32), ('EV1', '2027-02-03T01:00:00', '2027-02-03T10:00:00', 0, 1100, 1150, 50, 12, 16)")
    db.commit()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as c:
        with c.session_transaction() as s:
            s["_user_id"] = "1"
        yield c


def test_sync_pages_back_and_later_asks_only_for_the_missing_hours(client, db):
    fake = Fake()
    tb.sync(db, "geheim", fake, NOW)
    assert db.execute("SELECT COUNT(*), MAX(start) FROM tibber_hours").fetchone()[:] == (3000, "2027-02-10T12:00:00Z")
    assert len(fake.asked) == 1 + 5 + 1                               # months, 3000 / 744, quarter hours
    m = tb.months(db)
    assert m["2027-01"] == {"kwh": 1000.0, "cost": 380.0, "complete": True}
    # February from its hours: 1 Feb 00:00 to 10 Feb 13:00 local without the 5 late ones
    assert m["2027-02"]["kwh"] == 9 * 24 + 14 - 5 and not m["2027-02"]["complete"]
    fake2 = Fake(late=0)
    tb.sync(db, "geheim", fake2, NOW)
    assert len(fake2.asked) == 3 and db.execute("SELECT COUNT(*) FROM tibber_hours WHERE kwh IS NULL").fetchone()[0] == 0


def test_the_hour_that_happens_twice_is_stored_twice(client, db, monkeypatch):
    fake = Fake(total=3)
    nodes = [{"from": f"2026-10-25T02:00:00.000+0{o}:00", "unitPrice": 0.2, "consumption": 1.0} for o in (2, 1)]
    monkeypatch.setattr(fake, "_node", lambda i: ([None] + nodes[::-1])[i] or
                        {"from": "2026-10-25T03:00:00.000+01:00", "unitPrice": 0.2, "consumption": 1.0})
    tb.sync(db, "geheim", fake, NOW)
    assert [r[0] for r in db.execute("SELECT start FROM tibber_hours ORDER BY start")] == \
        ["2026-10-25T00:00:00Z", "2026-10-25T01:00:00Z", "2026-10-25T02:00:00Z"]


def test_errors_are_named_and_keep_what_is_there(client, db):
    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)

    def down(req, timeout):
        raise urllib.error.URLError("down")
    tb.sync(db, "geheim", Fake(total=10), NOW)
    assert tb.run(db, "geheim", refuse) == "err_tibber_token" and tb.run(db, "geheim", down) == "err_tibber_down"
    s = tb.status(db)
    assert s["last_error"] == "err_tibber_down" and s["hours"] == 10
    assert tb.run(db, "geheim", Fake(total=10)) == "" and tb.status(db)["last_error"] == ""


def test_token_is_stored_encrypted_and_never_given_out(client, db, app_module, monkeypatch):
    monkeypatch.setattr(tb.urllib.request, "urlopen", Fake(total=10))
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('secret_key', 'server-geheimnis')")
    db.commit()
    r = client.post("/api/admin/tibber", json={"token": "geheim", "fee": "17,85"})
    assert r.status_code == 200 and r.get_json()["configured"] and r.get_json()["fee"] == 17.85
    assert "geheim" not in r.get_data(as_text=True) + client.get("/api/admin/tibber").get_data(as_text=True)
    assert db.execute("SELECT value FROM settings WHERE key = 'tibber_token'").fetchone()[0] != "geheim"
    # the general settings API: no keys and tokens, neither read nor written
    s = client.get("/api/settings").get_json()
    assert not {"tibber_token", "secret_key", "ha_export_token"} & set(s)
    client.post("/api/settings", json={"secret_key": "x", "language": "DE"})
    assert db.execute("SELECT value FROM settings WHERE key = 'secret_key'").fetchone()[0] == "server-geheimnis"
    assert client.post("/api/admin/tibber", json={"fee": "abc"}).status_code == 400
    assert client.post("/api/admin/tibber", json={"action": "clear"}).get_json()["configured"] is False
    with client.session_transaction() as sess:
        sess["_user_id"] = "2"
    assert client.get("/api/admin/tibber").status_code == 403
    assert client.post("/api/admin/tibber", json={"token": "x"}).status_code == 403


def test_fee_follows_the_length_of_the_month(client, db):
    assert tb.fee(db, "2026-10") is None
    save = lambda **d: client.post("/api/admin/tibber", json=d)
    # both amounts known: exact, 0.16 a day
    assert save(fee="8,88", fee31="9,04").status_code == 200
    assert [tb.fee(db, m) for m in ("2026-11", "2026-10", "2027-02", "2028-02")] == [8.88, 9.04, 8.56, 8.72]
    # only the month of 30 days: everything by the day
    assert save(fee="8,88", fee31="").get_json()["fee31"] is None
    assert [tb.fee(db, m) for m in ("2026-11", "2026-10", "2027-02")] == [8.88, 9.18, 8.29]
    # swapped or mistyped: refused, nothing stored
    for f30, f31 in (("9,04", "8,88"), ("8,88", "90,4"), ("", "9,04")):
        assert save(fee=f30, fee31=f31).status_code == 400
    assert tb.fees(db) == (8.88, None)


def test_print_is_prefilled_and_compares_both_methods(client, db):
    tb.sync(db, "geheim", Fake(), NOW)
    html = client.get("/charges/statement?year=2027&month=01").get_data(as_text=True)
    assert 'value="380,00"' in html and "noch ohne Monatsgebühren" in html
    tb.put(db, "tibber_monthly_fee", 20.0)
    tb.put(db, "tibber_monthly_fee_31", 20.0)      # the same in every month
    db.commit()
    html = client.get("/charges/statement?year=2027&month=01").get_data(as_text=True)
    assert 'value="400,00"' in html and 'value="1000.0"'.replace(".", ",") in html and 'value="20,00"' in html
    assert "≈ 40,00&nbsp;€<small>40,0 ct" in html                     # 100 kWh x (380 + 20) / 1000
    # the year is judged by January alone, February is still running
    assert "Die tatsächlichen Kosten bringen 8,00 EUR mehr." in html and "1 abgeschlossener Monat 2027" in html
    # prefilled is not billed: the statement itself still uses the flat rate
    assert "Strompreispauschale 2027 = 0.32 EUR/kWh" in client.get("/charges/print?year=2027&month=01").get_data(as_text=True)
    # the running month is not offered as a bill
    assert "Vorausgefüllt" not in client.get("/charges/statement?year=2027&month=02").get_data(as_text=True)
    # once saved, the bill counts and not the estimate
    client.post("/api/charge/electricity-bill", json={"ym": "2027-01", "amount": "410", "kwh": "1000", "fees": "30"})
    html = client.get("/charges/statement?year=2027&month=01").get_data(as_text=True)
    assert "41,00&nbsp;€<small>41,0 ct" in html and "≈ 41" not in html and "Vorausgefüllt" not in html


def test_a_running_month_carries_only_its_share_of_the_fees(client, db):
    """On the first day a whole monthly fee on a few kWh made 46.75 EUR out of 3.38 EUR."""
    for h in range(9):
        db.execute("INSERT INTO tibber_hours (start, local, kwh, price) VALUES (?, ?, 0.5, 0.28)",
                   (f"2027-02-01T{h:02d}:00:00Z", f"2027-02-01T{h:02d}:00:00"))
    tb.put(db, "tibber_monthly_fee", 20.0)
    tb.put(db, "tibber_monthly_fee_31", 20.0)
    db.commit()
    assert tb.elapsed(db, "2027-02") == 9 / (28 * 24)
    import ladekosten
    s = ladekosten.statement(db, "2027", "2", [], 0.32, [("2027-02", 10.0, 3.2, None, None)], {})
    assert s["months"][0]["running"] and s["months"][0]["estimate"] == pytest.approx((1.26 + 20 * 9 / 672) / 4.5 * 10)
    assert s["year"]["months"] == 0                          # nothing to recommend yet


def test_export_has_the_hours_without_charging(client, db):
    tb.sync(db, "geheim", Fake(total=30), NOW)
    text = client.get("/charges/export/all").get_data(as_text=True)
    assert text.count("Haushalt-Stunde;") == 30


def test_settings_page_has_the_card(client):
    html = client.get("/admin").get_data(as_text=True)
    assert 'id="tibberToken"' in html and "loadTibber()" in html
