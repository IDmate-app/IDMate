"""What charging at home really cost (power_stats.py), the prices by the
quarter hour (tibber_api) and the grid mix (grid_mix.py)."""

import io
import json
import urllib.error
from datetime import date, datetime, timezone

import pytest

import grid_mix
import power_stats
import tibber_api

HOME = "is_external = 0"


def _local(t):
    import detector
    return datetime.fromtimestamp(t, detector.LOCAL_TZ)


def _charge(db, day="2026-06-10", plate="EV1"):
    """10:00-10:45 local (08:00-08:45 UTC): three readings, each sent at the end of its quarter
    with the price of the quarter that then begins."""
    sid = db.execute("INSERT INTO charge_sessions (vehicle_plate, start_time, end_time, is_external, total_kwh, cost_pauschale) "
                     "VALUES (?, ?, ?, 0, 6, 1.92)", (plate, day + "T10:15:00", day + "T11:00:00")).lastrowid
    for i, (hm, kwh, price) in enumerate((("10:15", 2, .30), ("10:30", 2, .40), ("10:45", 2, .90))):
        db.execute("INSERT INTO charge_readings (timestamp, vehicle_plate, meter_start, meter_end, kwh, tibber_price, session_id) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (f"{day}T{hm}:00", plate, 100 + 2 * i, 102 + 2 * i, kwh, price, sid))
    db.commit()
    return sid


def _report(db, year="2026"):
    s = db.execute(f"SELECT * FROM charge_sessions WHERE {HOME} ORDER BY start_time").fetchall()
    return power_stats.report(db, s, year, lambda ts: 0.32, _local)


def test_every_quarter_pays_its_own_price(app_module, db):
    _charge(db)
    for hm, p in (("08:00", .10), ("08:15", .20), ("08:30", .30), ("08:45", .90)):
        db.execute("INSERT INTO tibber_quarters VALUES (?, ?)", (f"2026-06-10T{hm}:00Z", p))
    t = _report(db)["total"]
    assert t["energy"] == pytest.approx(2 * .10 + 2 * .20 + 2 * .30) and t["flat"] == 1.92
    assert t["gain"] == pytest.approx(1.92 - 1.20) and t["left_out"] == 0


def test_without_tibbers_list_the_reading_before_has_the_price(app_module, db):
    _charge(db)
    # first quarter: nothing before it, its own; then the one the reading before was sent with
    assert _report(db)["total"]["energy"] == pytest.approx(2 * .30 + 2 * .30 + 2 * .40)


def test_fixed_costs_are_shared_by_kwh(app_module, db):
    _charge(db)
    db.execute("INSERT INTO tibber_months (ym, kwh, cost) VALUES ('2026-06', 300, 90)")
    tibber_api.put(db, "tibber_monthly_fee", "9")
    tibber_api.put(db, "metering_fee_year", "36.5")          # 10 ct a day, June 3.00
    r = _report(db)
    assert r["total"]["fixed"] == pytest.approx((9 + 3) / 300 * 6)
    assert r["total"]["average"] == pytest.approx((90 + 9 + 3) / 300 * 6)
    assert r["months"][0]["house_ct"] == 30 and r["months"][0]["fee_ct"] == 3 and r["months"][0]["meter_ct"] == 1
    # an entered bill is the better source for kWh and fees
    db.execute("INSERT INTO electricity_bills (ym, amount, kwh, fees) VALUES ('2026-06', 100, 200, 10)")
    f = power_stats.fixed(db, "2026-06")
    assert f["tibber"] == pytest.approx(.05) and f["avg"] == pytest.approx(.45)


def test_a_running_month_only_carries_its_fees_so_far(app_module, db):
    tibber_api.put(db, "tibber_monthly_fee", "9")
    for h in range(72):                                       # three of June's thirty days
        db.execute("INSERT INTO tibber_hours (start, local, price, kwh) VALUES (?, ?, 0.3, 1)",
                   (f"2026-06-{1 + h // 24:02d}T{h % 24:02d}:00:00Z", f"2026-06-{1 + h // 24:02d}T{h % 24:02d}:00"))
    assert power_stats.fixed(db, "2026-06")["tibber"] == pytest.approx(9 * 3 / 30 / 72)


def test_a_charge_without_prices_is_left_out_on_both_sides(app_module, db):
    _charge(db)
    db.execute("UPDATE charge_readings SET tibber_price = NULL")
    t = _report(db)["total"]
    assert t["left_out"] == 1 and t["kwh"] == 6 and t["kwh_priced"] == 0 and t["flat"] == 0 and t["ct"] is None


def test_green_share_is_weighted_by_the_energy(app_module, db):
    _charge(db)
    db.execute("INSERT INTO grid_hours VALUES ('2026-06-10T08:00:00Z', 80, 200)")
    db.execute("INSERT INTO grid_hours VALUES ('2026-06-10T20:00:00Z', 20, 600)")
    r = _report(db)
    assert r["total"]["ren"] == 80 and r["total"]["co2_g"] == 200 and r["green"]["grid"] == 50
    assert r["week"][2][10] == 6 and r["day"][10]["kwh"] == 6       # a Wednesday


def _answer(obj):
    return io.BytesIO(json.dumps(obj).encode())


def test_quarter_prices_are_fetched_back_to_the_first_charge_and_then_only_new_ones(app_module, db):
    _charge(db, "2026-06-08")
    asked = []

    def opener(req, timeout=0):
        v = json.loads(req.data)["variables"]
        asked.append(v["before"])
        day = {None: 10, "c10": 9, "c9": 8}[v["before"]]
        return _answer({"data": {"viewer": {"home": {"currentSubscription": {"priceInfoRange": {
            "pageInfo": {"startCursor": f"c{day}", "hasPreviousPage": True},
            "nodes": [{"total": .2, "startsAt": f"2026-06-{day:02d}T00:00:00.000+02:00"},
                      {"total": .3, "startsAt": f"2026-06-{day:02d}T00:15:00.000+02:00"}]}}}}}})
    tibber_api._quarters(db, "t", "h", opener)
    assert asked == [None, "c10", "c9"]
    assert db.execute("SELECT price FROM tibber_quarters WHERE start = '2026-06-07T22:15:00Z'").fetchone()[0] == .3
    tibber_api._quarters(db, "t", "h", opener)
    assert len(asked) == 4                                     # the newest page reaches the newest stored one


def test_grid_mix_reads_both_forms_of_the_answer(app_module, db):
    t0 = int(datetime(2026, 6, 10, 8, tzinfo=timezone.utc).timestamp())
    old = {"unix_seconds": [t0, t0 + 900, t0 + 3600], "production_types": [
        {"name": "Solar", "data": [1, 1, 1]}, {"name": "Renewable share of generation", "data": [1, 1, 1]},
        {"name": "Renewable share of load", "data": [60, 80, 130]}], "deprecated": False}
    co2 = {"unix_seconds": [t0, t0 + 900], "co2eq": [300, None], "co2eq_forecast": [1, 1], "deprecated": False}
    urls = []

    def opener(req, timeout=0):
        urls.append(req.full_url)
        return _answer(co2 if "co2eq" in req.full_url else old)
    assert grid_mix.fetch(db, "2026-06-10", "2026-06-10", opener) == 2
    rows = [tuple(r) for r in db.execute("SELECT * FROM grid_hours ORDER BY start")]
    assert rows == [("2026-06-10T08:00:00Z", 70, 300), ("2026-06-10T09:00:00Z", 100, None)]
    new = {"series": [{"id": "ren_share_load", "name": "Renewable share of load"}],
           "data": [{"timestamp": "2026-06-10T08:00:00Z", "values": {"ren_share_load": 55}}]}
    assert grid_mix.hourly(grid_mix.series(new, grid_mix._is_ren)) == {"2026-06-10T08:00:00Z": 55}

    def gone(req, timeout=0):                                  # the old address is switched off one day
        urls.append(req.full_url)
        if "/v2/" not in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 410, "gone", {}, None)
        return _answer(new)
    assert grid_mix._get("public_power", "a", "b", gone) == new and "/v2/public_power" in urls[-1]


def test_grid_mix_asks_for_missing_months_and_the_last_days(app_module, db):
    assert grid_mix.missing(db, date(2026, 7, 5)) == []        # no charge at home: nothing to ask for
    _charge(db, "2026-05-20")
    assert grid_mix.missing(db, date(2026, 7, 5)) == [("2026-07-01", "2026-07-04"), ("2026-06-01", "2026-06-30"), ("2026-05-20", "2026-05-31")]
    d = date(2026, 5, 20)
    while d < date(2026, 7, 5):
        db.execute("INSERT INTO grid_hours VALUES (?, 50, NULL)", (d.isoformat() + "T10:00:00Z",))
        d = date.fromordinal(d.toordinal() + 1)
    assert grid_mix.missing(db, date(2026, 7, 5)) == [("2026-07-02", "2026-07-04")]


def test_page_is_for_users_who_see_every_vehicle(app_module, db):
    db.execute("INSERT INTO vehicles (id, plate, device, name) VALUES (1, 'EV1', 'd1', 'Eins')")
    for uid, admin in ((1, 1), (2, 0)):
        db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) VALUES (?, ?, 'x', ?, 1)", (uid, f"u{uid}", admin))
    db.execute("INSERT INTO user_vehicle_access (user_id, vehicle_id) VALUES (2, 1)")
    _charge(db)
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    for uid, code in ((1, 200), (2, 403)):
        with app_module.app.test_client() as c:
            with c.session_transaction() as s:
                s["_user_id"] = str(uid)
            assert c.get("/power").status_code == code
            r = c.get("/api/power?vehicle=1&year=2026")
            assert r.status_code == code
            if code == 200:
                assert r.get_json()["charges"][0]["car"] == "Eins" and c.get("/api/power?year=x").status_code == 400
