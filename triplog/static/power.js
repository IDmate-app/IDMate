/* Electricity at home (/power): draws what /api/power says. The other flat rate
 * is worked out here, it only changes the flat side. */
(function () {
  const {num, signed, fill, el, chart, legend, LANG} = window.VIZ, T = window.PW_T, $ = id => document.getElementById(id);
  const S1 = 'var(--s1)', S2 = 'var(--s2)', GREY = 'var(--text-3)';
  let D = null, seq = 0;

  const eur = (x, d = 2) => x == null ? '–' : num(x, d) + '\u00a0€';
  const month = (ym, long) => new Date(+ym.slice(0, 4), +ym.slice(5) - 1, 1).toLocaleDateString(LANG, long ? {month: 'long', year: 'numeric'} : {month: 'short'}).replace('.', '');
  const when = iso => new Date(iso).toLocaleString(LANG, {day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit'});
  const weekday = (i, long) => new Date(2024, 0, 1 + i).toLocaleDateString(LANG, {weekday: long ? 'long' : 'short'});
  function other() { const v = parseFloat($('pwRate').value.replace(',', '.')); return v > 0 && v < 200 ? v / 100 : null; }
  const flat = x => x.kwh_priced ? (other() ? x.kwh_priced * other() : x.flat) : null;
  const gain = x => x.kwh_priced ? flat(x) - x.real : null;
  const oneFlat = c => c.real == null ? null : other() ? c.kwh * other() : c.flat;

  function hero() {
    const box = $('pwHero'), t = D.total, g = gain(t), m = D.missing;
    box.replaceChildren();
    if (g == null) box.append(el('h2', {text: T.none}));
    else {
      box.append(el('h2', {text: fill(g >= 0 ? T.plus : T.minus, num(Math.abs(g), 0))}));
      const ct = x => num(x / t.kwh_priced * 100) + ' ct/kWh';
      const row = (name, v, c, cls) => el('tr', {class: cls || ''}, el('td', {text: name}), el('td', {text: v}), el('td', {text: c}));
      box.append(el('table', {class: 'pw-sum'},
        row(T.r_flat, eur(flat(t)), ct(flat(t))),
        row(T.r_energy, '−\u00a0' + eur(t.energy), ct(t.energy)),
        row(m.fee && m.meter ? T.r_fixed_none : m.meter ? T.r_fixed_fee : m.fee ? T.r_fixed_meter : T.r_fixed, '−\u00a0' + eur(t.fixed), ct(t.fixed)),
        row(g >= 0 ? T.r_gain : T.r_loss, signed(g, 2) + '\u00a0€', signed(g / t.kwh_priced * 100) + ' ct/kWh', 'sum')));
      box.append(el('p', {class: 'pw-note', text: fill(T.basis, num(t.kwh_priced, 0), t.n - t.left_out)
        + (t.average != null ? ' ' + fill(T.average, num(t.average, 0), num(flat(t) - t.average, 0)) : '')}));
      if (t.left_out) box.append(el('p', {class: 'pw-note', text: fill(T.left_out, t.left_out)}));
    }
    [[m.tibber, T.m_tibber], [!m.tibber && m.fee, T.m_fee], [!m.tibber && m.meter, T.m_meter], [m.grid, T.m_grid]].forEach(([on, text]) => { if (on) box.append(el('p', {class: 'pw-warn', text})); });
  }

  function tiles() {
    const t = D.total, out = [];
    const tile = (v, unit, text) => out.push(el('div', {class: 'pw-tile'}, el('b', {text: v + ' '}, el('small', {text: unit})), el('span', {text})));
    if (D.timing) {
      tile(signed(D.timing.saved, 0), '€', T.t_saved);
      tile(num(D.timing.cheap, 0), '%', T.t_cheap);
    }
    if (t.ren != null) {
      tile(num(t.ren, 0), '%', fill(T.t_ren, num(D.green.grid, 0)));
      if (D.green.house != null) tile(num(D.green.house, 0), '%', T.t_ren_house);
    }
    if (t.co2_g != null) tile(num(t.co2_g, 0), 'g CO₂/kWh', fill(T.t_co2, num(t.co2_kg, 0)));
    if (D.house && D.house.kwh) tile(num(t.kwh / D.house.kwh * 100, 0), '%', fill(T.t_share, num(D.house.kwh, 0)));
    if (D.house && D.house.cheapest) {
      tile(num(D.house.cheapest.ct), 'ct', fill(T.t_min, when(D.house.cheapest.at), D.house.below_zero));
      tile(num(D.house.dearest.ct), 'ct', fill(T.t_max, when(D.house.dearest.at)));
    }
    const b = D.best;
    if (b.price) tile(num(b.price.low.value), 'ct/kWh', fill(T.t_best, when(b.price.low.start), num(b.price.low.kwh, 0)));
    if (b.ren) tile(num(b.ren.high.value, 0), '%', fill(T.t_greenest, when(b.ren.high.start), num(b.ren.high.kwh, 0)));
    $('pwTiles').replaceChildren(...out);
  }

  function charts() {
    const M = D.months, span = M.length > 12, labels = M.map(m => month(m.ym) + (span ? ' ' + m.ym.slice(2, 4) : '')), long = M.map(m => month(m.ym, true));
    const base = {labels, long, labelWidth: span ? 48 : 34};
    legend($('pwL1'), [[S1, T.l_plus, true], [S2, T.l_minus, true]]);
    chart($('pwP1'), {...base, unit: '€', digits: 2, series: [{name: T.l_gain, color: S1, color2: S2, bar: true, label: true, values: M.map(gain)}]});
    const f = M.map(m => m.kwh_priced ? flat(m) / m.kwh_priced * 100 : null);
    legend($('pwL2'), [[S1, T.l_charge], [S2, T.l_house], [GREY, T.l_flat]]);
    chart($('pwP2'), {...base, unit: 'ct', series: [
      {name: T.l_charge, color: S1, values: M.map(m => m.ct)},
      {name: T.l_house, color: S2, values: M.map(m => m.house_ct == null ? null : m.house_ct + (m.fee_ct || 0) + (m.meter_ct || 0))},
      {name: T.l_flat, color: GREY, dash: true, values: f}]});
    $('pwGreen').hidden = $('pwDayGreen').hidden = D.missing.grid;
    if (!D.missing.grid) {
      legend($('pwL3'), [[S1, T.l_ren], [GREY, T.l_grid]]);
      chart($('pwP3'), {...base, unit: '%', digits: 0, zero: true, max: 100, series: [{name: T.l_ren, color: S1, values: M.map(m => m.ren)}, {name: T.l_grid, color: GREY, dash: true, values: M.map(m => m.grid_ren)}]});
    }
    const hl = D.day.map(d => d.h), hlong = D.day.map(d => `${d.h}–${d.h + 1} ${T.oclock}`), hours = {labels: hl, long: hlong, labelWidth: 24, height: 170};
    chart($('pwP4'), {...hours, unit: 'kWh', digits: 0, series: [{name: T.charged, color: S1, bar: true, values: D.day.map(d => d.kwh)}]});
    chart($('pwP5'), {...hours, unit: 'ct', series: [{name: T.price, color: S1, values: D.day.map(d => d.price)}]});
    if (!D.missing.grid) chart($('pwP6'), {...hours, unit: '%', digits: 0, series: [{name: T.renewable, color: S1, values: D.day.map(d => d.ren)}]});
  }

  function heat() {
    const top = Math.max(1, ...D.week.flat()), tb = $('pwHeat'), out = $('pwCell');
    tb.replaceChildren(el('tr', {}, el('th', {}), ...Array.from({length: 24}, (_, h) => el('th', {text: h % 3 ? '' : h}))),
      ...D.week.map((row, i) => el('tr', {}, el('th', {text: weekday(i).replace('.', '')}), ...row.map((v, h) => {
        const say = `${weekday(i, true)}, ${h}–${h + 1} ${T.oclock}: ${num(v, 0)} kWh`;
        const td = el('td', {tabindex: v ? 0 : -1, 'aria-label': say, style: v ? {background: `color-mix(in srgb, var(--s1) ${Math.round(12 + 88 * Math.sqrt(v / top))}%, var(--bg-card))`} : {}});
        ['pointerenter', 'focus', 'click'].forEach(e => td.addEventListener(e, () => { out.textContent = say; }));
        return td;
      }))));
  }

  function table(id, head, rows) {
    $(id).replaceChildren(el('tr', {}, ...head.map(h => el('th', {text: h}))), ...rows.map(r => el('tr', {}, ...r.map(c =>
      c instanceof Node ? el('td', {}, c) : typeof c === 'object' && c ? el('td', {class: c.v < 0 ? 'minus' : '', text: c.text}) : el('td', {text: c})))));
  }
  const plus = v => ({v, text: signed(v, 2)});
  function tables() {
    const pct = v => v == null ? '–' : num(v, 0) + '\u00a0%';
    table('pwMonths', [T.c_month, 'kWh', T.c_flat, T.c_energy, T.c_fixed, T.c_gain, T.c_avg, 'ct/kWh', T.c_house, T.c_mean, T.c_below, ...(D.missing.grid ? [] : [T.c_ren, T.c_grid])],
      [...D.months].reverse().map(m => [month(m.ym, true), num(m.kwh, 0), num(flat(m), 2), m.n ? num(m.energy, 2) : '–', m.n ? num(m.fixed, 2) : '–', plus(gain(m)), num(m.average, 2), num(m.ct), num(m.house_ct), num(m.mean_ct), pct(m.below),
        ...(D.missing.grid ? [] : [pct(m.ren), pct(m.grid_ren)])]));
    table('pwCharges', [T.c_start, ...($('pwCar').value ? [] : [T.c_car]), 'kWh', 'ct/kWh', T.c_flat, T.c_real, T.c_gain, ...(D.missing.grid ? [] : [T.c_ren, 'g CO₂/kWh'])],
      D.charges.map(c => [el('a', {href: '/charges/' + c.id, text: when(c.start) + (c.estimated ? ' *' : '')}), ...($('pwCar').value ? [] : [c.car]), num(c.kwh), num(c.ct), num(oneFlat(c), 2), num(c.real, 2), plus(c.real == null ? null : oneFlat(c) - c.real),
        ...(D.missing.grid ? [] : [pct(c.ren), num(c.co2, 0)])]));
  }

  function draw() { hero(); tiles(); charts(); heat(); tables(); }
  async function load() {
    const me = ++seq, st = $('pwState');
    $('pwBody').classList.add('wait'); st.hidden = false; st.textContent = T.loading;
    try {
      const r = await fetch(`/api/power?vehicle=${$('pwCar').value}&year=${$('pwYear').value}`);
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const d = await r.json();
      if (me !== seq) return;
      D = d; $('pwBody').hidden = false; st.hidden = true; $('pwBody').classList.remove('wait');
      draw();
    } catch (e) { if (me === seq) { st.textContent = `${T.error} (${e.message})`; $('pwBody').hidden = true; } }
  }
  $('pwCar').addEventListener('change', load); $('pwYear').addEventListener('change', load);
  $('pwRate').addEventListener('input', () => { if (D) { hero(); charts(); tables(); } });
  let width = innerWidth;
  addEventListener('resize', () => { if (D && innerWidth !== width) { width = innerWidth; charts(); } });
  load();
})();
