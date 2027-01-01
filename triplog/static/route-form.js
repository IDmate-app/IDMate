/* The route planner's form (templates/route.html, L-017, L-018, L-036): start, stops and destination, the
   battery levels, the favourite charging networks, what the route avoids and how it is driven.
   Hands static/route.js what to plan with (window.RoutePage). */
(function () {
  'use strict';
  const D = JSON.parse(document.getElementById('routeData').textContent);
  const T = D.t, S = Object.assign(D.prefs, { off: [] });       // favourites are switched off for one trip only
  const $ = id => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const post = (url, body) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const VIA_MAX = 8;
  const page = window.RoutePage = { D, T, $, el, post, from: null, to: null, via: [] };

  // ── Places: own ones first when typing (L-018): Mate's from the tablet, then IDmate's ──
  const mate = (D.mate && D.mate.places) || [];
  const own = mate.map(p => ({ name: p.name, detail: [p.address, T.from_tablet].filter(Boolean).join(' · '), lat: p.lat, lon: p.lon,
    hay: (p.name + ' ' + (p.address || '')).toLowerCase() })).concat((D.places || []).map(p => ({ name: p.name, detail: 'IDmate',
    lat: p.lat, lon: p.lon, hay: String(p.name).toLowerCase() })));
  const ownMatches = q => { q = q.toLowerCase(); return own.filter(p => p.hay.includes(q)).slice(0, 5); };

  /** A field that offers places while typing; [set] gets the one chosen, null while it is changed. */
  page.pick = function (input, box, set) {
    let timer = null, asked = 0;
    function list(items) {
      box.replaceChildren(...items.map(it => {
        const d = el('div', null, it.name);
        d.appendChild(el('small', null, it.detail || ''));
        d.addEventListener('click', () => { asked++; input.value = it.name; set(it); box.style.display = 'none'; });
        return d;
      }));
      box.style.display = items.length ? 'block' : 'none';
    }
    input.addEventListener('input', () => {
      set(null);
      clearTimeout(timer);
      const q = input.value.trim(), mine = q.length >= 2 ? ownMatches(q) : [], n = ++asked;
      list(mine);
      if (q.length < 3) return;
      timer = setTimeout(async () => {
        const r = await fetch('/api/route/search?q=' + encodeURIComponent(q)).then(x => x.json()).catch(() => ({ items: [] }));
        if (n === asked) list(mine.concat(r.items || []));
      }, 400);
    });
    document.addEventListener('click', e => { if (!box.contains(e.target) && e.target !== input) box.style.display = 'none'; });
  };
  page.setFrom = p => { page.from = p; $('fromInput').value = p ? p.name : ''; };
  page.setTo = p => { page.to = p; $('toInput').value = p ? p.name : ''; };
  page.pick($('fromInput'), $('fromSuggest'), p => { page.from = p; });
  page.pick($('toInput'), $('toSuggest'), p => { page.to = p; });
  $('swapBtn').addEventListener('click', () => {
    const car = D.car ? { name: T.from_car, lat: D.car[0], lon: D.car[1] } : null, a = page.from || car;
    page.setFrom(page.to); page.setTo(a);
    page.via.reverse(); drawVia();
  });

  // The driver's own stops (N-006): each a field of its own, in the order driven
  function drawVia() {
    $('viaRows').replaceChildren(...page.via.map((v, i) => {
      const f = el('div', 'field'), line = el('div', 'with-btn'), pick = el('div', 'pick'), input = el('input'), box = el('div', 'suggest'), x = el('button', 'icon-btn', '×');
      f.appendChild(el('label', null, T.via.replace('{n}', i + 1)));
      input.type = 'text'; input.autocomplete = 'off'; input.placeholder = T.search_hint; input.value = v.place ? v.place.name : v.text || '';
      input.setAttribute('aria-label', T.via.replace('{n}', i + 1));
      input.addEventListener('input', () => { v.text = input.value; });
      x.type = 'button'; x.title = T.via_remove; x.setAttribute('aria-label', T.via_remove);
      x.addEventListener('click', () => { page.via.splice(page.via.indexOf(v), 1); drawVia(); });
      page.pick(input, box, p => { v.place = p; });
      pick.append(input, box); line.append(pick, x); f.append(line);
      return f;
    }));
    $('viaAdd').hidden = page.via.length >= VIA_MAX;
  }
  page.addVia = function (place) {
    if (page.via.length >= VIA_MAX) return;
    page.via.push({ place: place || null }); drawVia();
    if (!place) { const all = $('viaRows').querySelectorAll('input'); all[all.length - 1].focus(); }
  };
  $('viaAdd').addEventListener('click', () => page.addVia());

  // ── Chips: one of several values, with a field for any other ──
  function oneOf(box, values, get, set, label) {
    const draw = () => box.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.v) === String(get())));
    box.prepend(...values.map(v => {
      const b = el('button', 'opt', label(v)); b.type = 'button'; b.dataset.v = v;
      b.addEventListener('click', () => { set(v); draw(); });
      return b;
    }));
    draw();
    return draw;
  }
  let timer = null;
  function changed() {
    clearTimeout(timer);
    timer = setTimeout(() => post('/api/route/prefs', { ...S, off: [] }).catch(() => {}), 500);
    summary();
  }
  /** A level in percent: chips for the usual ones, the field for any other. */
  function level(key, values) {
    const box = $(key + 'Opts'), input = box.querySelector('input');
    const fill = () => { input.value = values.includes(S[key]) ? '' : S[key]; input.classList.toggle('on', !values.includes(S[key])); };
    const draw = oneOf(box, values, () => S[key], v => { S[key] = v; fill(); changed(); }, v => v + ' %');
    input.addEventListener('input', () => {
      const v = Math.round(+input.value);
      if (input.value === '' || !(v >= +input.min && v <= +input.max)) return;
      S[key] = v; input.classList.toggle('on', !values.includes(v)); draw(); changed();
    });
    input.addEventListener('blur', () => { fill(); draw(); });
    fill();
  }
  level('at_destination', [5, 10, 15, 20, 30]);
  level('charge_up_to', [70, 80, 90, 100]);
  level('at_charger', [5, 10, 15, 20]);

  // The level at the start: the car's of now, or another
  const soc = $('socInput'), socNow = $('socNow');
  function socMode(now) { socNow && socNow.setAttribute('aria-pressed', now); soc.classList.toggle('on', !now && soc.value !== ''); }
  if (socNow) socNow.addEventListener('click', () => { soc.value = ''; socMode(true); });
  soc.addEventListener('input', () => socMode(soc.value === ''));
  socMode(true);
  page.soc = () => (soc.value === '' ? null : Math.min(100, Math.max(1, +soc.value)));

  // The start: now, or later
  const when = $('departAt'), pad = n => String(n).padStart(2, '0');
  const local = d => d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  let later = false;
  oneOf($('departOpts'), ['now', 'later'], () => (later ? 'later' : 'now'), v => {
    later = v === 'later'; when.hidden = !later;
    when.min = local(new Date());
    if (later && !when.value) { const d = new Date(Date.now() + 3600e3); d.setMinutes(0); d.setHours(d.getHours() + 1); when.value = local(d); }
  }, v => T['depart_' + v]);
  page.depart = () => { const s = later && when.value ? new Date(when.value).getTime() / 1000 : NaN; return s > Date.now() / 1000 + 60 ? s : null; };

  // ── Charging networks: favourites with a star, for this trip switched on and off ──
  const nets = D.networks;
  function drawFavs() {
    const box = $('favs');
    box.replaceChildren(...nets.filter(n => S.favorites.includes(n.id)).map(n => {
      const b = el('button', 'opt', n.name), on = !S.off.includes(n.id); b.type = 'button';
      b.setAttribute('aria-pressed', on && S.stations !== 'all');
      b.addEventListener('click', () => { S.off = on ? S.off.concat(n.id) : S.off.filter(x => x !== n.id); drawFavs(); });
      b.disabled = S.stations === 'all';
      return b;
    }));
    const some = S.favorites.length > 0, using = S.favorites.some(x => !S.off.includes(x));
    $('favHint').textContent = !some ? T.fav_none : S.stations === 'all' ? T.fav_all_hint : !using ? T.fav_off_hint : S.stations === 'only' ? T.fav_only_hint : '';
    $('favHint').hidden = !$('favHint').textContent;
    $('stationOpts').hidden = !some;
    if (page.onFavs) page.onFavs();
  }
  oneOf($('stationOpts'), ['only', 'prefer', 'all'], () => S.stations, v => { S.stations = v; drawFavs(); changed(); }, v => T['stations_' + v]);
  let onWay = [];                              // the networks by the route planned, with their stations
  function favRow(n, note, title) {
    const l = el('label', 'fav-row'), c = el('input'), star = el('span', 'star', '★'), text = el('span', 'fav-name', n.name);
    c.type = 'checkbox'; c.checked = S.favorites.includes(n.id);
    c.addEventListener('change', () => {
      S.favorites = nets.filter(x => (x.id === n.id ? c.checked : S.favorites.includes(x.id))).map(x => x.id);
      S.off = S.off.filter(x => x !== n.id);
      drawFavs(); changed();
    });
    l.append(c, star, text);
    if (note) { const u = el('small', null, note); u.title = title; l.appendChild(u); }
    return l;
  }
  /** The list in groups, each network once: by the route planned, charged at before, Danish, the others. */
  function drawList() {
    const left = nets.slice(), take = f => left.filter(f).map(n => left.splice(left.indexOf(n), 1)[0]);
    const way = onWay.map(w => ({ w, n: take(n => n.id === w.id)[0] })).filter(x => x.n);
    const used = n => (n.used ? [n.used + '×', T.fav_used.replace('{n}', n.used)] : []);
    const groups = [[T.fav_on_way, way.map(x => favRow(x.n, String(x.w.stations), T.fav_stations.replace('{n}', x.w.stations)))],
      [T.fav_charged, take(n => n.used).map(n => favRow(n, ...used(n)))], [T.fav_danish, take(n => n.danish).map(n => favRow(n))],
      [T.fav_more, left.map(n => favRow(n))]];
    $('favList').replaceChildren(...groups.filter(g => g[1].length).flatMap(g => [el('div', 'fav-head', g[0])].concat(g[1])));
    $('favSum').textContent = way.length ? T.fav_way_sum.replace('{n}', way.length) : '';
  }
  page.setOnWay = function (list) { if (JSON.stringify(list || []) !== JSON.stringify(onWay)) { onWay = list || []; drawList(); } };
  drawList();
  page.isFav = network => S.favorites.includes(network);
  if (!S.favorites.length) $('favBox').open = true;
  drawFavs();

  // ── The road and how it is driven ──
  const avoid = $('avoidOpts');
  ['motorways', 'tolls', 'ferries', 'borders'].forEach(k => {
    const b = el('button', 'opt', T['avoid_' + k]); b.type = 'button';
    const draw = () => b.setAttribute('aria-pressed', S.avoid.includes(k));
    b.addEventListener('click', () => { S.avoid = S.avoid.includes(k) ? S.avoid.filter(x => x !== k) : S.avoid.concat(k); draw(); changed(); });
    draw(); avoid.appendChild(b);
  });
  const styleHint = () => { $('styleHint').textContent = S.kmh ? T.style_kmh_hint.replace('{kmh}', S.kmh) : T['style_' + S.style + '_hint']; };
  const drawStyle = oneOf($('styleOpts'), ['efficient', 'optimal', 'fast'], () => (S.kmh ? '' : S.style),
    v => { S.style = v; S.kmh = null; $('kmhSel').value = ''; styleHint(); changed(); }, v => T['style_' + v]);
  $('kmhSel').value = S.kmh || '';
  $('kmhSel').addEventListener('change', e => { S.kmh = +e.target.value || null; drawStyle(); styleHint(); changed(); });
  styleHint();
  [['min_kw', 'minKw'], ['min_minutes', 'minMinutes']].forEach(([key, id]) => {
    const s = $(id);
    if (![...s.options].some(o => +o.value === S[key])) s.add(new Option(S[key], S[key]));
    s.value = S[key];
    s.addEventListener('change', () => { S[key] = +s.value; changed(); });
  });
  [['speed', 'optSpeed'], ['weather', 'optWeather'], ['heights', 'optHeights']].forEach(([key, id]) => {
    $(id).checked = S[key];
    $(id).addEventListener('change', e => { S[key] = e.target.checked; changed(); });
  });
  // what is set below the fold, said on it
  function summary() {
    const more = [S.kmh ? S.kmh + ' km/h' : T['style_' + S.style], T.up_to_short.replace('{pct}', S.charge_up_to), T.from_kw.replace('{kw}', S.min_kw)];
    if (S.avoid.length) more.push(T.avoid_short.replace('{what}', S.avoid.map(k => T['avoid_' + k]).join(', ')));
    $('moreSum').textContent = more.join(' · ');
  }
  summary();

  /** What to plan with; null (and [page.missing] says what) where something is missing. */
  page.request = function () {
    page.missing = null;
    if (!page.to || (!page.from && ($('fromInput').value.trim() || !D.car))) page.missing = T.err_places;
    else if (page.via.some(v => !v.place && (v.text || '').trim())) page.missing = T.err_via;
    else if (page.soc() == null && D.soc == null) page.missing = T.err_soc;
    if (page.missing) return null;
    return { from: page.from, to: page.to, via: page.via.filter(v => v.place).map(v => v.place), soc: page.soc(), depart: page.depart(), settings: S };
  };
})();
