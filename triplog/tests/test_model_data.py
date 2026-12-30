"""Model data for analysis (AARE-Mate-System L-128): one JSON file with everything the learned models rest on - each
trip with what the model says for it, so that the fit can be recomputed from the file alone; the charges one by one;
nothing that says where the car was or which car it is."""
import json
from datetime import datetime, timedelta, timezone

import bms_learn as bl
from test_range_model import _client, _seed_trips, _temp_of


def _charge_rows():
    """A DC charge of 40 minutes: 20 -> 60 %, 150 kW into the battery (the stick sends it negative), battery 25 -> 35 C."""
    t0 = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    return [{"_time": t0 + timedelta(seconds=10 * k), "p": -150.0, "i": -380.0, "u": 395.0, "bt": 25.0 + k / 24.0,
             "s": 20.0 + k / 6.0, "c": 1, "dc": 1, "v": 0.0} for k in range(241)]


def _setup(app_module, db, monkeypatch):
    import blueprints.bms as bms
    import charge_profile
    import model_data
    monkeypatch.setattr(bms, "_series", lambda device, hours=36: [])
    monkeypatch.setattr(bms, "_hourly", lambda device, field="et": {"x": 2.0} if field == "et" else {})
    monkeypatch.setattr(bl, "trip_temp", lambda hourly, a, b: _temp_of(a) if hourly else None)
    t0 = datetime(2026, 11, 20, 11, 50, tzinfo=timezone.utc)
    monkeypatch.setattr(charge_profile, "charge_windows", lambda db, device, plate: [(t0, t0 + timedelta(hours=1))])
    monkeypatch.setattr(charge_profile, "fetch_rows", lambda device, windows, client=None: _charge_rows())
    bms._model_cache.clear(); model_data._cache.clear(); charge_profile._cache.clear()
    c = _client(app_module, db)
    _seed_trips(db)
    recent = (datetime.now() - timedelta(days=20)).replace(hour=18, minute=0, second=0, microsecond=0)
    def at(minutes):
        return (recent + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    db.execute("INSERT INTO charge_sessions (session_number, is_external, vehicle_plate, start_time, end_time, total_kwh, avg_kw, soc_start, soc_end, "
               "location_name, lat, lon) VALUES ('W-1', 0, 'NOX', ?, ?, 40.0, 10.5, 30, 80, 'Secret Charger', 53.5, 10.0)", (at(0), at(240)))
    db.execute("INSERT INTO charge_sessions (session_number, is_external, vehicle_plate, start_time, end_time, total_kwh, avg_kw, soc_start, soc_end, "
               "cost_total, operator, location_name) VALUES ('E-1', 1, 'NOX', ?, ?, 55.0, 110.0, 20, 85, 12.34, 'IONITY', 'Secret Charger')", (at(1500), at(1530)))
    db.execute("INSERT INTO charges (device, start_time, end_time, lat, lon, address, type, soc_start, soc_end, energy_kwh, max_power_kw) "
               "VALUES ('dev1', ?, ?, 53.5, 10.0, 'Secret Street 1', 'dc', 20, 70, 42.0, 180.0)", (at(3000), at(3025)))
    db.commit()
    return c


def test_every_figure_of_the_fit_can_be_recomputed_from_the_file(app_module, db, monkeypatch):
    import blueprints.bms as bms
    import charge_profile
    import model_data
    c = _setup(app_module, db, monkeypatch)
    try:
        r = c.get("/api/model-data")
        assert r.status_code == 200 and "idmate-modelldaten-1-" in r.headers["Content-Disposition"]
        raw = r.get_data(as_text=True)
        x = json.loads(raw)
        assert x["format"] == "idmate-model-data/1" and "consumption" in x["sections"] and x["about"]["checks"][0]["id"] == "C1"
        cons, k = x["consumption"], x["constants"]
        m = cons["model"]
        assert m["form"] == "km" and x["summary"]["consumption_model"]["a"] == m["a"]
        rows = [dict(zip(cons["trips"]["columns"], row)) for row in cons["trips"]["rows"]]
        assert len(rows) == 90 and x["summary"]["trips_in_the_file"] == 90
        used = [t for t in rows if t["used"]]
        assert len(used) == m["n"] == cons["excluded"]["points_of_the_fit"]
        for t in used:
            # the model's figure from the formula, the coefficients and the constants in the file - nothing else
            cold = max(0.0, k["COLD_C"] - t["temp_c"])
            assert cold == t["cold_k"]
            air = (273.15 + k["AIR_REF_C"]) / (273.15 + t["temp_c"]) if m["air"] else 1.0
            assert abs(air - t["air"]) < 1e-4
            pred = m["a"] + m["b"] * (t["kmh"] / 100) ** 2 * air + m["c"] * cold + m["p"] * cold * 100 / max(t["kmh"], k["HEAT_V_MIN"]) \
                + m["e_start"] * t["start_w"] * 100 / t["km"]
            assert abs(pred - t["pred_kwh100"]) < 0.05, t
            assert abs(t["kwh100"] - t["pred_kwh100"] - t["resid_kwh100"]) < 0.02
            assert 0 < t["weight"] <= 1 and t["fold"] in range(k["CV_FOLDS"]) and t["why_not"] is None
            assert t["start_utc"].endswith("Z") and len(t["start_utc"]) == 17
        # what was left out, and why
        short = [t for t in rows if not t["used"]]
        assert short and all(t["why_not"] == "short" and t["km"] < k["MIN_CONS_KM"] for t in short)
        assert cons["excluded"]["by_reason"]["short"] == len(short) and cons["excluded"]["window_trips"] == 90
        # the forms with every fold, the quality of the fit by band
        assert set(cons["forms"]) == {"km", "hour", "flat"} and len(cons["forms"]["km"]["folds"]) == k["CV_FOLDS"]
        assert cons["forms"]["km"]["cv_kwh100"] == m["cv"]["km"]
        q = cons["fit_quality"]
        assert abs(q["bias_kwh100"]) < 0.3 and q["mae_kwh100"] < 1.0 and sum(b["n"] for b in q["by_speed"]) == q["n"]
        # the start energy with the trips it was measured on
        st = cons["start_energy"]
        assert st["n"] == len(st["samples"]) >= k["START_MIN_TRIPS"] and abs(st["e_start_kwh"] - 0.4) < 0.1
        assert all(rows[s["n"]]["start_sample"] for s in st["samples"])
        # what the app is served ties the server's model to the app's copy
        assert cons["served_to_the_app"]["consumption"][0]["v"] == 30
        # the charge one by one: per percent of level the power and the battery temperature
        ch = x["charging"]["charges"]
        head = dict(zip(ch["list"]["columns"], ch["list"]["rows"][0]))
        assert head["level_from_pct"] == 20.0 and head["max_kw"] == 150.0 and abs(head["kwh"] - 100.0) < 1.0 and head["start_utc"] == "2026-11-20T12:00Z"
        curve = [dict(zip(ch["by_level"]["columns"], row)) for row in ch["by_level"]["rows"]]
        assert [p["level_pct"] for p in curve][:3] == [20, 21, 22] and all(p["kw"] == 150.0 for p in curve) and curve[0]["s"] == 60
        assert curve[0]["batt_c"] < curve[-1]["batt_c"]
        assert x["charging"]["built_in_dc_curve"]["rows"][3] == [20.0, 196.0] and x["charging"]["profile_dc"]["charges"] == 1
        # what the charge itself teaches: its curve by level, and the share by battery temperature (here all of it, warm)
        learned = ch["learned"]
        lc = [dict(zip(learned["curve"]["columns"], r)) for r in learned["curve"]["rows"]]
        assert lc[0]["level_pct"] == 20 and all(p["kw"] == 150.0 and p["kw_highest"] == 150.0 and p["charges"] == 1 for p in lc)
        ls = [dict(zip(learned["share_by_battery_temp"]["columns"], r)) for r in learned["share_by_battery_temp"]["rows"]]
        assert ls[0]["batt_from_c"] == 24 and all(p["share_highest"] == 1.0 for p in ls)
        # every charge of the year, also those the stick sent no rows for (I-004) - without where and what it cost
        book = x["charging"]["book"]
        rows = [dict(zip(book["charges"]["columns"], r)) for r in book["charges"]["rows"]]
        assert [(r["where"], r["dc"], r["grid_kwh"], r["level_to_pct"]) for r in rows] == [("wallbox", False, 40.0, 80.0), ("outside", True, 55.0, 85.0)]
        assert rows[0]["battery_kwh"] < 40.0 and rows[0]["start_utc"].endswith("Z") and rows[1]["min"] == 30.0
        seen = [dict(zip(book["seen_by_the_car"]["columns"], r)) for r in book["seen_by_the_car"]["rows"]]
        assert seen == [{"start_utc": seen[0]["start_utc"], "min": 25.0, "type": "dc", "level_from_pct": 20.0, "level_to_pct": 70.0, "energy_kwh": 42.0, "max_kw": 180.0}]
        assert x["summary"]["charges_in_the_book"] == 2 and x["summary"]["charges_seen_by_the_car"] == 1 and ch["fragments_left_out"] == 0
        for word in ("Secret Charger", "IONITY", "12.34"):
            assert word not in raw, word
        # nothing that says where the car was or which car it is
        for word in ("NOX", "dev1", "Secret", "start_lat", "53.5", "start_address", "Bearer"):
            assert word not in raw, word
        # the same answer for a while (the build asks InfluxDB), and the link on the export page
        assert c.get("/api/model-data").get_data(as_text=True) == raw
        assert 'data-url="/api/model-data' in c.get("/exports").get_data(as_text=True)
    finally:
        bms._model_cache.clear(); model_data._cache.clear(); charge_profile._cache.clear()


def test_the_app_gets_it_with_the_vehicles_token(app_module, db, monkeypatch):
    import blueprints.bms as bms
    import charge_profile
    import model_data
    c = _setup(app_module, db, monkeypatch)
    try:
        app_module._login_attempts.clear()
        other = app_module.app.test_client()
        assert other.get("/api/v1/model-data").status_code == 404                       # the read API is off
        c.post("/api/admin/read-api", json={"enabled": True})
        tok = c.post("/api/admin/read-api/1/key", json={}).get_json()["token"]
        assert other.get("/api/v1/model-data").status_code == 401
        t = other.get("/api/v1/model-data", headers={"Authorization": f"Bearer {tok}"}).get_json()
        assert t["type"] == "model_data" and t["data"]["format"] == "idmate-model-data/1"
        assert t["data"]["consumption"]["model"]["form"] == "km" and len(t["data"]["consumption"]["trips"]["rows"]) == 90
        assert "model_data" in other.get("/api/v1/capabilities", headers={"Authorization": f"Bearer {tok}"}).get_json()["data"]
    finally:
        app_module._login_attempts.clear()
        bms._model_cache.clear(); model_data._cache.clear(); charge_profile._cache.clear()


def test_the_share_by_temperature_is_learned_from_every_charge():
    """AARE-Mate-Navi L-067 (03.12.2026: "im Idealfall lädt er ja immer temperiert ... er muss aber den Vorteil erkennen"):
    no cold charge is needed - each charge begins at some temperature, and what it took there against the warm curve
    is its share; a charger that held a charge back shows less and does not lower it."""
    import charge_profile

    def charge(day, start_c, kw_of, minutes=20):
        t0 = datetime(2026, 12, day, 10, 0, tzinfo=timezone.utc)
        return [{"_time": t0 + timedelta(seconds=10 * k), "p": -kw_of(start_c + k / 12.0), "i": -kw_of(start_c + k / 12.0) * 2.5, "u": 400.0, "bt": start_c + k / 12.0,
                 "s": 15.0 + k / 4.0, "c": 1, "dc": 1, "v": 0.0} for k in range(minutes * 6 + 1)]
    warm = charge(1, 28.0, lambda c: 190.0)                        # warm: the full curve
    tempered = charge(2, 16.0, lambda c: 190.0 * min(1.0, 0.8 + (c - 16.0) * 0.05))      # warmed to 16 °C: 0.8, rising to all of it at 20 °C
    held = charge(3, 16.0, lambda c: 100.0)                         # the same battery at a weak charger: tells nothing
    t = charge_profile.session_table(warm + tempered + held, "dc", 60)["learned"]
    share = {r[0]: r for r in t["share_by_battery_temp"]["rows"]}
    assert abs(share[16][2] - 0.85) < 0.06 and share[16][3] == 2 and share[16][4] == 1     # two charges there, one near the highest
    assert share[20][2] > 0.97 and share[28][2] == 1.0
    # AARE-Mate-Navi L-072: the charge that reached the curve once warm proved its charger strong - its share while
    # colder is the battery's own; the one held back at 100 kW proves nothing and is not served
    assert abs(share[16][5] - 0.85) < 0.06 and share[16][6] == 1
    # AARE-Mate-Navi I-103: one charge alone does not lower what the planning takes - the second one does
    assert [p for p in charge_profile.served(t)["share"] if 16 <= p[0] < 18] == []
    again = charge(4, 16.0, lambda c: 190.0 * min(1.0, 0.8 + (c - 16.0) * 0.05))
    t = charge_profile.session_table(warm + tempered + held + again, "dc", 60)["learned"]
    served = charge_profile.served(t)
    at16 = [p for p in served["share"] if 16 <= p[0] < 18][0]
    assert abs(at16[1] - 0.85) < 0.06 and at16[2] == 2
    assert served["curve"] and all(kw == 190.0 for _level, kw in served["curve"])      # three charges warm by now: the curve is served
    curve = {r[0]: r for r in t["curve"]["rows"]}
    assert curve[30][1] == 190.0 and curve[30][2] == 190.0


def test_a_weak_charger_never_passes_for_a_cold_battery():
    """AARE-Mate-Navi I-103 (06.12.2026: "dass langsame Ladestationen, die nur 110 kW hergeben, nicht den Schein eintrügen,
    dass der Akku gerade nur mit 110 kW bei 17 Grad laden könnte"): a charger held at 110 kW meets the car's curve high in
    the level, where the curve itself is no more - that proved it "strong" and its 110 kW at 17 °C passed for the
    battery's share. Its current never rose above what it gave cold: nothing proved, nothing served, however often."""
    import charge_profile

    def curve(level):
        return 190.0 if level < 35 else max(60.0, 190.0 - (level - 35) * 2.4)

    def charge(day, start_c, limit_kw, start_level=15.0, minutes=40):
        t0 = datetime(2026, 12, day, 10, 0, tzinfo=timezone.utc)
        rows = []
        for k in range(minutes * 6 + 1):
            level, c = start_level + k / 4.0, start_c + k / 12.0
            kw = min(limit_kw, curve(level))
            rows.append({"_time": t0 + timedelta(seconds=10 * k), "p": -kw, "i": -kw * 2.5, "u": 400.0, "bt": c, "s": level,
                         "c": 1, "dc": 1, "v": 0.0})
        return rows
    strong = [charge(d, 30.0, 400.0) for d in (1, 2, 3)]            # warm at strong chargers: the curve
    weak = [charge(d, 16.0, 110.0) for d in (4, 5, 6)]              # 16 °C at a charger that gives 110 kW, three times
    t = charge_profile.session_table([r for c in strong + weak for r in c], "dc", 60)["learned"]
    share = {r[0]: r for r in t["share_by_battery_temp"]["rows"]}
    assert abs(share[16][2] - 110.0 / 190.0) < 0.02 and share[16][3] == 3      # seen, as a lower bound
    assert share[16][5] is None and share[16][6] == 0                        # but measured by none of them
    assert [p for p in charge_profile.served(t)["share"] if p[0] < 24] == []
    # and the curve is not pulled down either
    assert {r[0]: r[1] for r in t["curve"]["rows"]}[30] == 190.0


def test_fragments_and_rows_without_a_power_field(monkeypatch):
    """I-004: the stick's rows of a few minutes without energy are no charge; an older stick's rows carry no power
    field (voltage x current then) and lie minutes apart."""
    import charge_profile
    t0 = datetime(2026, 4, 5, 13, 49, tzinfo=timezone.utc)
    old = [{"_time": t0 + timedelta(minutes=3 * k), "p": None, "i": -250.0, "u": 400.0, "bt": 35.0 + k, "s": 40.0 + 4 * k, "c": 1, "dc": 1, "v": 0.0}
           for k in range(6)]                                               # 15 min, 100 kW, rows 3 min apart
    scrap = [{"_time": t0 + timedelta(hours=5, seconds=20 * k), "p": -110.0, "i": -280.0, "u": 395.0, "bt": 30.0, "s": 65.9, "c": 1, "dc": 1, "v": 0.0}
             for k in range(4)]                                             # one minute of it: a fragment
    t = charge_profile.session_table(old + scrap, "dc", 60)
    assert t["fragments_left_out"] == 1 and len(t["list"]["rows"]) == 1
    head = dict(zip(t["list"]["columns"], t["list"]["rows"][0]))
    assert head["max_kw"] == 100.0 and abs(head["kwh"] - 25.0) < 0.1 and head["level_from_pct"] == 40.0 and head["level_to_pct"] == 60.0
    assert [r[2] for r in t["by_level"]["rows"]] == [100.0] * 5


def test_a_part_that_fails_leaves_the_rest(app_module, db, monkeypatch):
    import blueprints.bms as bms
    import charge_profile
    import model_data
    c = _setup(app_module, db, monkeypatch)
    try:
        def broken(db, device, plate):
            raise OSError("influx down")
        monkeypatch.setattr(charge_profile, "charge_windows", broken)
        x = json.loads(c.get("/api/model-data").get_data(as_text=True))
        assert x["charging"]["error"].startswith("OSError") and x["consumption"]["model"]["form"] == "km"
        assert x["summary"]["dc_charges_with_curve"] == 0
    finally:
        bms._model_cache.clear(); model_data._cache.clear(); charge_profile._cache.clear()
