"""Lists of the administration say when they could not be loaded: an empty list means that there is nothing."""
import json
import pathlib
import re
import shutil
import subprocess

import pytest
import two_vehicles as tv

APP = pathlib.Path(__file__).resolve().parents[1]

CHECK = r"""
const src = require('fs').readFileSync(process.argv[2], 'utf8');
class El {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {}; this.attrs = {}; this.text = ''; }
  set textContent(t) { this.text = t; this.children = []; }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(' '); }
  setAttribute(k, v) { this.attrs[k] = v; }
  append(c) { this.children.push(c); }
  replaceChildren(...c) { this.children = c; }
  querySelector(s) { return this.children.find(c => '.' + c.className === s) || null; }
  addEventListener(n, f) { this.click = f; }
}
const box = new El('div'), seen = [];
global.document = { getElementById: id => id === 'list' ? box : null, createElement: t => new El(t) };
global.location = { pathname: '/admin', href: '' };
global.T = { list_loading: 'LOADING', list_failed: 'FAILED', list_retry: 'RETRY' };
console.warn = () => {};
let answer;
global.fetch = (url, o) => { seen.push(box.textContent); return answer(o); };
const reply = (status, body) => async () => ({ status, ok: status < 300, json: async () => JSON.parse(body) });
const { fillList, listJson } = new Function(src + '; return { fillList, listJson };')();
const load = ms => async () => { const d = await listJson('/x', ms); const p = new El('p'); p.textContent = 'ROWS ' + d.length; box.replaceChildren(p); return d; };
(async () => {
  const out = {};
  const run = async (name, a, ms) => { answer = a; box.children = []; await fillList(['list', 'missing'], load(ms)); out[name] = box.textContent; };
  await run('ok', reply(200, '[1,2]'));
  await run('empty', reply(200, '[]'));
  await run('server error', reply(500, '<html>'));
  await run('reason', reply(403, '{"error":"REASON"}'));
  await run('gateway', reply(504, '<html>'));
  await run('no json', reply(200, '<html>'));
  await run('offline', async () => { throw new TypeError('Failed to fetch'); });
  await run('no answer', o => new Promise((ok, no) => o.signal.addEventListener('abort', () => no(new Error('aborted')))), 20);
  out.stay = location.href;
  await run('signed out', reply(401, '{"error":"x"}'));
  out.href = location.href;
  answer = reply(200, '[1]');
  await box.children[0].children[0].click();
  out.retry = box.textContent;
  out.seen = [...new Set(seen)];
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_list_that_fails_says_so(tmp_path):
    (tmp_path / "check.js").write_text(CHECK)
    r = subprocess.run(["node", str(tmp_path / "check.js"), str(APP / "static/adminlist.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["ok"] == "ROWS 2" and out["empty"] == "ROWS 0" and out["retry"] == "ROWS 1"
    for case in ("server error", "reason", "gateway", "no json", "offline", "no answer", "signed out"):
        assert out[case].startswith("FAILED") and out[case].endswith("RETRY"), case
    assert "REASON" in out["reason"] and "504" in out["gateway"]
    assert out["seen"][0] == "LOADING"
    assert out["stay"] == "" and out["href"] == "/login?next=%2Fadmin"


def test_the_page_loads_its_lists_this_way(app_module, db, monkeypatch):
    tv.offline(monkeypatch)
    tv.fill(db)
    page = tv.client(app_module, tv.ADMIN).get("/admin", base_url=tv.BASE).get_data(as_text=True)
    assert "adminlist.js" in page
    for box in ("userList", "vehicleList", "ruleList", "chargeLocList", "purposeList", "gapsList", "haExportVehicles", "readApiState", "apiuList"):
        assert re.search(rf"fillList\(\[[^\]]*'{box}'", page), box
    # The accounts do not wait for the vehicles.
    users = page[page.index("function loadUsers()"):page.index("function saveUserVehicles")]
    assert users.index("showUsers(users, null)") < users.index("listJson('/api/vehicles')")
    assert not re.search(r"await \(await fetch\('/api/(admin/(users|values|gaps)|vehicles'|route-rules|charge/locations|operators)", page)
