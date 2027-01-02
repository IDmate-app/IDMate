"""The second sender beside the stick (second_source.py): trips, charges and kWh of made-up days with the stick alone,
Mate alone, both, shifted clocks and failures in the middle. What is right today stays right, and nothing is there twice."""
import math
import time

import pytest
import second_world as sw
import two_vehicles as tv

COMMUTE = [("drive", 25, 60), ("park", 90), ("drive", 25, 60)]
TOWN = [("drive", 8, 40), ("halt", 60), ("drive", 6, 35), ("halt", 120), ("drive", 9, 45)]
MOTORWAY = [("drive", 70, 130)]
AC = [("drive", 20, 50), ("park", 6), ("charge", 180, 11, False)]
DC = [("drive", 50, 120), ("charge", 25, 120, True), ("drive", 40, 120)]
ALL = [("drive", 30, 80), ("charge", 20, 90, True), ("drive", 30, 100), ("park", 60), ("drive", 12, 40), ("park", 6), ("charge", 120, 11, False)]
AT_ONCE = [("drive", 20, 50), ("charge", 180, 11, False)]       # plugged in at once: the scan counts the first minutes to the trip

JUNE = (2026, 6, 10)
SUMMER_ENDS, SUMMER_BEGINS = (2026, 10, 25, 1, 30), (2026, 3, 29, 1, 30)

# name: (start, legs, settings). Windows in minutes since the start.
#   stick / mate False: does not send at all      *_dead: records nothing   *_off: keeps its rows and sends them afterwards
#   phase, lag: Mate looks at other seconds / its clock is off (s)           influx: InfluxDB away     restart: server anew
SETS = {
    "stick alone, commute": (JUNE, COMMUTE, {"mate": False}),
    "stick alone, town": (JUNE, TOWN, {"mate": False}),
    "stick alone, motorway": (JUNE, MOTORWAY, {"mate": False}),
    "stick alone, AC": (JUNE, AC, {"mate": False}),
    "stick alone, DC": (JUNE, DC, {"mate": False}),
    "stick alone, whole day": (JUNE, ALL, {"mate": False}),
    "Mate alone, commute": (JUNE, COMMUTE, {"stick": False}),
    "Mate alone, town": (JUNE, TOWN, {"stick": False}),
    "Mate alone, motorway": (JUNE, MOTORWAY, {"stick": False}),
    "Mate alone, AC": (JUNE, AC, {"stick": False}),
    "Mate alone, DC": (JUNE, DC, {"stick": False}),
    "Mate alone, whole day": (JUNE, ALL, {"stick": False}),
    "both, commute": (JUNE, COMMUTE, {}),
    "both, town": (JUNE, TOWN, {}),
    "both, motorway": (JUNE, MOTORWAY, {}),
    "both, AC": (JUNE, AC, {}),
    "both, DC": (JUNE, DC, {}),
    "both, whole day": (JUNE, ALL, {}),
    "both, AC at once": (JUNE, AT_ONCE, {}),
    "Mate alone, AC at once": (JUNE, AT_ONCE, {"stick": False}),
    "both, Mate 1 s off": (JUNE, ALL, {"phase": 1}),
    "both, Mate's clock 7 s ahead": (JUNE, ALL, {"lag": 7}),
    "both, Mate's clock 20 s behind": (JUNE, ALL, {"lag": -20}),
    "stick dies in the middle of a drive": (JUNE, MOTORWAY, {"stick_dead": [(30, None)]}),
    "stick dies in an AC charge": (JUNE, AC, {"stick_dead": [(80, None)]}),
    "stick dies in a DC charge": (JUNE, DC, {"stick_dead": [(60, None)]}),
    "stick pauses 20 min in a drive": (JUNE, MOTORWAY, {"stick_dead": [(25, 45)]}),
    "stick pauses 30 min in an AC charge": (JUNE, AC, {"stick_dead": [(60, 90)]}),
    "stick comes back again and again": (JUNE, MOTORWAY, {"stick_dead": [(10, 16), (24, 31), (40, 52)]}),
    "stick without net, sends it all later": (JUNE, ALL, {"stick_off": [(5, 320)]}),
    "stick without net 15 min in a drive": (JUNE, MOTORWAY, {"stick_off": [(20, 35)]}),
    "stick without net in a DC charge": (JUNE, DC, {"stick_off": [(45, 85)]}),
    "stick without net for two days": (JUNE, [*ALL, ("park", 2880), *COMMUTE], {"stick_off": [(0, 2900)]}),
    "Mate without net, sends it later": (JUNE, ALL, {"mate_off": [(0, 300)]}),
    "Mate's rows fill a gap two days later": (JUNE, [*COMMUTE, ("park", 2880), *TOWN], {"stick_dead": [(0, 300)], "mate_off": [(0, 2900)]}),
    "Mate dies in a drive": (JUNE, MOTORWAY, {"mate_dead": [(20, None)]}),
    "both away in turn": (JUNE, ALL, {"stick_dead": [(0, 90)], "mate_dead": [(90, None)]}),
    "over the end of the month": ((2026, 10, 31, 22, 45), [("drive", 40, 90), ("park", 6), ("charge", 90, 11, False)], {"stick_dead": [(60, None)]}),
    "over the end of summer time": (SUMMER_ENDS, [("drive", 120, 90), ("park", 6), ("charge", 60, 11, False)], {"stick_dead": [(50, 110)]}),
    "over the start of summer time": (SUMMER_BEGINS, [("drive", 60, 90), ("park", 6), ("charge", 60, 11, False)], {"stick_dead": [(20, 50)]}),
    "InfluxDB away while the stick is dead": (JUNE, MOTORWAY, {"stick_dead": [(20, None)], "influx": [(30, 50)]}),
    "server started anew in the middle": (JUNE, ALL, {"stick_off": [(10, 120)], "restart": [40, 121, 200]}),
}


def play(app_module, db, monkeypatch, name, mode, third=False, only=None, **more):
    start, legs, o = SETS[name]
    day = sw.Day(sw.at(*start), legs)
    win = {k: sw.spans(day, *o.get(k, ())) for k in ("stick_dead", "stick_off", "mate_dead", "mate_off", "influx")}
    stick = sw.arrivals(day.rows(sw.ODO_OFFSET), win["stick_dead"], win["stick_off"]) if o.get("stick", True) else []
    mate = sw.arrivals(day.rows(0, phase=o.get("phase", 0), every=2, lag=o.get("lag", 0), halt_row=True),
                       win["mate_dead"], win["mate_off"]) if o.get("mate", True) else []
    if only:
        mate = [(a, ts, {k: v for k, v in f.items() if k in only}) for a, ts, f in mate]
    other = sw.arrivals(day.rows(0, phase=1, lag=-3, halt_row=True), delay=9) if third else []
    store = sw.run(app_module, db, monkeypatch, day, stick, mate, other, mode, influx_down=win["influx"],
                   restart=[day.t0 + m * 60 for m in o.get("restart", ())], **more)
    return day, store, {ts for _, ts, _ in stick}


@pytest.fixture
def world(app_module, db, monkeypatch):
    tv.fill(db)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    return lambda name, mode, **more: play(app_module, db, monkeypatch, name, mode, **more)


CAR_ONLY = ("la", "lo", "hd", "v", "od")       # what Android Auto tells without the stick


@pytest.mark.parametrize("name", ["both, whole day", "both away in turn", "stick without net for two days", "stick dies in an AC charge",
                                  "Mate dies in a drive", "stick pauses 20 min in a drive", "Mate without net, sends it later"])
def test_a_third_sender_only_fills_what_is_left(name, world, db):
    day, store, stick = world(name, "worker", third=True)
    assert sw.errors(db, day) == []
    second = {t for t in store.points if t not in stick}
    assert sw.doubled(store, second) == 0 and stick <= set(store.points)
    assert second == {r[0] + 0.5 for r in db.execute("SELECT ts FROM second_rows WHERE state = 'used'")}
    if name == "both, whole day":
        assert not second


def test_without_the_stick_the_car_alone_still_gives_the_trips(world, db):
    day, _, _ = world("Mate alone, commute", "worker", only=CAR_ONLY)
    wrong = [e for e in sw.errors(db, day) if not e[0].startswith("kWh")]
    assert wrong == []


@pytest.mark.parametrize("name", SETS)
def test_day(name, world, db):
    day, _, _ = world(name, "stick")
    before = sw.errors(db, day)
    day, store, stick = world(name, "worker")
    after = sw.errors(db, day)
    if "at once" in name:                                      # as today with a stick that misses nothing
        assert [w for w, _ in after] == ["kWh driven", "trip end s"]
        after = before = []
    assert after == [], f"before: {before}"
    second = {t for t in store.points if t not in stick}
    assert sw.doubled(store, second) == 0
    assert stick <= set(store.points)                          # never a row of the stick touched
    if name.startswith(("stick alone", "both,")):
        assert before == [] and not second                     # exactly as today
    used = {r[0] + 0.5 for r in db.execute("SELECT ts FROM second_rows WHERE state = 'used'")}
    assert second == used                                      # nothing left behind, nothing forgotten


def test_billed_days_are_neither_filled_nor_thinned(world, db):
    day, store, stick = world("stick dies in an AC charge", "worker", billed="2026-06-10")
    assert set(store.points) == stick
    assert not db.execute("SELECT COUNT(*) FROM second_rows").fetchone()[0]


def test_a_filled_gap_stays_once_it_is_billed(app_module, db, monkeypatch):
    import second_source as ss
    tv.fill(db)
    clock, store = [sw.at(*JUNE).timestamp()], sw.MemoryInflux()
    now = int(clock[0])
    db.execute("DELETE FROM settings WHERE key = 'charge_billed_until'")
    db.commit()
    s = ss.SecondSource(app_module.get_db, {"mate": tv.DEV1}, store, clock=lambda: clock[0])
    assert s.take("mate", {"ts": now, "v": 50.0, "la": 52.0, "lo": 13.0})
    clock[0] += 200
    s.round()
    assert set(store.points) == {now + 0.5}
    db.execute("INSERT INTO settings (key, value) VALUES ('charge_billed_until', '2026-06-10')")
    db.commit()
    store.write(tv.DEV1, now, {"v": 50.0, "la": 52.0, "lo": 13.0})
    s.note_stick(tv.DEV1, now)
    clock[0] += 60
    s.round()
    assert set(store.points) == {now, now + 0.5}


def test_rule_when_the_stick_covers_a_moment():
    from second_source import covered
    a, b = {"la": 52.0, "lo": 13.0}, {"la": 52.01, "lo": 13.0}         # 1.1 km apart
    assert covered(50, b, [0, 120], [a, a])                            # between two close rows, whatever it says
    assert not covered(100, a, [0, 200], [a, a])
    assert covered(50, a, [0], [a]) and not covered(50, b, [0], [a])   # at the edge: only without news
    assert not covered(61, a, [0], [a])
    assert covered(30, {"od": 11}, [0], [{"od": 10}]) and not covered(30, {"od": 12}, [0], [{"od": 10}])
    assert not covered(5, a, [], [])


def test_same_row_again_and_live_only_while_the_stick_is_silent(app_module, db):
    import second_source as ss
    tv.fill(db)
    clock = [1_780_000_000.0]
    s = ss.SecondSource(app_module.get_db, {"mate": tv.DEV1}, sw.MemoryInflux(), clock=lambda: clock[0])
    row = {"ts": clock[0], "s": 50.0}
    assert s.take("mate", dict(row)) and s.take("mate", dict(row))
    assert db.execute("SELECT COUNT(*) FROM second_rows").fetchone()[0] == 1
    assert not s.stick_silent(tv.DEV1)                                  # just started: the stick gets its time
    clock[0] += 91
    assert s.stick_silent(tv.DEV1)
    s.note_stick(tv.DEV1, clock[0] - 3)
    assert not s.stick_silent(tv.DEV1)
    s.note_stick(tv.DEV1, clock[0] - 4000)                              # from the stick's memory: says nothing about now
    clock[0] += 91
    assert s.stick_silent(tv.DEV1)
    assert not s.take("mate", {"ts": clock[0]})
    assert math.isclose(s.status("mate")["last_at"], clock[0] - 182)


def test_odometer_like_the_sticks(app_module, db, monkeypatch):
    import config
    import second_source as ss
    import stick_cfg
    tv.fill(db)
    monkeypatch.setattr(config, "ODO_OFFSET_KM", 5)
    s = ss.SecondSource(app_module.get_db, {"mate": tv.DEV1}, None)
    row = {"ts": time.time() + 5, "od": 100.0}
    assert s.take("mate", row) and row["od"] == 100.0                    # an older stick adds nothing either
    stick_cfg.note_stick_offset(db, tv.DEV1, 5)
    row = {"ts": time.time() + 6, "od": 100.0}
    assert s.take("mate", row) and row["od"] == 105.0
    s.note_info("mate", {"fw": "2.6.0", "odo": 5})                       # the sender says it has added it itself
    row = {"ts": time.time() + 7, "od": 105.0}
    assert s.take("mate", row) and row["od"] == 105.0
