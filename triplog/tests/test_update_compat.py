"""What worked before the combined update keeps working: placeholders of Home Assistant, sheet numbers, the AES key."""
import io
import os
import subprocess
import sys
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

import config
import detector
import two_vehicles as tv

AT = "2027-01-03T12:15:00"
HOOK = {"Authorization": "Bearer test-token"}


@pytest.fixture
def client(app_module, db, monkeypatch):
    tv.offline(monkeypatch)
    tv.fill(db)
    monkeypatch.setattr(config, "CHARGE_WEBHOOK_TOKEN", "test-token")
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    return tv.client(app_module, tv.ADMIN)


@pytest.mark.parametrize("field, value", [
    ("soc", "unavailable"), ("soc", "unknown"), ("soc", "None"),
    ("odometer", "unavailable"), ("odometer", "unknown"), ("tibber_price", "unavailable"),
])
def test_sleeping_sensor_does_not_cost_the_energy(client, db, field, value):
    body = {"kwh": 2.5, "timestamp": AT + "+01:00", "vehicle": tv.PLATE1, field: value}
    r = client.post("/api/charge/reading", json=body, base_url=tv.BASE, headers=HOOK)
    assert r.status_code == 200, r.get_json()
    row = db.execute(f"SELECT kwh, {field} FROM charge_readings WHERE timestamp=?", (AT,)).fetchone()
    assert tuple(row) == (2.5, None)


@pytest.mark.parametrize("text, km", [("156.449", 156449), ("1.156.449", 1156449), ("156.449,5", 156449.5),
                                      ("156449", 156449), ("156449,5", 156449.5), ("156449.5", 156449.5),
                                      ("980,125", 980.125), ("999.5", 999.5)])
def test_sheet_odometer_with_thousands_dot(client, db, monkeypatch, text, km):
    monkeypatch.setattr("threading.Thread", Mock())
    csv = f'Datum,Auto,Verbrauch_kWh,Odometer\n{AT},{tv.PLATE1},1.234,"{text}"\n'
    r = client.post("/api/charge/import", data={"file": (io.BytesIO(csv.encode()), "t.csv")}, base_url=tv.BASE)
    assert r.get_json()["imported"] == 1
    assert tuple(db.execute("SELECT kwh, odometer FROM charge_readings WHERE timestamp=?", (AT,)).fetchone()) == (1.234, km)


@pytest.mark.parametrize("text, usable", [("ab" * 32, True), (" " + "ab" * 32 + " ", True),
                                          (" ".join(["abcd"] * 16), True), ("ab" * 31, False), ("0" * 64, False),
                                          ("xy" * 32, False)])
def test_aes_key_as_it_was_accepted_before(text, usable):
    out = subprocess.run([sys.executable, "-c", "import config; print(len(bytes.fromhex(config.MQTT_AES_KEY)))"],
                         env={**os.environ, "MQTT_AES_KEY": text}, cwd=os.path.dirname(config.__file__),
                         capture_output=True, text=True)
    assert out.stdout.strip().splitlines()[-1] == ("32" if usable else "0"), out.stderr


def test_rebuild_gives_up_on_an_unreachable_influx(app_module, db, monkeypatch):
    """Each query waits for its timeout. Hundreds of charges must not add up to minutes."""
    db.execute("INSERT INTO vehicles (plate,device) VALUES ('EV1','car')")
    start = datetime.now().replace(microsecond=0) - timedelta(days=200)
    for i in range(100):
        db.execute("INSERT INTO charge_readings (timestamp,vehicle_plate,kwh,soc) VALUES (?,'EV1',1,50)",
                   ((start + timedelta(days=i)).isoformat(),))
    db.commit()
    calls = []

    class Down:
        def query_api(self):
            return self

        def query(self, *a, **k):
            calls.append(1)
            raise TimeoutError("read timed out")

        def close(self):
            pass

    monkeypatch.setattr(detector, "get_influx", lambda **k: Down())
    monkeypatch.setattr(app_module, "_charge_soc_cache", {})
    app_module.rebuild_charge_sessions(db)
    assert db.execute("SELECT COUNT(*) FROM charge_sessions").fetchone()[0] == 100
    assert len(calls) <= 5
    calls.clear()
    app_module.rebuild_charge_sessions(db)         # the next one asks again
    assert calls


def test_refused_reading_in_a_billed_month_is_reported(client, db, caplog):
    db.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('charge_billed_until','2027-01-31')")
    db.commit()
    r = client.post("/api/charge/reading", json={"kwh": 2, "timestamp": AT + "+01:00", "vehicle": tv.PLATE1},
                    base_url=tv.BASE, headers=HOOK)
    assert r.status_code == 409
    assert "billed" in caplog.text and AT in caplog.text
