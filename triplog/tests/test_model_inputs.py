"""Model input and time-boundary regressions. Use no external services."""

from datetime import datetime
from unittest.mock import MagicMock

import pytest

import charge_profile
import teslamate_import as tm


def test_speed_model_cache_tracks_corrections(app_module, monkeypatch):
    from blueprints import bms
    fit = MagicMock(side_effect=lambda rows: dict(rows[0]))
    monkeypatch.setattr(bms.bl, "speed_model", fit)
    monkeypatch.setattr(bms, "_model_cache", {})
    rows = [dict(start=1, km=20, cons=16, kwh=3.2, temp=15, v=60, stood_h=2, rain=None)]
    first = bms._model("car", rows)
    assert bms._model("car", rows) is first
    for field in ("km", "cons", "kwh", "temp", "v", "stood_h", "rain"):
        rows[0][field] = (rows[0][field] or 0) + .1
        assert bms._model("car", rows)[field] == rows[0][field]
    assert fit.call_count == 8


@pytest.mark.parametrize("current,kind,kw", [(-250, "dc", 100), (-25, "ac", 10), (55, "ac", 22)])
def test_voltage_and_current_when_power_is_missing(current, kind, kw):
    rows = [{"u": 400, "i": current}]
    assert charge_profile.session_type(rows) == kind
    assert charge_profile._session_buckets(rows, lambda r: 0)[0]["p"] == kw
    assert charge_profile.session_type([dict(rows[0], p=11)]) == "ac"


@pytest.mark.parametrize("day,start,stop", [("2026-03-29", "2026-03-28T23:00", "2026-03-29T22:00"),
                                            ("2026-10-25", "2026-10-24T22:00", "2026-10-25T23:00")])
def test_teslamate_previews_and_import_have_same_bounds(monkeypatch, day, start, stop):
    connection = MagicMock()
    cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(tm, "_connect", connection)
    for fetch, cars in ((tm.count_positions_per_day, [1]), (tm.count_charges_per_day, [1]),
                        (tm.fetch_charges_list, 1)):
        fetch(cars, day, day)
        sql, params = cursor.execute.call_args.args
        assert params[-2:] == [datetime.fromisoformat(start), datetime.fromisoformat(stop)]
        assert ">= %s" in sql and " < %s" in sql
        if isinstance(cars, list):
            assert "AT TIME ZONE" in sql


@pytest.fixture
def vehicle(app_module, db, monkeypatch):
    db.execute("INSERT INTO vehicles (id,plate,device,battery_capacity_kwh) VALUES (1,'EV1','car',80)")
    db.execute("INSERT INTO users (id,username,password_hash,is_admin,active_vehicle_id) VALUES (1,'test','x',1,1)")
    db.commit()
    monkeypatch.setattr(app_module, "_trend_cache", {})
    monkeypatch.setattr(app_module, "_eff_cache", {})
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app_module.app.test_client() as client:
        with client.session_transaction() as s:
            s["_user_id"] = "1"
        yield client


def test_calibration_rejects_dc_and_estimates_without_touching_setting(vehicle, db):
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('charge_grid_efficiency','0.88')")
    url = "/api/admin/calibrate-efficiency"
    sql = """INSERT INTO charge_sessions(vehicle_plate, session_number, start_time, total_kwh,
                 soc_start, soc_end, is_external, avg_kw, cost_total) VALUES('EV1',?, ?, ?, 30,80,?,?,?)"""
    for i, (kw, price) in enumerate([(100, 19), (11, None), (11, 0), (None, 19)], 1):
        db.execute(sql, (str(i), f"2026-01-0{i}T08:00:00", 40, 1, kw, price))
    db.commit()
    assert vehicle.post(url, json={"plate": "EV1"}).status_code == 400
    assert db.execute("SELECT value FROM settings WHERE key='charge_grid_efficiency'").fetchone()[0] == "0.88"
    for i in range(5, 8):
        db.execute(sql, (str(i), f"2026-01-0{i}T08:00:00", 40/.9, 0, 11, None))
    db.commit()
    assert vehicle.post(url, json={"plate": "EV1"}).json["efficiency"] == .9


def test_mid_month_replacement_uses_both_capacities(vehicle, db, app_module):
    db.execute("INSERT INTO vehicle_batteries(vehicle_id,installed_at,nominal_kwh) VALUES(1,'2026-01-15',60)")
    for i, day in enumerate((4, 5, 20, 21)):
        estimated = i % 2 == 0
        db.execute("""INSERT INTO charge_sessions(vehicle_plate, session_number, start_time, total_kwh,
                       soc_start, soc_end, is_external, avg_kw, distance) VALUES('EV1', ?, ?, 20, 40, ?, ?, 11, ?)""",
                   (str(i+1), f"2026-01-{day:02d}T08:00:00", 65 if estimated else None,
                    int(estimated), 100 if estimated else None))
    db.commit()
    result = app_module._real_consumption(db, "EV1")
    assert result["cons_batt"] == 17.5
    assert result["per_row"] == {1: 200, 3: 150}


def test_slow_dc_telemetry_overrides_average_power_for_same_vehicle_only(vehicle, db):
    for day in range(1, 4):
        start, end = (f"2026-03-0{day}T{hour}:00:00" for hour in (12, 14))
        db.execute("INSERT INTO charge_sessions(vehicle_plate,start_time,end_time,total_kwh,soc_start,"
                   "soc_end,is_external,avg_kw,cost_total) VALUES('EV1',?,?,41,30,80,1,20.5,23)", (start, end))
        db.execute("INSERT INTO charges(device,start_time,end_time,type,energy_kwh) "
                   "VALUES('car',?,?,'dc',40)", (start, end))
    db.commit()
    url = "/api/admin/calibrate-efficiency"
    assert vehicle.post(url, json={"plate": "EV1"}).status_code == 400
    db.execute("UPDATE charges SET device='another-car'")
    db.commit()
    assert vehicle.post(url, json={"plate": "EV1"}).json["efficiency"] == .9756
