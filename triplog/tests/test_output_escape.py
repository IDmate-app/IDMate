"""Stored texts and colours reach the page as text, and the page loads scripts only from the own server."""
import glob
import json
import os
import re
import shutil
import subprocess

import pytest
import two_vehicles as tv

ROOT = os.path.join(os.path.dirname(__file__), "..")
TEMPLATES = sorted(glob.glob(os.path.join(ROOT, "templates", "*.html")))


def _read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


@pytest.mark.skipif(not shutil.which("node"), reason="node missing")
def test_esc_handles_quotes_numbers_and_null():
    fn = re.search(r"function esc\(s\) \{.*?\n\}", _read("static", "idmate.js"), re.S).group(0)
    js = fn + "\nconsole.log(JSON.stringify([esc('<b>&\"\\''), esc(0), esc(1.5), esc(null), esc(undefined), esc(false)]))"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["&lt;b&gt;&amp;&quot;&#39;", "0", "1.5", "", "", "false"]


def test_pages_share_one_escape_function():
    for path in TEMPLATES:
        with open(path, encoding="utf-8") as f:
            assert "function esc(" not in f.read(), os.path.basename(path)
    base = _read("templates", "_base.html")
    tag = re.search(r"<script[^>]*idmate\.js[^>]*>", base).group(0)
    assert "defer" not in tag and "async" not in tag      # inline scripts use esc() at once


def test_map_tooltips_are_escaped():
    """Leaflet takes tooltip and popup strings as HTML."""
    for path in TEMPLATES:
        with open(path, encoding="utf-8") as f:
            for call in re.findall(r"\.bind(?:Tooltip|Popup)\((\w+(?:\.\w+)+[^,)]*)", f.read()):
                pytest.fail(f"{os.path.basename(path)}: {call}")


def test_no_script_from_another_server():
    for path in TEMPLATES:
        with open(path, encoding="utf-8") as f:
            html = f.read()
        assert not re.search(r"<script[^>]+src=[\"']https?:|cdn\.jsdelivr|unpkg\.com", html), os.path.basename(path)
    used = {m for p in TEMPLATES for m in re.findall(r"vendor/([\w.-]+)", open(p, encoding="utf-8").read())}
    assert {"chart.js", "topojson-client.js", "leaflet-heat.js", "countries-50m.json"} <= used
    for name in used:
        assert os.path.exists(os.path.join(ROOT, "static", "vendor", name)), name


def test_content_policy_names_only_the_own_server_for_scripts(app_module):
    policy = app_module.app.test_client().get("/login", base_url=tv.BASE).headers["Content-Security-Policy"]
    rules = {p.split()[0]: p.split()[1:] for p in policy.split(";") if p.strip()}
    for name in ("script-src", "style-src", "font-src"):
        assert not [x for x in rules[name] if x.startswith("http")], name
    assert rules["base-uri"] == rules["object-src"] == ["'none'"] and rules["form-action"] == ["'self'"]
