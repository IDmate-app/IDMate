"""The export page and its packages (blueprints/exports.py)."""

import io
import time
import zipfile

from tests.test_vehicle_compare import client  # noqa: F401  (two vehicles with trips, two users)


def _wait(c):
    for _ in range(200):
        j = c.get("/api/exports/package").get_json()
        if j["state"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("package never finished")


def test_page_lists_everything_and_only_own_vehicles(client):
    import blueprints.exports as ex
    html = client(1).get("/exports").get_data(as_text=True)
    for c in ex.CATALOG:
        if c[0] != "journey_gpx":                      # no journeys here
            assert f'data-id="{c[0]}"' in html, c[0]
    assert "/admin#diagnostics" in html and "/charges/statement" in html and "Zwei" in html
    html = client(2).get("/exports").get_data(as_text=True)
    assert "/admin#diagnostics" not in html and "Zwei" not in html


def test_every_catalogue_address_exists(app_module):
    import blueprints.exports as ex
    urls = app_module.app.url_map.bind("localhost")
    v = {"id": 1, "plate": "A B 1"}
    sel = {"from": "2024-01-01", "to": "2024-01-31", "month": "2024-01", "ext": "1"}
    for c in ex.CATALOG:
        urls.match(ex._url(c[3].replace("{journey}", "1"), v, sel).split("?")[0])
    for _id, _group, url, _admin in ex.PAGES:
        urls.match(url.split("?")[0].split("#")[0])


def test_package_holds_the_files_of_the_routes(client):
    c = client(1)
    r = c.post("/api/exports/package", json={"items": ["training", "trips_csv"], "vehicles": [1, 2]})
    assert r.status_code == 200 and r.get_json()["total"] == 5
    j = _wait(c)
    assert j["state"] == "done" and j["missing"] == []
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/exports/package/file").get_data()))
    names = z.namelist()
    assert len(names) == 6 and "LIESMICH.txt" in names and "Vergleich/vergleich-1-2.json" in names
    own = next(n for n in names if n.startswith("Eins/") and "trainingsdaten" in n)
    assert z.read(own) == c.get("/api/model-training.csv?vehicle=1").get_data()
    assert client(2).get("/api/exports/package/file").status_code == 404       # another user's package


def test_package_refuses_foreign_vehicles_and_nonsense(client):
    c = client(2)
    assert c.post("/api/exports/package", json={"items": ["training"], "vehicles": [2]}).status_code == 400
    assert c.post("/api/exports/package", json={"items": [], "vehicles": [1]}).status_code == 400
    assert c.post("/api/exports/package", json={"items": ["training"], "vehicles": [1], "from": "x"}).status_code == 400


def test_a_part_that_fails_is_named_and_the_rest_arrives(client):
    c = client(1)
    c.post("/api/exports/package", json={"items": ["trips_csv", "trips_gpx"], "vehicles": [1]})   # GPX needs a period
    j = _wait(c)
    assert j["state"] == "done" and len(j["missing"]) == 1


def test_trip_list_of_a_named_vehicle(client):
    c = client(2)
    assert c.get("/export/csv?vehicle=1").status_code == 200
    assert c.get("/export/csv?vehicle=2").status_code == 404
    assert c.get("/trips/logbook.pdf?vehicle=2&year=2024&month=1").status_code == 404
