/* Editor of the charging statement (/charges/statement): statistics, bill and
 * method, texts, and the PDF from the document that is loaded out of sight. */
(function () {
  const {num, fill, el, chart, legend, LANG} = window.VIZ, ST = window.ST, T = ST.t, $ = id => document.getElementById(id);
  const S1 = 'var(--s1)', S2 = 'var(--s2)';
  const store = (area, key, val) => {        // private mode or a full storage must not stop the page
    try { if (val === undefined) return JSON.parse(area.getItem(key)); if (val === null) area.removeItem(key); else area.setItem(key, JSON.stringify(val)); } catch (e) { /* not kept */ }
    return null;
  };

  // ── Month ──
  ['stMonth', 'stYear'].forEach(id => $(id).addEventListener('change', () => { location.href = `/charges/statement?year=${$('stYear').value}&month=${$('stMonth').value}`; }));

  // ── Statistics ──
  const M = ST.monthly || [], all = ST.all || [];
  const at = m => new Date(+m.label.slice(3), +m.label.slice(0, 2) - 1, 1);
  const short = M.map(m => at(m).toLocaleDateString(LANG, {month: 'short'}).replace('.', '').slice(0, 3)), long = M.map(m => at(m).toLocaleDateString(LANG, {month: 'long', year: 'numeric'}));
  function charts() {
    const base = {labels: short, long, labelWidth: 26, height: 200};
    const two = (id, a, b, unit, digits, second) => chart($(id), {...base, unit, digits, series: [{name: T.home, color: S1, bar: true, values: a}, {name: second, color: S2, bar: true, values: b}]});
    two('stCons', M.map(m => m.cons_100), all.map(m => m.cons_100_ext), 'kWh', 1, T.total);
    two('stCost', M.map(m => m.cost_100), all.map(m => m.cost_100_ext), '€', 2, T.total);
    two('stKwh', M.map(m => m.kwh), M.map(m => m.kwh_ext), 'kWh', 0, T.ext);
    chart($('stKm'), {...base, unit: 'km', digits: 0, series: [{name: T.km, color: S1, bar: true, values: M.map(m => m.driven)}]});
  }
  function table() {
    const cell = (v, d) => el('td', {text: num(v, d)});
    $('stTable').replaceChildren(
      el('thead', {}, el('tr', {}, ...[T.month, 'km', T.kwhHome, T.kwhExt, T.consHome, T.consAll, T.costHome, T.costAll].map(h => el('th', {text: h})))),
      el('tbody', {}, ...M.map((m, i) => el('tr', {}, el('td', {text: m.label}), cell(m.driven, 0), cell(m.kwh, 1), cell(m.kwh_ext, 1), cell(m.cons_100, 1), cell(all[i].cons_100_ext, 1), cell(m.cost_100, 2), cell(all[i].cost_100_ext, 2))).reverse()));
  }
  if (M.length) {
    legend($('stLegend'), [[S1, T.home, true], [S2, `${T.total} / ${T.ext}`, true]]);
    charts(); table();
    // Why a month has no value of its own for driving on electricity from home
    const gaps = M.filter((m, i) => m.cons_100 == null && all[i].cons_100_ext != null).map(m => m.label);
    if (gaps.length) { $('stGaps').textContent = fill(T.gaps, gaps.join(', ')); $('stGaps').hidden = false; }
    let width = innerWidth;
    addEventListener('resize', () => { if (innerWidth !== width) { width = innerWidth; charts(); } });
  } else $('stStats').hidden = true;

  // ── Method and bill ──
  async function post(url, data) {
    try {
      const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
      if (r.ok) return true;
      toast((await r.json().catch(() => ({}))).error || T.error, 'error');
    } catch (e) { toast(T.error, 'error'); }
    return false;
  }
  // One method for the whole calendar year (BMF letter, Rn. 30): ask first.
  document.querySelectorAll('[data-method]').forEach(b => b.addEventListener('click', async () => {
    if (b.dataset.method === ST.method || !await confirmModal(T.confirm)) return;
    if (await post('/api/charge/billing-method', {year: ST.year, method: b.dataset.method})) location.reload();
  }));
  if ($('stBillForm')) $('stBillForm').addEventListener('submit', async e => {
    e.preventDefault();
    const v = id => $(id).value;
    if (await post('/api/charge/electricity-bill', {ym: `${ST.year}-${ST.month}`, amount: v('billAmount'), kwh: v('billKwh'), fees: v('billFees'), ref: v('billRef')})) location.reload();
  });

  // ── What goes into the PDF: remembered on this device ──
  const boxes = [...document.querySelectorAll('#stParts input')], PARTS = 'idmate-statement-parts', kept = store(localStorage, PARTS) || {};
  function parts() {
    const infos = boxes.find(b => b.name === 'infos').checked;
    document.querySelector('[data-text=invoice_data_info]').hidden = !infos;
    fit();
  }
  boxes.forEach(b => {
    if (typeof kept[b.name] === 'boolean') b.checked = kept[b.name];
    b.addEventListener('change', () => { kept[b.name] = b.checked; store(localStorage, PARTS, kept); pdfReset($('printBtn')); parts(); });
  });

  // ── Texts. Unsaved changes go into the PDF as well and last until the window is closed. ──
  const areas = [...document.querySelectorAll('#stTexts textarea')], DRAFT = 'idmate-statement-texts', saved = {};
  const value = a => a.value.replace(/\r/g, '').replace(/\s+$/, '');
  const changed = () => areas.filter(a => value(a) !== saved[a.id]);
  function fit() { areas.forEach(a => { a.style.height = 'auto'; if (a.scrollHeight) a.style.height = a.scrollHeight + 2 + 'px'; }); }
  function dirty() {
    const c = changed(), on = c.length > 0;
    [$('stSave'), $('stDiscard'), $('stDirty')].forEach(e => { if (e) e.hidden = !on; });
    $('stClean').hidden = on;
    store(sessionStorage, DRAFT, on ? Object.fromEntries(c.map(a => [a.id, value(a)])) : null);
  }
  const draft = store(sessionStorage, DRAFT) || {};
  areas.forEach(a => {
    saved[a.id] = value(a);
    if (typeof draft[a.id] === 'string') a.value = draft[a.id];
    a.addEventListener('input', () => { pdfReset($('printBtn')); fit(); dirty(); });
  });
  document.querySelectorAll('[data-var]').forEach(b => b.addEventListener('click', () => {
    const a = $(b.dataset.for);
    a.focus(); a.setRangeText(b.dataset.var, a.selectionStart, a.selectionEnd, 'end'); a.dispatchEvent(new Event('input'));
  }));
  $('stDiscard').addEventListener('click', () => { areas.forEach(a => { a.value = saved[a.id]; }); pdfReset($('printBtn')); fit(); dirty(); });
  if ($('stSave')) $('stSave').addEventListener('click', async () => {
    const c = changed(), data = Object.fromEntries(c.map(a => [a.id, value(a).replace(/\n/g, '<br>')]));
    if (!await post('/api/settings', data)) return;
    c.forEach(a => { saved[a.id] = data[a.id].replace(/<br>/g, '\n'); });
    dirty(); toast(T.saved, 'success');
  });
  parts(); dirty();
  addEventListener('resize', fit);

  // ── PDF ──
  function load() {
    const q = new URLSearchParams({year: ST.year, month: ST.month});
    boxes.forEach(b => q.set(b.name, b.checked ? '1' : '0'));
    const f = document.createElement('iframe');
    return new Promise((ok, fail) => {
      f.tabIndex = -1;
      f.onload = () => { const d = f.contentDocument; if (d && d.getElementById('printRoot')) ok(f); else fail(new Error(T.error)); };
      f.onerror = () => fail(new Error(T.error));
      f.src = '/charges/print?' + q;
      $('stDoc').replaceChildren(f);
    });
  }
  async function make() {
    try {
      const f = await load(), w = f.contentWindow;
      changed().forEach(a => {
        const e = w.document.getElementById(a.id);
        if (e) e.innerText = ST.filled.includes(a.id) ? Object.entries(ST.variables).reduce((s, [k, v]) => s.replaceAll(k, v), value(a)) : value(a);
      });
      return await w.pdfFromElement(w.document.getElementById('printRoot'));
    } finally { $('stDoc').replaceChildren(); }
  }
  $('printBtn').addEventListener('click', () => printOrShare(make, ST.file.replace(/[\\/:*?"<>|]+/g, '_'), $('printBtn')));
})();
