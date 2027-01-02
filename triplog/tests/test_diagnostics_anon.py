"""The diagnostics export is made to be passed on: no keys in it, and with "without places" neither addresses, place
names and notes nor precise positions, in none of its files."""
import io
import json
import logging
import re
import zipfile

import pytest
import two_vehicles as tv

ADDRESS, PLACE, NOTE = "Musterweg 7, Musterstadt", "Gartenhaus", "Besuch bei Muster"
KEY_HASH = "hash-of-the-key"
VIN = "WVWZZZE1ZPP012345"


@pytest.fixture
def export(app_module, db, monkeypatch):
    import diagnose
    tv.offline(monkeypatch)
    tv.fill(db)
    db.execute("UPDATE trips SET start_address = ?, end_address = ?, start_lat = 48.123456, start_lon = 11.654321, "
               "destination = ?, purpose = 'Arbeit', note = ? WHERE device = ?", (ADDRESS, PLACE, "Muster GmbH", NOTE, tv.DEV1))
    db.execute("INSERT INTO locations (name, lat, lon, radius_m) VALUES (?, 48.123456, 11.654321, 100)", (PLACE,))
    db.execute("INSERT INTO read_api_keys (vehicle_id, token_hash, created_at) VALUES (1, ?, '2026-07-01')", (KEY_HASH,))
    db.execute("INSERT INTO range_area_last (device, data, ts) VALUES ('dev-one', ?, 1)",
               (json.dumps({"center": {"lat": 48.123456, "lon": 11.654321}, "ring": [[11.654321, 48.123456]]}),))
    db.execute("INSERT INTO vehicle_trash (vehicle_id, label, payload, deleted_at) VALUES (9, 'x', ?, '2026-07-01')",
               (json.dumps({"vehicle": {"vin": VIN}}),))
    db.commit()
    diagnose.LOG_RING.clear()
    diagnose.install_log_ring()
    log = logging.getLogger("triplog.test")
    log.setLevel(logging.INFO)
    log.info("looked up %s at 48.123456,11.654321", ADDRESS)

    def run(**query):
        r = tv.client(app_module, tv.ADMIN).get("/api/admin/diagnostics/export", base_url=tv.BASE, query_string={
            "from": "2026-07-01", "to": "2026-07-31", "telemetry": "0", **query})
        assert r.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(r.data))
        return {n: z.read(n).decode() for n in z.namelist()}
    return run


def _files_with(files, pattern):
    return [n for n, text in files.items() if re.search(pattern, text)]


def test_no_keys_in_the_export(export):
    files = export()
    assert "errors.json" not in files, files.get("errors.json")
    for secret in (KEY_HASH, VIN):
        assert _files_with(files, re.escape(secret)) == []
    assert _files_with(files, re.escape(ADDRESS)) and "48.123456" in files["data/trips.csv"]


def test_without_places(export):
    files = export(anon="1")
    assert "errors.json" not in files, files.get("errors.json")
    for text in (ADDRESS, PLACE, NOTE, "Muster GmbH"):
        assert _files_with(files, re.escape(text)) == [], text
    assert _files_with(files, r"48\.1234|11\.6543") == []
    trips = files["data/trips.csv"]
    assert "48.12,11.65" in trips and "Arbeit" in trips and tv.DEV1 in trips       # what is needed to find errors stays
    label = re.search(r"\[place \d+\]", files["data/locations.csv"]).group(0)
    assert label in trips                                                          # the same place, the same number
    assert json.loads(files["calc/api/api_stats.json"])["status"] == 200


def test_geocoder_keeps_addresses_out_of_the_log():
    import inspect

    import geocoder
    calls = re.findall(r"log\.\w+\((.*)\)", inspect.getsource(geocoder))
    assert calls and not [c for c in calls if re.search(r"\baddr\b|\[\"name\"\]", c)]
