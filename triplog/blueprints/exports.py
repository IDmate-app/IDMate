"""Every download of IDmate on one page (/exports), and several of them in one
ZIP. The files come from the routes that always made them; the page only
collects them, so a file from here is the same as from anywhere else.

A package is made in the background: a reverse proxy cuts requests after about
a minute, and the model data ask InfluxDB for a year of temperatures. It calls
the same routes with the cookie of the person who asked, so it can hold
nothing they could not download one by one."""

import io
import re
import secrets
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from urllib.parse import quote, unquote

from flask import Blueprint, Response, jsonify, render_template, request
from flask_login import current_user, login_required

import app as app_module
import config
from input_checks import day
import vehicle_pick
from app import GPX_MAX_DAYS, _translations, get_db, get_language, log

exports_bp = Blueprint("exports", __name__)

# id, group, format, address. {id} {plate} vehicle, {from} {to} dates (may be empty), {year} {month}, {journey},
# {ext} 1 = with charges on the road.
# need: what must be chosen first. pack: may go into a package.
CATALOG = (
    ("trips_csv", "trips", "CSV", "/export/csv?vehicle={id}&from={from}&to={to}", (), True),
    ("logbook", "trips", "PDF", "/trips/logbook.pdf?vehicle={id}&year={year}&month={month}", ("month",), True),
    ("trips_gpx", "trips", "GPX", "/export/gpx?vehicle={id}&from={from}&to={to}", ("range",), True),
    ("journey_gpx", "trips", "GPX", "/api/journeys/{journey}/gpx", ("journey",), False),
    ("charges_csv", "charges", "CSV", "/charges/export/csv?vehicle={plate}&from={from}&to={to}&ext={ext}", (), True),
    ("charges_all", "charges", "CSV", "/charges/export/all?vehicle={plate}&from={from}&to={to}", (), True),
    ("model_data", "models", "JSON", "/api/model-data?vehicle={id}", (), True),
    ("training", "models", "CSV", "/api/model-training.csv?vehicle={id}", (), True),
    ("learn", "models", "JSON", "/api/bms-learn/export?vehicle={id}", (), True),
)
# Pages that make a document of their own: only linked. (id, group, address, admins only)
PAGES = (("statement", "charges", "/charges/statement", False), ("certificate", "models", "/analysis?tab=bericht", False),
         ("diagnostics", "service", "/admin#diagnostics", True))
MODEL_SET = ("model_data", "training", "learn")
KEEP_S = 30 * 60
MAX_FILES = 40

_jobs, _lock = {}, threading.Lock()          # user id -> {id, state, step, done, total, data, name, at, missing}


def _t():
    return _translations.get(get_language(), _translations["DE"])


def _last_month():
    d = date.today().replace(day=1) - timedelta(days=1)
    return f"{d.year:04d}-{d.month:02d}"


@exports_bp.route("/exports")
@login_required
def exports_page():
    db = get_db()
    try:
        cars = vehicle_pick.visible(db)
        av = vehicle_pick.requested(db)
        journeys = [dict(r) for r in db.execute(
            "SELECT id, title, date_from, device FROM journeys ORDER BY date_from DESC").fetchall()]
        has_routes = db.execute("SELECT 1 FROM route_rules LIMIT 1").fetchone() is not None
    finally:
        db.close()
    seen = {c["device"] for c in cars}
    return render_template("exports.html", cars=cars, has_routes=has_routes, active_id=av["id"] if av else None, catalog=CATALOG, pages=PAGES,
                           journeys=[j for j in journeys if j["device"] in seen], month=_last_month(),
                           date_from=day(request.args.get("from")), date_to=day(request.args.get("to")), gpx_days=GPX_MAX_DAYS)


def _url(tpl, v, sel):
    y, m = (sel["month"] or _last_month()).split("-")
    vals = {"id": v["id"], "plate": v["plate"], "from": sel["from"], "to": sel["to"], "year": y, "month": str(int(m)),
            "ext": sel["ext"]}
    return re.sub(r"\{(\w+)\}", lambda x: quote(str(vals[x.group(1)]), safe=""), tpl)


def _fetch(url, who):
    """The answer of one of our own routes, as the person who asked would get it: (file name, bytes) or an error text."""
    with app_module.app.test_request_context(url, headers=who["headers"], environ_base={"REMOTE_ADDR": who["addr"]}):
        r = app_module.app.full_dispatch_request()
        r.direct_passthrough = False
        data = r.get_data()
        disp = r.headers.get("Content-Disposition", "")
        if r.status_code != 200:
            err = (r.get_json(silent=True) or {}).get("error") if r.is_json else None
            return None, err or f"HTTP {r.status_code}"
        m = re.search(r"filename\*=UTF-8''([^;]+)", disp) or re.search(r'filename="?([^";]+)"?', disp)
        return (unquote(m.group(1)) if m else None), data


def _run(uid, job, files, who, readme):
    buf, missing, names = io.BytesIO(), [], set()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n, (folder, label, url, fallback) in enumerate(files):
                job.update(step=label, done=n)
                try:
                    name, data = _fetch(url, who)
                except Exception as e:                      # one part must not cost the package
                    log.exception("exports: %s failed", label)
                    name, data = None, type(e).__name__
                if not isinstance(data, bytes):
                    missing.append(f"{label}: {data}")
                    continue
                path = f"{folder}/{name or fallback}".lstrip("/")
                while path in names:
                    path = path.replace(".", "-2.", 1)
                names.add(path)
                z.writestr(path, data)
            z.writestr("LIESMICH.txt", readme(sorted(names), missing))
        job.update(state="done" if names else "error", data=buf.getvalue(), done=len(files), missing=missing, at=time.time())
    except Exception as e:
        log.exception("exports: package failed")
        job.update(state="error", missing=[f"{type(e).__name__}: {e}"], at=time.time())


def _public(job):
    return {k: job.get(k) for k in ("id", "state", "step", "done", "total", "name", "missing")} | {
        "size": len(job.get("data") or b"")}


@exports_bp.route("/api/exports/package", methods=["POST"])
@login_required
def package_start():
    """{items: [catalog ids], vehicles: [ids], from, to, month} → the job. With model files of
    two or more vehicles their comparison comes along."""
    d = request.get_json(silent=True) or {}
    t = _t()
    sel = {k: str(d.get(k) or "") for k in ("from", "to", "month")}
    sel["ext"] = "0" if str(d.get("ext")) == "0" else "1"
    if any(x and not re.fullmatch(r"\d{4}-\d\d-\d\d", x) for x in (sel["from"], sel["to"])) \
            or (sel["month"] and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", sel["month"])):
        return jsonify({"error": t["err_invalid_date"]}), 400
    want = [c for c in CATALOG if c[5] and c[0] in (d.get("items") or [])]
    db = get_db()
    try:
        cars = [v for v in vehicle_pick.visible(db) if v["id"] in (d.get("vehicles") or [])]
    finally:
        db.close()
    if not want or not cars:
        return jsonify({"error": t["exp_err_nothing"]}), 400
    files, today = [], date.today().isoformat()
    for v in cars:
        car = v["name"] or v["plate"]
        folder = re.sub(r"[^\w-]+", "-", car).strip("-") or str(v["id"])
        files += [(folder, f"{car} · {t['exp_' + c[0]]}", _url(c[3], v, sel), f"{c[0]}.{c[2].lower()}") for c in want]
    if any(c[0] in MODEL_SET for c in want):
        for i, a in enumerate(cars):
            files += [("Vergleich", f"{t['cmp_title']} · {a['name'] or a['plate']} / {b['name'] or b['plate']}",
                       f"/api/compare?a={a['id']}&b={b['id']}", f"vergleich-{a['id']}-{b['id']}.json") for b in cars[i + 1:]]
    if len(files) > MAX_FILES:
        return jsonify({"error": t["exp_err_many"]}), 400
    head = [f"IDmate {config.VERSION} · {datetime.now().strftime('%d.%m.%Y %H:%M')}", ""]

    def readme(names, missing):
        return "\r\n".join(head + names + ([""] + [t["exp_missing"]] + missing if missing else []) + ["", t["exp_readme"]])
    uid = current_user.get_id()
    who = {"addr": request.remote_addr or "127.0.0.1",
           "headers": {k: request.headers[k] for k in ("Cookie", "User-Agent", "Host") if k in request.headers}}
    with _lock:
        for k in [k for k, j in _jobs.items() if j["state"] != "running" and time.time() - j["at"] > KEEP_S]:
            del _jobs[k]
        old = _jobs.get(uid)
        if old and old["state"] == "running":
            return jsonify(_public(old))
        job = _jobs[uid] = {"id": secrets.token_hex(6), "state": "running", "step": "", "done": 0, "total": len(files),
                            "name": f"idmate-export-{today}.zip", "at": time.time(), "data": None, "missing": []}
    threading.Thread(target=_run, name="exports", daemon=True, args=(uid, job, files, who, readme)).start()
    return jsonify(_public(job))


@exports_bp.route("/api/exports/package")
@login_required
def package_status():
    with _lock:
        job = _jobs.get(current_user.get_id())
    return jsonify(_public(job) if job else {})


@exports_bp.route("/api/exports/package/file")
@login_required
def package_file():
    with _lock:
        job = _jobs.get(current_user.get_id())
    if not job or job["state"] != "done":
        return jsonify({"error": _t()["err_not_found"]}), 404
    return Response(job["data"], mimetype="application/zip", headers={
        "Content-Disposition": f"attachment; filename={job['name']}", "Cache-Control": "no-store"})
