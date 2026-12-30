/* Vehicle comparison (/compare): draws what /api/compare says. Names come from
 * the database and only ever go in as text. */
(function () {
  const T = window.CMP_T, $ = id => document.getElementById(id), LANG = document.documentElement.lang || 'de';
  const KEYS = ['a', 'b'], NS = 'http://www.w3.org/2000/svg';
  let D = null, kind = 'cons', seq = 0;

  const num = (x, d = 1) => x == null ? '–' : x.toLocaleString(LANG, {minimumFractionDigits: d, maximumFractionDigits: d}).replace('-', '−');
  const signed = (x, d = 1) => { const r = +x.toFixed(d) || 0; return (r > 0 ? '+' : '') + num(r, d); };
  const fill = (s, ...v) => s.replace(/\{(\d)\}/g, (_, i) => v[i]).replace(/ %/g, '\u00a0%');
  function el(tag, props, ...kids) {
    const e = document.createElement(tag);
    Object.entries(props || {}).forEach(([k, v]) => { if (k === 'text') e.textContent = v; else if (k === 'style') Object.assign(e.style, v); else e.setAttribute(k, v); });
    e.append(...kids.filter(k => k != null));
    return e;
  }
  function svg(tag, attrs, text) {
    const e = document.createElementNS(NS, tag);
    Object.entries(attrs).forEach(([k, v]) => { if (k === 'style') Object.assign(e.style, v); else e.setAttribute(k, v); });
    if (text != null) e.textContent = text;
    return e;
  }
  const color = k => `var(--car-${k})`;
  const key = (k, line) => el('i', {class: 'cp-key' + (k === 'b' ? ' b' : '') + (line ? ' line' : '')});
  const cell = (k, v, t) => { const s = D[k].sheet; return s ? s[D.speeds.indexOf(v)][D.temps.indexOf(t)] : null; };
  const reach = (k, cons) => D[k].capacity && cons ? D[k].capacity / cons * 100 : null;
  const shown = (k, cons) => kind === 'cons' ? cons : reach(k, cons);
  const unit = () => kind === 'cons' ? 'kWh/100 km' : 'km';
  const digits = () => kind === 'cons' ? 1 : 0;

  /* ── The verdict ── */
  function hero() {
    const box = $('cpHero'), f = D.fair;
    box.replaceChildren();
    if (!f) {
      box.append(el('h2', {text: T.none}), el('p', {text: T.none_d}));
    } else {
      const bLess = f.pct < 0, less = p => bLess ? -p : (1 - 1 / (1 + p / 100)) * 100;
      const names = bLess ? [D.b.name, D.a.name] : [D.a.name, D.b.name];
      const same = Math.abs(f.pct) < 2 || (f.low != null && f.low < 0 && f.high > 0);
      box.append(el('h2', {text: fill(same ? T.same : T.less, names[0], num(less(f.pct), 0), names[1])}));
      const bars = el('div', {class: 'cp-bars'}), top = Math.max(f.a, f.b);
      KEYS.forEach(k => bars.append(el('span', {text: D[k].name}), el('div', {class: 'cp-track'},
        el('div', {class: 'cp-fill ' + k, style: {width: `calc((100% - 9.5rem) * ${f[k] / top})`}}),
        el('b', {text: num(f[k]) + ' '}, el('span', {class: 'cp-unit', text: 'kWh/100 km'})))));
      box.append(bars);
      const span = f.low == null ? [null, null] : [less(f.low), less(f.high)].sort((x, y) => x - y);
      box.append(el('p', {text: fill(T.basis, num(f.n, 0), f.v[0], f.v[1], num(span[0]), num(span[1]))}));
      const m = D.measured;
      if (!m) box.append(el('p', {text: T.direct_none}));
      else box.append(el('p', {class: m.agree ? '' : 'warn', text: fill(m.agree ? T.direct_ok : T.direct_bad, num(Math.abs(m.diff)), num(Math.abs(m.model)))}));
      if (!D.a.usable || !D.b.usable) box.append(el('p', {class: 'warn', text: T.warn}));
    }
    const wait = D.a.no_temp + D.b.no_temp;
    if (wait) box.append(el('p', {class: 'warn', text: fill(T.temp_wait, num(wait, 0))}));
  }

  /* ── Line chart: one point per step of the model, dashed where the car hardly drove ── */
  function chart(box, xs, get, dots, xlab) {
    const W = Math.max(300, box.clientWidth), H = Math.round(Math.min(320, Math.max(230, W * 0.6)));
    const L = 40, R = 14, TOP = 10, B = 40;
    const rows = KEYS.filter(k => D[k].sheet).map(k => ({k, pts: xs.map(x => { const c = get(k, x); return {x, y: shown(k, c[0]), known: c[1]}; })})).filter(r => r.pts[0].y != null);
    const old = box.querySelector('svg'); if (old) old.remove();
    if (!rows.length) return;
    const cloud = $('cpDots').checked && kind === 'cons' ? dots : [];
    const all = rows.flatMap(r => r.pts.map(p => p.y));
    let lo = Math.min(...all), hi = Math.max(...all);
    if (cloud.length) { const s = cloud.map(d => d.y).sort((x, y) => x - y); lo = Math.min(lo, s[Math.floor(s.length * 0.02)]); hi = Math.max(hi, s[Math.floor(s.length * 0.98)]); }
    const raw = (hi - lo) / 4 || 1, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    const x0 = xs[0], x1 = xs[xs.length - 1];
    const X = x => L + (x - x0) / (x1 - x0) * (W - L - R), Y = y => TOP + (hi - y) / (hi - lo) * (H - TOP - B);
    const s = svg('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', tabindex: 0, 'aria-label': `${unit()}, ${xlab}`});
    for (let y = lo; y <= hi + step / 2; y += step) {
      s.append(svg('line', {x1: L, x2: W - R, y1: Y(y), y2: Y(y), style: {stroke: 'var(--border-soft)'}}), svg('text', {x: L - 7, y: Y(y) + 4, 'text-anchor': 'end'}, num(y, step < 1 ? 1 : 0)));
    }
    const every = xs.length > 12 ? 4 : 2;
    xs.forEach((x, i) => { if (i % every === 0) s.append(svg('text', {x: X(x), y: H - B + 16, 'text-anchor': 'middle'}, num(x, 0))); });
    s.append(svg('text', {x: L + (W - L - R) / 2, y: H - 4, 'text-anchor': 'middle'}, xlab));
    cloud.forEach(d => { if (d.y >= lo && d.y <= hi && d.x >= x0 && d.x <= x1) s.append(svg('circle', {cx: X(d.x), cy: Y(d.y), r: 2.5, style: {fill: color(d.k), opacity: 0.32}})); });
    rows.forEach(r => {
      for (let i = 1; i < r.pts.length; i++) {
        const p = r.pts[i - 1], q = r.pts[i], ok = p.known && q.known;
        s.append(svg('line', {x1: X(p.x), y1: Y(p.y), x2: X(q.x), y2: Y(q.y), 'stroke-linecap': ok ? 'round' : 'butt', 'stroke-dasharray': ok ? 'none' : '4 5', style: {stroke: color(r.k), strokeWidth: ok ? 2.5 : 1.8, opacity: ok ? 1 : 0.75}}));
      }
    });
    const cross = svg('g', {visibility: 'hidden'}), hair = svg('line', {y1: TOP, y2: H - B, style: {stroke: 'var(--text-3)'}});
    cross.append(hair);
    const marks = rows.map(r => { const c = svg('circle', {r: 4.5, style: {fill: color(r.k), stroke: 'var(--bg-card)', strokeWidth: 2}}); cross.append(c); return c; });
    s.append(cross); box.prepend(s);
    let tip = box.querySelector('.cp-tip'); if (!tip) { tip = el('div', {class: 'cp-tip', hidden: ''}); box.append(tip); }
    tip.hidden = true;
    let at = Math.floor(xs.length / 2);
    function show(i) {
      at = Math.max(0, Math.min(xs.length - 1, i));
      const px = X(xs[at]);
      hair.setAttribute('x1', px); hair.setAttribute('x2', px); cross.setAttribute('visibility', 'visible');
      rows.forEach((r, n) => { marks[n].setAttribute('cx', px); marks[n].setAttribute('cy', Y(r.pts[at].y)); });
      tip.replaceChildren(el('span', {text: `${num(xs[at], 0)} ${xs === D.speeds ? 'km/h' : '°C'}`}),
        ...rows.map(r => el('div', {}, key(r.k, true), el('b', {text: (r.pts[at].known ? '' : '≈ ') + num(r.pts[at].y, digits()) + ' ' + unit()}), el('span', {text: D[r.k].name}))));
      tip.hidden = false;
      const scale = box.clientWidth / W, w = tip.offsetWidth, left = px * scale;
      tip.style.left = Math.max(0, Math.min(box.clientWidth - w, left + 12 + w > box.clientWidth ? left - 12 - w : left + 12)) + 'px';
    }
    function hide() { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; }
    s.addEventListener('pointermove', e => { const b = s.getBoundingClientRect(), x = (e.clientX - b.left) / b.width * W; show(Math.round((x - L) / (W - L - R) * (xs.length - 1))); });
    s.addEventListener('pointerdown', e => { const b = s.getBoundingClientRect(), x = (e.clientX - b.left) / b.width * W; show(Math.round((x - L) / (W - L - R) * (xs.length - 1))); });
    s.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
    s.addEventListener('blur', hide);
    s.addEventListener('focus', () => { if (s.matches(':focus-visible')) show(at); });
    s.addEventListener('keydown', e => { const d = {ArrowLeft: -1, ArrowRight: 1}[e.key]; if (d) { e.preventDefault(); show(at + d); } });
  }

  function charts() {
    const t = +$('cpT').value, v = +$('cpV').value;
    $('cpTv').textContent = num(t, 0) + ' °C'; $('cpVv').textContent = v + ' km/h';
    $('cpH1').textContent = `${kind === 'cons' ? T.cons : T.range} (${kind === 'cons' ? unit() : T.y_range}): ${fill(T.by_speed, num(t, 0))}`;
    $('cpH2').textContent = `${kind === 'cons' ? T.cons : T.range} (${kind === 'cons' ? unit() : T.y_range}): ${fill(T.by_temp, v)}`;
    $('cpDotsL').hidden = kind !== 'cons';
    const near = (f, x) => KEYS.flatMap(k => D[k].dots.filter(f).map(d => ({k, x: d[x], y: d[1]})));
    chart($('cpP1'), D.speeds, (k, x) => cell(k, x, t), near(d => d[2] != null && Math.abs(d[2] - t) <= 4, 0), T.x_speed);
    chart($('cpP2'), D.temps, (k, x) => cell(k, v, x), near(d => d[2] != null && Math.abs(d[0] - v) <= 10, 2), T.x_temp);
  }

  /* ── Tables ── */
  function row(label, vals, tag = 'td') {
    return el('tr', {}, el(tag, {text: label}), ...vals.map(v => typeof v === 'object' && v ? el(tag, {class: v.dim ? 'dim' : '', text: v.text}) : el(tag, {text: v})));
  }
  const plain = row;
  const head = first => row(first, KEYS.map(k => D[k].name), 'th');
  function facts() {
    const at = (v, t, f) => KEYS.map(k => { const c = cell(k, v, t); if (!c) return '–'; const x = f(k, c[0]); return {text: (c[1] ? '' : '≈ ') + x, dim: !c[1]}; });
    const kwh = (k, x) => num(x), km = (k, x) => { const r = reach(k, x); return r ? num(r, 0) : '–'; };
    const row = (label, vals, u) => { const r = plain(label, vals); if (u) r.firstChild.append(' ', el('small', {text: u})); return r; };
    const rows = [[50, 20], [100, 20], [100, 0]].map(([v, t]) => row(fill(T.at, v, t), at(v, t, kwh), 'kWh/100 km'));
    rows.push(row(T.winter, KEYS.map(k => { const c = cell(k, 80, 0), w = cell(k, 80, 20); return c ? signed((c[0] / w[0] - 1) * 100, 0) + '\u00a0%' : '–'; })));
    [[80, 20], [100, 0]].forEach(([v, t]) => rows.push(row(fill(T.full, v, t), at(v, t, km), 'km')));
    rows.push(row(T.cap, KEYS.map(k => D[k].capacity ? num(D[k].capacity) : '–'), 'kWh'));
    rows.push(row(T.meter, KEYS.map(k => D[k].real.cons_batt ? num(D[k].real.cons_batt) : '–'), 'kWh/100 km'));
    rows.push(row(T.grid, KEYS.map(k => D[k].real.cons_grid ? num(D[k].real.cons_grid) : '–'), 'kWh/100 km'));
    $('cpFacts').replaceChildren(head(''), ...rows);
  }
  function table() {
    const temps = [0, 10, 20];
    const hd = row('km/h', temps.flatMap(t => KEYS.map(k => `${D[k].name}, ${t} °C`)), 'th');
    $('cpTable').replaceChildren(hd, ...D.speeds.filter(v => v % 10 === 0).map(v => row(v, temps.flatMap(t => KEYS.map(k => { const c = cell(k, v, t); return c ? {text: (c[1] ? '' : '≈ ') + num(c[0]), dim: !c[1]} : '–'; })))));
  }

  /* ── Are the models any good ── */
  const ICON = {ok: ['var(--success)', 'M3 8.5l3.2 3.2L13 5'], bad: ['var(--warn)', 'M8 3v6.5M8 12.6v.2'], none: ['var(--text-3)', 'M4 8h8']};
  function icon(ok) {
    const [c, d] = ICON[ok == null ? 'none' : ok ? 'ok' : 'bad'], s = svg('svg', {viewBox: '0 0 16 16', 'aria-hidden': 'true'});
    s.append(svg('path', {d, fill: 'none', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', style: {stroke: c}}));
    return s;
  }
  function says(c) {
    if (c.key === 'model') return fill(T.c_model, c.n, c.need);
    if (c.key === 'trips') return fill(T.c_trips, num(c.n, 0), num(c.km, 0));
    if (c.key === 'temp') return T.c_temp;
    if (c.key === 'bias') return c.value == null ? T.c_bias_none : fill(T.c_bias, signed(c.value), c.from, c.to);
    if (c.key === 'mae') return fill(T.c_mae, num(c.value));
    return c.metered == null ? T.c_meter_none : fill(T.c_meter, num(c.value), num(c.metered), signed(c.off, 0));
  }
  function checks() {
    $('cpCheck').replaceChildren(...KEYS.map(k => {
      const s = D[k], card = el('section', {class: 'cp-card'});
      card.append(el('div', {class: 'cp-head'}, key(k), el('h3', {text: s.name}), el('span', {class: 'cp-badge ' + (s.usable ? 'ok' : 'bad'), text: s.usable ? T.check_ok : T.check_bad})));
      card.append(el('ul', {class: 'cp-chk'}, ...s.checks.map(c => el('li', {}, icon(c.ok), el('span', {text: says(c)})))));
      if (s.model) {
        const tb = el('table', {class: 'cp-tbl'}, row(T.band, [T.trips, T.measured, 'Δ'], 'th'));
        s.bands.forEach(b => tb.append(row(`${b.from}–${b.to}`, [num(b.n, 0), num(b.measured), b.bias == null ? '–' : signed(b.bias)])));
        card.append(el('div', {class: 'cp-scroll', style: {marginTop: '0.6rem'}}, tb));
      }
      return card;
    }));
  }

  function draw() {
    hero();
    document.querySelectorAll('.cp-legend').forEach(l => l.replaceChildren(...KEYS.map(k => el('span', {}, key(k, true), D[k].name))));
    charts(); facts(); checks(); table();
  }
  async function load() {
    const a = $('cpA').value, b = $('cpB').value, p = $('cpPeriod').value, me = ++seq;
    history.replaceState(null, '', `/compare?a=${a}&b=${b}&period=${p}`);
    $('cpBody').classList.add('wait'); $('cpState').hidden = false; $('cpState').textContent = T.loading;
    try {
      const r = await fetch(`/api/compare?a=${a}&b=${b}&period=${p}`);
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const d = await r.json();
      if (me !== seq) return;
      D = d; $('cpBody').hidden = false; $('cpState').hidden = true; $('cpBody').classList.remove('wait');
      draw();
    } catch (e) { if (me === seq) { $('cpState').textContent = `${T.error} (${e.message})`; $('cpBody').hidden = true; } }
  }
  // the same car on both sides: the other side takes the one that was here
  function pick(changed, other, before) { if (changed.value === other.value) other.value = before.value; load(); }

  const q = new URLSearchParams(location.search), A = $('cpA'), B = $('cpB');
  const ids = [...A.options].map(o => o.value), was = {};
  A.value = ids.includes(q.get('a')) ? q.get('a') : ids[0];
  B.value = ids.includes(q.get('b')) && q.get('b') !== A.value ? q.get('b') : ids.find(i => i !== A.value);
  if (q.get('period') === 'year') $('cpPeriod').value = 'year';
  const keep = () => { was.a = A.value; was.b = B.value; };
  keep();
  A.addEventListener('change', () => { pick(A, B, {value: was.a}); keep(); });
  B.addEventListener('change', () => { pick(B, A, {value: was.b}); keep(); });
  $('cpPeriod').addEventListener('change', load);
  ['cpT', 'cpV'].forEach(i => $(i).addEventListener('input', () => D && charts()));
  $('cpDots').addEventListener('change', () => D && charts());
  [['cpCons', 'cons'], ['cpRange', 'range']].forEach(([i, k]) => $(i).addEventListener('click', () => {
    kind = k; $('cpCons').setAttribute('aria-pressed', k === 'cons'); $('cpRange').setAttribute('aria-pressed', k === 'range'); if (D) charts();
  }));
  let width = innerWidth;
  addEventListener('resize', () => { if (D && innerWidth !== width) { width = innerWidth; charts(); } });
  load();
})();
