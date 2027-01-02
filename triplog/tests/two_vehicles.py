"""Shared test data for the access tests: two vehicles and three users.

CAR1 belongs to the user "driver" (id 2, assigned to vehicle 1 only), CAR2 does not. The admin (id 1) and "family"
(id 3, all vehicles) see both. Everything that belongs to CAR2 carries one of MARKS."""
import json

PLATE1, PLATE2, DEV1, DEV2 = "AB-C 11", "XY-Z 22", "dev-one", "dev-two"
MARKS = ("other-car", PLATE2, DEV2, "48.222")
BASE = "https://localhost"
ADMIN, DRIVER, FAMILY = 1, 2, 3


class Influx:
    """Stand-in for InfluxDB: remembers every query, answers empty."""
    def __init__(self):
        self.queries = []

    def query_api(self):
        return self

    def write_api(self, *a, **k):
        return self

    def delete_api(self):
        return self

    def write(self, *a, **k):
        pass

    def delete(self, *a, **k):
        pass

    def query(self, q, *a, **k):
        self.queries.append(q)
        return []

    def close(self):
        pass


def insert(db, table, **row):
    """Insert the given columns; the ones a table does not have are left out."""
    cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    row = {k: v for k, v in row.items() if k in cols}
    db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))


def fill(db):
    for vid, plate, dev, text in ((1, PLATE1, DEV1, "own-car"), (2, PLATE2, DEV2, "other-car")):
        lat, lon = (48.111, 11.111) if vid == 1 else (48.222, 11.222)
        o = vid * 100
        insert(db, "vehicles", id=vid, plate=plate, device=dev, name=f"Name {text}", model="M", vin=f"VIN{text}")
        for i in (1, 2):
            insert(db, "trips", id=o + i, device=dev, start_time=f"2026-07-0{i}T08:00:00", end_time=f"2026-07-0{i}T09:00:00",
                   start_lat=lat, start_lon=lon, end_lat=lat, end_lon=lon, start_address=f"Start {text}", end_address=f"End {text}",
                   odo_start=1000 * vid + i * 50, odo_end=1000 * vid + i * 50 + 50, distance_km=50, soc_start=80 - i * 10,
                   soc_end=70 - i * 10, energy_kwh=8, consumption=16, purpose="Private", destination=f"Target {text}",
                   visit_reason=f"Reason {text}", note=f"Note {text}")
        for i, ext in ((1, 0), (2, 0), (3, 1)):
            insert(db, "charge_sessions", id=o + i, session_number=None if ext else str(o + i), is_external=ext, vehicle_plate=plate,
                   start_time=f"2026-07-0{i}T10:00:00", end_time=f"2026-07-0{i}T11:00:00", total_kwh=10, duration_minutes=60, avg_kw=10,
                   odometer=1000 * vid + i * 50, cost_total=5, cost_pauschale=None if ext else 3, lat=lat, lon=lon,
                   location_name=f"Place {text}", operator="Op", note=f"Charge {text}", soc_start=40, soc_end=60)
        for i in (1, 2):
            insert(db, "charge_readings", id=o + i, timestamp=f"2026-07-0{i}T10:00:00", vehicle_plate=plate, meter_start=vid * 1000 + i * 10,
                   meter_end=vid * 1000 + i * 10 + 10, kwh=10, odometer=1000 * vid + i * 50, soc=50, session_id=o + i)
        insert(db, "charge_readings", id=o + 9, timestamp="2026-07-09T10:00:00", vehicle_plate=plate, meter_start=vid * 1000 + 90,
               meter_end=vid * 1000 + 91, kwh=1, soc=51, session_id=None)
        insert(db, "journeys", id=vid, device=dev, title=f"Journey {text}", date_from="2026-07-01T00:00", date_to="2026-07-03T00:00",
               notes=f"Text {text}")
        for i in (1, 2):
            insert(db, "journey_trips", journey_id=vid, trip_id=o + i)
        insert(db, "journey_shares", id=vid, journey_id=vid, name=f"Guest {text}", key=f"key-{text}", code="AB12", delay_min=0, max_devices=1)
        insert(db, "journey_share_devices", id=vid, share_id=vid, token="t" * 32 + str(vid), name=f"Phone {text}")
    insert(db, "users", id=ADMIN, username="admin", password_hash="x", is_admin=1, active_vehicle_id=1)
    insert(db, "users", id=DRIVER, username="driver", password_hash="x", is_admin=0, active_vehicle_id=1)
    insert(db, "users", id=FAMILY, username="family", password_hash="x", is_admin=0, active_vehicle_id=1, all_vehicles=1)
    insert(db, "user_vehicle_access", user_id=DRIVER, vehicle_id=1)
    db.commit()


def client(app_module, user_id):
    """A test client signed in as user_id."""
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    app_module.clear_setup_required()
    c = app_module.app.test_client()
    with c.session_transaction(base_url=BASE) as s:
        s["_user_id"] = str(user_id)
        s["_fresh"] = True
    return c


def _no_network(*a, **k):
    raise OSError("no network in the tests")


def offline(monkeypatch):
    """No InfluxDB, no network, pictures into a temporary folder -> the Influx stand-in."""
    import tempfile
    import urllib.request
    import blueprints.journeys
    import detector
    import geocoder
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)
    monkeypatch.setattr(geocoder, "run_once", lambda: None)
    folder = tempfile.mkdtemp()
    monkeypatch.setattr(blueprints.journeys, "_thumb_dir", lambda: folder)
    fake = Influx()
    monkeypatch.setattr(detector, "get_influx", lambda *a, **k: fake)
    return fake


def rows_of(db, vehicle=2):
    """Every row that belongs to a vehicle, to compare before and after."""
    plate, dev = (PLATE2, DEV2) if vehicle == 2 else (PLATE1, DEV1)
    o = vehicle * 100
    q = {
        "vehicles": ("SELECT * FROM vehicles WHERE id = ?", (vehicle,)),
        "trips": ("SELECT * FROM trips WHERE device = ? OR id BETWEEN ? AND ? ORDER BY id", (dev, o, o + 99)),
        "sessions": ("SELECT * FROM charge_sessions WHERE vehicle_plate = ? OR id BETWEEN ? AND ? ORDER BY id", (plate, o, o + 99)),
        "readings": ("SELECT * FROM charge_readings WHERE vehicle_plate = ? OR id BETWEEN ? AND ? ORDER BY id", (plate, o, o + 99)),
        "journeys": ("SELECT * FROM journeys WHERE device = ? OR id = ? ORDER BY id", (dev, vehicle)),
        "journey_trips": ("SELECT * FROM journey_trips WHERE journey_id = ? ORDER BY trip_id", (vehicle,)),
        "excluded": ("SELECT * FROM journey_trip_excluded WHERE journey_id = ? ORDER BY trip_id", (vehicle,)),
        "shares": ("SELECT * FROM journey_shares WHERE journey_id = ? ORDER BY id", (vehicle,)),
        "devices": ("SELECT * FROM journey_share_devices WHERE share_id = ? ORDER BY id", (vehicle,)),
        "bridges": ("SELECT * FROM charge_session_bridges WHERE vehicle_plate = ?", (plate,)),
    }
    return {k: json.dumps([dict(r) for r in db.execute(*v)], default=str, sort_keys=True) for k, v in q.items()}


def marks_in(resp):
    text = resp.get_data().decode("utf-8", "replace")
    return sorted({m for m in MARKS if m in text})
