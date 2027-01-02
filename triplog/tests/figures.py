"""Half a year of two cars for test_figures.py: telemetry (stand-in for InfluxDB), readings of the wallbox, charges on
the road, tariffs, a journey. Always the same numbers; everything else comes out of the app itself."""
import math
import random
import re
from datetime import datetime, timedelta, timezone

import two_vehicles as tv

START = datetime(2026, 1, 5, tzinfo=timezone.utc)
HOME, WORK, AWAY = (48.1, 11.5), (48.3, 11.7), (49.4, 11.1)
CAPACITY = {tv.DEV1: 77.0, tv.DEV2: 58.0}


class Record:
    def __init__(self, values):
        self.values = values

    def get_time(self):
        return self.values.get("_time")

    def get_value(self):
        return self.values.get("_value")

    def get_field(self):
        return self.values.get("_field")


class Table:
    def __init__(self, records):
        self.records = records


def _unit(text):
    n, u = re.fullmatch(r"(\d+)(s|mo|m|h|d)", text).groups()
    return int(n) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "mo": 30 * 86400}[u]


class Telemetry(tv.Influx):
    """Answers the queries of the app from the rows of `drive`: field filters, pivot, windows, last/first/mean."""
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def query(self, q, *a, **k):
        self.queries.append(q)
        device = re.search(r'r\.d == "([^"]*)"', q)
        fields = set(re.findall(r'_field == "(\w+)"', q))
        m = re.search(r"range\(start: ([^,)]+)(?:, stop: ([^)]+))?\)", q)
        rows = [r for r in self.rows.get(device.group(1) if device else "", []) if self._in(r["_time"], m.group(1), m.group(2))]
        names = fields or {"v", "s", "p", "od", "la", "lo", "c", "dc", "ca", "kw", "et", "bt", "u", "i"}
        window = re.search(r"aggregateWindow\(every: (\w+), fn: (\w+)", q)
        if window:
            rows = self._windows(rows, names, _unit(window.group(1)), window.group(2))
        if "pivot(" in q:
            return [Table([Record({"_time": r["_time"], **{f: r[f] for f in names if f in r}}) for r in rows if names & set(r)])]
        out = []
        for f in sorted(names):
            points = [(r["_time"], r[f]) for r in rows if f in r]
            if not points:
                continue
            if re.search(r"\|> last\(", q):
                points = points[-1:]
            elif re.search(r"\|> first\(", q):
                points = points[:1]
            elif re.search(r"\|> mean\(", q):
                points = [(points[-1][0], sum(v for _, v in points) / len(points))]
            out.append(Table([Record({"_time": t, "_value": v, "_field": f}) for t, v in points]))
        return out

    @staticmethod
    def _in(t, start, stop):
        def at(text):
            if text.startswith("-"):
                return datetime.now(timezone.utc) - timedelta(seconds=_unit(text[1:]))
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        return at(start) <= t and (not stop or "now" in stop or t < at(stop))

    @staticmethod
    def _windows(rows, names, seconds, fn):
        groups = {}
        for r in rows:
            groups.setdefault(int(r["_time"].timestamp()) // seconds, []).append(r)
        out = []
        for n, group in sorted(groups.items()):
            row = {"_time": datetime.fromtimestamp((n + 1) * seconds, timezone.utc)}
            for f in names:
                v = [r[f] for r in group if f in r]
                if v:
                    row[f] = {"last": v[-1], "first": v[0], "max": max(v), "min": min(v), "count": len(v)}.get(fn, sum(v) / len(v))
            out.append(row)
        return out


def _drive(rows, t, frm, to, km, state, rnd):
    minutes = max(4, round(km / 60 * 60))
    capacity, kwh = state["capacity"], km * rnd.uniform(0.14, 0.22)
    for i in range(minutes + 1):
        x = i / minutes
        rows.append({"_time": t + timedelta(minutes=i), "v": 0.0 if i in (0, minutes) else 60.0, "od": round(state["od"] + km * x, 1),
                     "s": round(state["s"] - kwh / capacity * 100 * x, 1), "la": round(frm[0] + (to[0] - frm[0]) * x, 5),
                     "lo": round(frm[1] + (to[1] - frm[1]) * x + 0.002 * math.sin(x * 9), 5), "p": round(kwh * 60 / minutes, 1),
                     "ca": round(capacity * 0.96, 1), "et": round(8 + 6 * math.sin(t.timetuple().tm_yday / 58), 1), "bt": 15, "c": 0})
    state["od"] = round(state["od"] + km, 1)
    state["s"] = round(state["s"] - kwh / capacity * 100, 1)
    return t + timedelta(minutes=minutes)


def fill(db):
    """-> the telemetry. Vehicles, readings, charges on the road, tariffs and a journey are in the database."""
    rnd, telemetry, meter = random.Random(7), {}, {tv.PLATE1: 1000.0, tv.PLATE2: 1000.0}
    for vid, plate, dev in ((1, tv.PLATE1, tv.DEV1), (2, tv.PLATE2, tv.DEV2)):
        tv.insert(db, "vehicles", id=vid, plate=plate, device=dev, name=f"Car {vid}", battery_capacity_kwh=CAPACITY[dev])
        rows, state = [], {"od": 12000.0 * vid, "s": 80.0, "capacity": CAPACITY[dev]}
        for d in range(0, 170, 2 if vid == 1 else 3):
            morning = START + timedelta(days=d, hours=6 + vid)
            km = rnd.uniform(25, 45)
            _drive(rows, morning, HOME, WORK, km, state, rnd)
            _drive(rows, morning + timedelta(hours=8), WORK, HOME, km, state, rnd)
            if d % 30 == 0:             # a day away with a charge on the road
                end = _drive(rows, morning + timedelta(hours=11), HOME, AWAY, 160, state, rnd)
                kwh = round((85 - state["s"]) / 100 * state["capacity"] * 1.05, 2)
                _charge(db, rows, state, plate, end + timedelta(minutes=10), kwh, 85.0, AWAY, external=True)
                _drive(rows, end + timedelta(hours=2), AWAY, HOME, 160, state, rnd)
            if state["s"] < 55:
                kwh = round((80 - state["s"]) / 100 * state["capacity"] * 1.12, 2)
                meter[plate] = _charge(db, rows, state, plate, morning + timedelta(hours=16), kwh, 80.0, HOME, meter=meter[plate])
        telemetry[dev] = rows
        tv.insert(db, "journeys", id=vid, device=dev, title=f"Journey {vid}", date_from="2026-03-01", date_to="2026-04-15")
    for name, at, radius in (("Home", HOME, 300), ("Work", WORK, 300), ("Away", AWAY, 500)):
        db.execute("INSERT INTO locations (name, lat, lon, radius_m) VALUES (?, ?, ?, ?)", (name, *at, radius))
    for name, at, kind, home in (("Home", HOME, "AC", 1), ("Away", AWAY, "DC", 0)):
        tv.insert(db, "charge_locations", name=name, lat=at[0], lon=at[1], radius_m=300, type=kind, is_home=home, operator="Op")
    for day, price in (("2026-01-01", 0.30), ("2026-04-01", 0.34)):
        db.execute("INSERT OR REPLACE INTO charge_tariffs (valid_from, pauschale_kwh) VALUES (?, ?)", (day, price))
    tv.insert(db, "users", id=tv.ADMIN, username="admin", password_hash="x", is_admin=1, active_vehicle_id=1)
    tv.insert(db, "users", id=tv.FAMILY, username="family", password_hash="x", is_admin=0, active_vehicle_id=1, all_vehicles=1)
    tv.insert(db, "users", id=tv.DRIVER, username="driver", password_hash="x", is_admin=0, active_vehicle_id=1)
    db.execute("INSERT INTO user_vehicle_access (user_id, vehicle_id) VALUES (?, 1)", (tv.DRIVER,))
    db.commit()
    return Telemetry(telemetry)


def _charge(db, rows, state, plate, t, kwh, target, at, meter=None, external=False):
    hours = max(1, round(kwh / (50 if external else 11) * 4)) / 4
    steps = int(hours * 4)
    for i in range(steps + 1):
        rows.append({"_time": t + timedelta(minutes=15 * i), "v": 0.0, "od": state["od"], "s": round(state["s"] + (target - state["s"]) * i / steps, 1),
                     "la": at[0], "lo": at[1], "p": -round(kwh / hours, 1), "c": 1, "dc": int(external), "ca": round(state["capacity"] * 0.96, 1)})
    local = t + timedelta(hours=1)
    if external:
        end = local + timedelta(hours=hours)
        tv.insert(db, "charge_sessions", is_external=1, vehicle_plate=plate, start_time=local.strftime("%Y-%m-%dT%H:%M:%S"),
                  end_time=end.strftime("%Y-%m-%dT%H:%M:%S"), total_kwh=kwh, duration_minutes=int(hours * 60), odometer=state["od"],
                  cost_total=round(kwh * 0.59, 2), lat=at[0], lon=at[1], location_name="Away", operator="Op", soc_start=state["s"], soc_end=target)
    else:
        part = round(kwh / steps, 3)
        for i in range(steps):
            tv.insert(db, "charge_readings", timestamp=(local + timedelta(minutes=15 * (i + 1))).strftime("%Y-%m-%dT%H:%M:%S"), vehicle_plate=plate,
                      meter_start=round(meter, 3), meter_end=round(meter + part, 3), kwh=part, tibber_price=round(0.22 + 0.01 * (i % 7), 4),
                      odometer=state["od"], soc=round(state["s"] + (target - state["s"]) * (i + 1) / steps, 1))
            meter = round(meter + part, 3)
    state["s"] = target
    return meter
