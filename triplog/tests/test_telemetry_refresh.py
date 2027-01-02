"""Remote lookups must leave SQLite writable and local values current."""
from datetime import datetime, timedelta, timezone
import sqlite3

import config
import detector
import wind


def test_charge_rebuild_reads_local_corrections_after_telemetry(app_module, db, monkeypatch):
    stamp = (datetime.now() - timedelta(days=1)).replace(microsecond=0).isoformat()
    db.execute("INSERT INTO vehicles (plate,device) VALUES ('EV1','car')")
    db.execute("INSERT INTO charge_readings (timestamp,vehicle_plate,kwh,soc) VALUES (?,'EV1',1.25,10)", (stamp,))
    db.commit()
    calls = []

    class Service:
        def query_api(self):
            return self

        def query(self, *args, **kwargs):
            other = sqlite3.connect(config.DB_PATH, timeout=.1)
            try:
                other.execute("UPDATE charge_readings SET soc=73, kwh=2.5")
                other.commit()
                calls.append(True)
            finally:
                other.close()
            return []

        def close(self):
            pass

    monkeypatch.setattr(detector, "get_influx", lambda **kw: Service())
    monkeypatch.setattr(app_module, "_charge_soc_cache", {})
    app_module.rebuild_charge_sessions(db)
    assert len(calls) == 2
    assert tuple(db.execute("SELECT soc_end,total_kwh FROM charge_sessions").fetchone()) == (73, 2.5)
    assert not app_module._charge_soc_cache


def test_wallbox_display_is_separate_from_last_can_sample(app_module, db, monkeypatch):
    monkeypatch.setattr(detector, "get_influx", lambda **kw: None)
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("INSERT INTO vehicles (plate,device) VALUES ('EV1','car')")
    db.execute("INSERT INTO charge_readings (timestamp,vehicle_plate,kwh,soc) VALUES (?,'EV1',1.25,70)", (new,))
    db.commit()
    monkeypatch.setattr(app_module, "_state_cache", {"car": {"soc": 20, "field_times": {"soc": old}}})
    for _ in range(3):
        live = app_module._vehicle_state("car")
        assert live["soc"] == 70 and live["field_times"]["soc"] == new
        assert app_module._state_cache["car"]["field_times"]["soc"] == old


def test_wind_grid_never_holds_the_write_lock_during_a_fetch(db, monkeypatch):
    transactions = []

    def readings(points):
        transactions.append(db.in_transaction)
        return [{} for _ in points]

    monkeypatch.setattr(config, "WIND_SOURCE", "open-meteo")
    monkeypatch.setattr(wind, "_down_until", 0)
    monkeypatch.setattr(wind, "_fetch", readings)
    wind.ensure(db, 50, 8, 400, now=1800000000)
    assert len(transactions) >= 2 and not any(transactions)
