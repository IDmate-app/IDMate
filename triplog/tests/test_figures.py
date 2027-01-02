"""Who asks must not change a figure: an administrator and a user with all vehicles get the numbers of figures.json.

The file was written by the version before the access checks. A change of a calculation on purpose writes it anew:
FIGURES_WRITE=1 pytest tests/test_figures.py"""
import csv
import io
import json
import os
import pathlib
import re
from datetime import timedelta

import figures
import pytest
import two_vehicles as tv

FILE = pathlib.Path(__file__).with_name("figures.json")
YEAR = "from=2026-01-01&to=2026-12-31"
PLATES = (("car 1", tv.PLATE1), ("car 2", tv.PLATE2))
URLS = {
    "trips": f"/trips?{YEAR}", "trips csv": f"/export/csv?{YEAR}",
    "analysis": f"/api/analysis?{YEAR}", "purposes": "/api/analysis/yearly-purposes", "efficiency": f"/api/efficiency-data?{YEAR}",
    "between charges": f"/api/between-charges?{YEAR}", "countries": f"/api/visited-countries?{YEAR}",
    "charge statistics": f"/api/charge/stats?{YEAR}", "charges csv": f"/charges/export/csv?{YEAR}",
    "statement": "/charges/print?year=2026&month=3", "power": "/api/power?year=2026", "compare": "/api/compare?a=1&b=2&range=all",
    "journey 1": "/api/journeys/1/trips", "journey 1 page": "/journeys/1",
    **{f"{n} {k}": u.format(p) for n, p in PLATES for k, u in (
        ("capacity", "/api/vehicles/{}/capacity-detail"), ("report", "/api/vehicle-report?plate={}&" + YEAR))},
}

# Measured from today (last 365 days, per year so far, age of the telemetry): compared between the users only.
TODAY = re.compile(r"purposes|trips$|car \d (capacity|report)|analysis\.real|charge_sessions\.soc_|charges csv\.(SoC|Wh)|"
                   r"compare\.[ab]\.(coverage|dots|no_temp|real)")


def _collect(x, path, out):
    """Count and sum of the numbers per field; the rows of a list count as one field."""
    if isinstance(x, dict):
        for k, v in x.items():
            _collect(v, f"{path}.{re.sub(r'[0-9]+', '#', str(k))}", out)
    elif isinstance(x, list):
        for v in x:
            _collect(v, path, out)
    elif isinstance(x, (int, float)) and not isinstance(x, bool):
        n, total = out.get(path, (0, 0))
        out[path] = (n + 1, total + x)


def _numbers(text):
    found = re.findall(r"(?<![\w.,:-])\d+(?:[.,]\d+)?(?![\w:-]|[.,]\d)", text)
    return [float(n.replace(",", ".")) for n in found]


def _figures(name, r):
    assert r.status_code == 200, name
    out = {}
    if r.mimetype == "application/json":
        _collect(r.get_json(), name, out)
    elif r.mimetype == "text/html":
        page = re.sub(r"(?s)<(script|style|svg|select|nav|head)\b.*?</\1>", " ", r.get_data(as_text=True))
        _collect(_numbers(re.sub(r"<[^>]+>", " ", page)), name, out)
    else:
        for row in csv.DictReader(io.StringIO(r.get_data(as_text=True).lstrip("\ufeff")), delimiter=";"):
            for k, v in row.items():
                _collect(_numbers(str(v or "")), f"{name}.{k}", out)
    return {k: [n, round(total, 3)] for k, (n, total) in out.items()}


@pytest.fixture
def ask(app_module, db, monkeypatch):
    import detector
    tv.offline(monkeypatch)
    influx = figures.fill(db)
    monkeypatch.setattr(detector, "get_influx", lambda *a, **k: influx)
    detector.run_once(figures.START - timedelta(days=1), figures.START + timedelta(days=200))
    own = app_module.get_db()
    app_module.rebuild_charge_sessions(own)
    app_module._recompute_all_consumption(own)
    own.commit()
    own.close()

    def answers(user):
        c = tv.client(app_module, user)
        out = {}
        for name, url in URLS.items():
            out.update(_figures(name, c.get(url, base_url=tv.BASE)))
        return out

    def tables():
        out = {}
        for t in ("trips", "charges", "charge_sessions", "journey_trips"):
            _collect([dict(r) for r in db.execute(f"SELECT * FROM {t}")], t, out)
        return {k: [n, round(total, 3)] for k, (n, total) in out.items()}
    return answers, tables


def _fixed(found):
    return {part: {k: v for k, v in d.items() if not TODAY.match(k)} for part, d in found.items()}


def test_everybody_with_all_vehicles_gets_the_same_figures_as_before(ask):
    answers, tables = ask
    found = {"tables": tables(), "answers": answers(tv.ADMIN)}
    if os.environ.get("FIGURES_WRITE"):
        FILE.write_text(json.dumps(_fixed(found), indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    assert found["tables"]["trips.id"][0] > 300 and found["tables"]["charge_sessions.id"][0] > 80
    assert _fixed(found) == json.loads(FILE.read_text())
    assert answers(tv.FAMILY) == found["answers"]
