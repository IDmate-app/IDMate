/* The route planner's map and result (templates/route.html, L-017, L-018, L-036): up to three routes to
   choose from as Mate Navi shows them, each with its charging stops, other chargers for a stop, the chosen
   one sent to the car. The form beside it is static/route-form.js (window.RoutePage). */
(function () {
  'use strict';
  const page = window.RoutePage, { D, T, $, el, post } = page;
  const CAR = D.car, MATE = D.mate;
  const accent = getComputedStyle(document.body).getPropertyValue('--accent').trim() || '#2ec4b6';
  const map = L.map('routeMap', { zoomControl: true, attributionControl: false });
  IDmateMap.baseLayer(D.tiles, { maxZoom: 17 }).addTo(map);
  if (CAR) map.setView(CAR, 9); else map.setView([51.2, 10.4], 6);
  const mateLayer = L.layerGroup().addTo(map);       // Mate's places (L-018)
  const layer = L.layerGroup().addTo(map);
  const otherLayer = L.layerGroup().addTo(map);      // the other chargers for a stop, while they are offered
  // the stations by the route above its line, the stops planned above them
  map.createPane('stations').style.zIndex = 410;
  map.createPane('stops').style.zIndex = 420;
  const stationLayer = L.layerGroup().addTo(map);
  const pinLayer = L.layerGroup().addTo(map);        // the point chosen on the map or in a list

  // ── Points on the map: go there, by way of it, start from there ──
  function offer(p) {
    const d = el('div'); d.appendChild(el('b', null, p.name));
    if (p.detail) d.appendChild(el('div', 'pop-detail', p.detail));
    const b = el('div', 'pop-btns');
    const add = (cls, text, on) => { const x = el('button', cls, text); x.type = 'button'; x.addEventListener('click', () => { map.closePopup(); on(); }); b.appendChild(x); };
    add('btn', T.go_here, () => { page.setTo(p); showPoint(p); plan(); });
    add('btn ghost', T.as_via, () => { page.addVia(p); outdated(); });
    add('btn ghost', T.as_start, () => { page.setFrom(p); outdated(); });
    d.appendChild(b);
    return d;
  }
  function showPoint(p, open) {
    pinLayer.clearLayers();
    const m = L.circleMarker([p.lat, p.lon], { radius: 9, color: '#fff', weight: 2, fillColor: '#e05050', fillOpacity: 1 }).addTo(pinLayer);
    m.bindPopup(() => offer(p));
    if (!map.getBounds().pad(-0.1).contains([p.lat, p.lon])) map.setView([p.lat, p.lon], Math.max(map.getZoom(), 12));
    if (open) m.openPopup();
  }
  const placeOf = p => ({ name: p.name, detail: p.address || '', lat: p.lat, lon: p.lon });
  const choose = p => { page.setTo(p); showPoint(p); outdated(); };

  document.querySelectorAll('#placeChips .chip').forEach(c => c.addEventListener('click', () =>
    choose({ name: c.textContent, lat: +c.dataset.lat, lon: +c.dataset.lon })));

  // Mate's places (L-018): home, then the lists as Mate has them; a list opens its places
  if (MATE && MATE.places && MATE.places.length) {
    const cats = $('mateCats'), box = $('matePlaces');
    const chip = (text, cls, on) => { const c = el('button', 'chip' + (cls ? ' ' + cls : ''), text); c.type = 'button'; c.addEventListener('click', on); return c; };
    const home = MATE.places.find(p => p.home);
    if (home) cats.appendChild(chip(T.mate_home, 'mark', () => choose(placeOf(home))));
    let open = null;
    MATE.categories.forEach(c => {
      const k = chip(c.name, '', () => {
        box.replaceChildren();
        cats.querySelectorAll('.chip').forEach(x => x.classList.remove('on'));
        if (open === c.id) { open = null; return; }
        open = c.id; k.classList.add('on');
        MATE.places.filter(p => p.category === c.id).slice(0, 40)
          .forEach(p => box.appendChild(chip(p.name, p.pinned ? 'mark' : '', () => choose(placeOf(p)))));
      });
      cats.appendChild(k);
    });
    if (MATE.updated_at) $('mateLabel').title = T.mate_from.replace('{at}', new Date(MATE.updated_at).toLocaleString());
    MATE.places.forEach(p => L.circleMarker([p.lat, p.lon], { radius: p.home ? 7 : 5, color: '#fff', weight: 1.5, fillColor: '#8e6cf0', fillOpacity: 0.9 })
      .bindTooltip(el('span', null, p.name)).bindPopup(() => offer(placeOf(p))).addTo(mateLayer));
  }

  // Search on the map itself
  const Search = L.Control.extend({ options: { position: 'topright' }, onAdd() {
    const d = L.DomUtil.create('div', 'field map-search');
    const i = el('input'); i.type = 'text'; i.id = 'mapSearch'; i.autocomplete = 'off'; i.placeholder = T.map_search; i.setAttribute('aria-label', T.map_search);
    const s = el('div', 'suggest'); s.id = 'mapSuggest';
    d.append(i, s);
    L.DomEvent.disableClickPropagation(d); L.DomEvent.disableScrollPropagation(d);
    return d;
  } });
  new Search().addTo(map);
  page.pick($('mapSearch'), $('mapSuggest'), it => { if (it) showPoint(it, true); });

  // Pressed long (right-click on a PC): "I want to go there now" - destination there, planned at once
  map.on('contextmenu', async e => {
    const p = { name: T.pin, lat: +e.latlng.lat.toFixed(6), lon: +e.latlng.lng.toFixed(6) };
    page.setTo(p); showPoint(p);
    const name = await Promise.race([
      fetch('/api/route/reverse?lat=' + p.lat + '&lon=' + p.lon).then(x => x.json()).then(j => j.name || '').catch(() => ''),
      new Promise(r => setTimeout(() => r(''), 3000))]);
    if (page.to !== p) return;                 // another destination was chosen meanwhile
    if (name) { p.name = name; $('toInput').value = name; }
    plan();
  });

  // ── The plan: the routes to choose from ({choices, ways: [{plan, take, skip, failed, busy}]}) ──
  let trip = null, chosen = 0, touched = false, asked = '';
  const startMs = () => (trip.request.depart ? Date.parse(trip.request.depart) : trip.at);
  function clock(s) {
    const d = new Date(startMs() + s * 1000), t = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return d.toDateString() === new Date().toDateString() ? t : d.toLocaleDateString([], { weekday: 'short' }) + ' ' + t;
  }
  const dur = m => { m = Math.round(m); return m >= 60 ? Math.floor(m / 60) + ' h ' + String(m % 60).padStart(2, '0') : m + ' min'; };
  const pct = p => (p == null ? '–' : Math.round(p) + '\u00a0%');
  const stopsText = n => (n === 0 ? T.stops_none : n === 1 ? T.stops_one : T.stops_many.replace('{n}', n));
  const nameOf = c => (c.roles.length ? c.roles.map(r => T['role_' + r]).join(' · ') : trip.choices.length > 1 ? T.role_alt : T.route);

  function drawMap(fit) {
    layer.clearLayers(); pinLayer.clearLayers(); otherLayer.clearLayers();
    const way = trip.ways[chosen];
    const lineOf = i => (trip.ways[i].plan ? trip.ways[i].plan.route.points : trip.choices[i].line);
    trip.choices.forEach((c, i) => {
      if (i === chosen || c.idle) return;
      L.polyline(lineOf(i), { color: '#fff', weight: 8, opacity: 0.5 }).addTo(layer);
      L.polyline(lineOf(i), { color: '#7d8796', weight: 5, opacity: 0.9 }).addTo(layer);
      L.polyline(lineOf(i), { weight: 22, opacity: 0 }).bindTooltip(el('span', null, nameOf(c)), { sticky: true })
        .on('click', () => select(i)).addTo(layer);
    });
    const pts = lineOf(chosen);
    L.polyline(pts, { color: accent, weight: 6, opacity: 0.95 }).addTo(layer);
    const dot = (at, r, fill, text) => { const m = L.circleMarker(at, { pane: 'stops', radius: r, color: '#fff', weight: 2, fillColor: fill, fillOpacity: 1 }).addTo(layer); if (text) m.bindTooltip(el('span', null, text)); };
    dot(pts[0], 7, '#2ec4b6');
    dot(pts[pts.length - 1], 8, '#e05050');
    (trip.request.via || []).forEach(v => dot([v.lat, v.lon], 7, '#8e6cf0', v.name));
    ((way.plan && way.plan.stops) || []).forEach(s => dot([s.lat, s.lon], 8, '#f5b301', (s.name || s.operator || '') + ' · ' + s.kw + ' kW'));
    if (fit) map.fitBounds(L.latLngBounds(trip.choices.flatMap((c, i) => lineOf(i))), { padding: [30, 30] });
    drawStations();
  }

  /** The stations by the chosen route (L-038): small grey dots, the favourites' yellow. One touched offers to charge
      there. Seen from far off only those right by the route, and smaller. */
  const nearness = () => (map.getZoom() < 9 ? 0 : map.getZoom() < 12 ? 1 : 2);
  let drawnAt = null;
  function drawStations() {
    stationLayer.clearLayers();
    const way = trip && trip.ways[chosen], near = drawnAt = nearness();
    if (!way || !way.plan) return;
    const planned = way.plan.stops || [];
    (way.plan.stations || []).forEach(s => {
      if (near === 0 && s.off_m > 3000) return;
      if (planned.some(x => Math.abs(x.lat - s.lat) < 1e-5 && Math.abs(x.lon - s.lon) < 1e-5)) return;
      const fav = s.network && page.isFav(s.network);
      const at = [s.lat, s.lon], radius = [2.5, 3.5, 5][near] + (fav ? 1.5 : 0);
      // a white edge, to be told from the grey lines of the other routes
      L.circleMarker(at, { pane: 'stations', interactive: false, radius, color: '#fff', weight: 1.5, fillColor: fav ? '#f5b301' : '#6b7482', fillOpacity: 1,
        className: fav ? 'station fav' : 'station' }).addTo(stationLayer);
      // what is touched: unseen and larger; its window opens clear of the search field and the zoom buttons
      L.circleMarker(at, { pane: 'stations', radius: 11, stroke: false, fillOpacity: 0 })
        .bindPopup(() => offerStation(s), { autoPanPaddingTopLeft: [64, 64], autoPanPaddingBottomRight: [12, 12] }).addTo(stationLayer);
    });
  }
  function offerStation(s) {
    const d = el('div'), b = el('div', 'pop-btns'), go = el('button', 'btn', T.charge_here); go.type = 'button';
    d.append(el('b', null, s.name || '?'), el('div', 'pop-detail', s.kw + ' kW · ' + T.points.replace('{n}', s.points)));
    go.addEventListener('click', () => {
      const way = trip.ways[chosen];
      map.closePopup();
      if (way.busy) return;
      const at = { lat: s.lat, lon: s.lon }, other = x => x.lat !== s.lat || x.lon !== s.lon;
      change(way.take.filter(other).concat(at), way.skip.filter(other));
    });
    b.appendChild(go); d.appendChild(b);
    return d;
  }
  map.on('zoomend', () => { if (trip && drawnAt !== nearness()) drawStations(); });
  page.onFavs = () => { if (trip) drawStations(); };

  /** The best first, as Mate shows them: with the charging stops planned it may be another than before. */
  function order() {
    const has = r => trip.choices.findIndex(c => c.roles.includes(r)), all = trip.choices.map((c, i) => i).filter(i => i === chosen || !trip.choices[i].idle);
    const first = Math.max(0, has('best') >= 0 ? has('best') : has('fastest'));
    return [first].concat(all.filter(i => i !== first));
  }
  function drawWays() {
    $('ways').replaceChildren(...order().map(i => {
      const c = trip.choices[i], w = trip.ways[i], b = el('button', 'way'); b.type = 'button';
      b.setAttribute('aria-pressed', i === chosen);
      b.appendChild(el('span', 'way-name', nameOf(c)));
      const line = el('span', 'way-main'); line.append(el('b', null, dur(w.plan ? w.plan.trip_min : c.min)), el('span', null, Math.round(w.plan ? w.plan.route.distance_m / 1000 : c.km) + ' km'));
      b.appendChild(line);
      if (w.failed || !w.plan || w.busy) b.appendChild(el('small', null, w.failed ? T.way_failed : T.way_planning));
      else b.append(el('small', null, stopsText(w.plan.stops.length)), el('small', null, T.way_arrive.replace('{pct}', pct(w.plan.arrive_pct))));
      b.addEventListener('click', () => select(i));
      return b;
    }));
  }

  /** The others for a stop, as buttons below it, and leaving it out. */
  function otherChargers(s) {
    const d = el('details', 'others'); d.appendChild(el('summary', null, T.other_charger));
    const at = x => ({ lat: x.lat, lon: x.lon }), same = a => b => a.lat === b.lat && a.lon === b.lon;
    const way = trip.ways[chosen], others = s.others || [];
    d.addEventListener('toggle', () => {
      otherLayer.clearLayers();
      if (d.open) others.forEach((o, i) => L.marker([o.lat, o.lon], { icon: L.divIcon({ className: 'other-pin', html: String(i + 1), iconSize: [22, 22] }) })
        .bindTooltip(el('span', null, (o.name || o.operator || '') + ' · ' + o.kw + ' kW')).addTo(otherLayer));
    });
    others.forEach((o, i) => {
      const b = el('button', 'other'); b.type = 'button';
      b.append(el('span', null, (i + 1) + '\u00a0\u00a0' + (o.name || o.operator || '?')), el('small', null, [o.kw + ' kW', o.points ? T.points.replace('{n}', o.points) : '',
        Math.abs(o.shift_m) >= 1000 ? (o.shift_m > 0 ? T.later_km : T.earlier_km).replace('{km}', Math.round(Math.abs(o.shift_m) / 1000)) : ''].filter(Boolean).join(' · ')));
      b.addEventListener('click', () => change(way.take.filter(x => !same(s)(x)).concat(at(o)), way.skip.filter(x => !same(o)(x)).concat(at(s))));
      d.appendChild(b);
    });
    if (!s.own) {
      const b = el('button', 'other', T.skip_charger); b.type = 'button';
      b.addEventListener('click', () => change(way.take.filter(x => !same(s)(x)), way.skip.concat(at(s))));
      d.appendChild(b);
    }
    return d.children.length > 1 ? d : null;
  }

  function drawPlan() {
    const way = trip.ways[chosen], d = way.plan, busy = way.busy || (!d && !way.failed);
    $('wayBusy').hidden = !busy;
    $('planBody').hidden = !d;
    $('planBody').classList.toggle('busy', busy);
    $('sendBtn').disabled = !d || busy;
    if (!d) return;
    page.setOnWay(d.networks);
    $('sumKm').textContent = Math.round(d.route.distance_m / 1000) + ' km';
    $('sumTime').textContent = dur(d.trip_min || 0);
    $('sumArrive').textContent = pct(d.arrive_pct);
    $('sumDrive').textContent = d.charge_min > 0 ? T.sum_parts.replace('{drive}', dur(d.drive_min)).replace('{charge}', dur(Math.max(1, d.charge_min))) : '';
    const want = trip.request.rules.at_destination, short = d.arrive_pct != null && d.arrive_pct < want - 0.5;
    $('shortBox').textContent = d.short_pct > 0.5 ? T.short_reach : short ? T.short_arrive.replace('{pct}', pct(d.arrive_pct)).replace('{want}', pct(want)) : '';
    $('shortBox').hidden = !$('shortBox').textContent;

    const sp = d.speed, stops = d.stops || [];
    $('adviceBox').hidden = !(sp && sp.kmh && sp.kmh.length);
    if (sp && sp.kmh && sp.kmh.length) {
      const seq = sp.kmh.filter((v, i) => i === 0 || sp.kmh[i - 1] !== v), f = sp.faster;
      $('adviceSign').textContent = sp.kmh[0];
      $('adviceText').textContent = (sp.chosen ? T.advice_own : T.advice).replace('{kmh}', seq.join(' → '));
      const more = f ? f.stops - stops.length : 0, min = f ? Math.round(f.trip_min - d.trip_min) : 0;
      $('adviceFaster').textContent = f ? T.faster.replace('{kmh}', f.kmh).replace('{min}', (min >= 0 ? '+' : '') + min)
        .replace('{stops}', more ? ', ' + (more > 0 ? '+' : '') + more + ' ' + T.stops_word : '') : '';
    }

    const row = (dot, name, detail, time) => {
      const li = el('li'), b = el('div');
      b.append(el('div', 'name', name), el('div', 'detail', detail));
      li.append(el('span', 'dot' + dot), b, el('div', 'time', clock(time)));
      return li;
    };
    const names = trip.request.via || [], via = (d.via || []).map((v, i) => ({ ...v, name: (names[i] || {}).name || T.via.replace('{n}', i + 1) }));
    let prev = 0;
    const leg = (m, kmh) => { const t = T.leg.replace('{km}', Math.round((m - prev) / 1000)) + (kmh ? ' · ' + T.advised.replace('{kmh}', kmh) : ''); prev = m; return el('div', 'leg', t); };
    const rows = stops.map((s, i) => {
      const own = via.find(v => v.stop === i);
      const li = row(' charge', (s.name || s.operator || '?') + ' · ' + s.kw + ' kW', T.arrive_short + ' ' + pct(s.arrive_pct) + ' → ' + T.leave_short + ' ' +
        pct(s.leave_pct) + ' · ' + T.charge_min.replace('{min}', Math.max(1, Math.round(s.charge_min))), s.eta_s || 0);
      const b = li.children[1];
      if (own) b.insertBefore(el('div', 'detail', own.name), b.children[1]);
      if (s.outside) b.appendChild(el('div', 'detail warn', T.not_favorite));
      const o = otherChargers(s); if (o) b.appendChild(o);
      return { m: s.at_m, li, kmh: s.leg_kmh };
    }).concat(via.filter(v => v.stop == null).map(v => ({ m: v.at_m, li: row(' via', v.name, pct(v.pct), v.eta_s || 0) })))
      .sort((a, b) => a.m - b.m);
    const list = $('planList');
    list.replaceChildren(row('', (trip.request.from && trip.request.from.name) || T.from_car, pct(trip.request.soc), 0));
    rows.forEach(r => { r.li.appendChild(leg(r.m, r.kmh)); list.appendChild(r.li); });
    const end = row(' end', (trip.request.to && trip.request.to.name) || T.to, pct(d.arrive_pct), (d.trip_min || 0) * 60);
    end.appendChild(leg(d.route.distance_m, sp && sp.kmh && sp.kmh.length ? sp.kmh[sp.kmh.length - 1] : null));
    list.appendChild(end);
    $('resetStops').hidden = !(way.take.length || way.skip.length);
    $('planNotes').textContent = (d.notes || []).join(' · ');
  }
  const draw = fit => { drawWays(); drawPlan(); drawMap(fit); };
  function select(i) { chosen = i; touched = true; draw(false); }

  /** Route [n] with its charging stops from the server, with the chargers chosen and left out. */
  async function load(n, take, skip) {
    const t = trip, w = t.ways[n];
    w.busy = true;
    try {
      const r = await post('/api/route/plan/' + t.id + '/way/' + n, { take, skip });
      if (t !== trip) return;
      if (r.status === 410) { toast(T.gone, 'error'); return; }
      if (!r.ok) throw new Error(r.status);
      const d = await r.json();
      Object.assign(w, { plan: d.plan, take, skip, failed: false });
      d.choices.forEach((c, i) => Object.assign(t.choices[i], c));
    } catch (e) {
      if (t !== trip) return;
      if (w.plan) toast(T.err_plan, 'error'); else w.failed = true;
    } finally {
      w.busy = false;
      if (t === trip) {
        if (!touched) chosen = order()[0];       // the best stays chosen until the driver chooses
        draw(false);
      }
    }
  }
  function change(take, skip) { touched = true; const p = load(chosen, take, skip); draw(false); return p; }
  $('resetStops').addEventListener('click', () => change([], []));

  // What is shown no longer fits what is set: said, until planned anew
  const key = () => JSON.stringify(page.request());
  function outdated() { if (trip) $('oldHint').hidden = key() === asked; }
  ['input', 'change', 'click'].forEach(ev => $('formCard').addEventListener(ev, () => setTimeout(outdated, 0)));

  const fail = text => { $('planErr').textContent = text; $('planErr').hidden = false; };
  async function plan() {
    $('planErr').hidden = true;
    const body = page.request(), btn = $('planBtn');
    if (!body) { fail(page.missing); return; }
    if (btn.disabled) return;
    const sent = key();
    btn.disabled = true; btn.textContent = T.planning;
    try {
      const r = await post('/api/route/plan', body), d = await r.json();
      if (!r.ok) { fail(d.error === 'no_soc' ? T.err_soc : d.error === 'no_places' ? T.err_places : T.err_plan); return; }
      asked = sent; chosen = 0; touched = false;
      trip = { id: d.id, request: d.request, choices: d.choices, at: Date.now(), ways: d.choices.map((c, i) => ({ plan: i ? null : d.plan, take: [], skip: [] })) };
      $('resultCard').hidden = false;
      outdated(); draw(true);
      (matchMedia('(max-width:860px)').matches ? $('routeMap') : $('resultCard')).scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (e) { fail(T.err_plan); return; } finally { btn.disabled = false; btn.textContent = T.plan; }
    // the other routes one after another: the map server has a few threads for everybody
    const t = trip;
    for (let i = 1; i < t.ways.length && t === trip; i++) if (!t.ways[i].plan && !t.ways[i].busy) await load(i, [], []);
  }
  $('planBtn').addEventListener('click', plan);
  $('editBtn').addEventListener('click', () => $('formCard').scrollIntoView({ behavior: 'smooth', block: 'start' }));

  $('sendBtn').addEventListener('click', async () => {
    const r = await post('/api/route/send', { id: trip.id, way: chosen }).catch(() => null);
    if (r && r.ok) toast(T.sent, 'success'); else toast(r && r.status === 410 ? T.gone : T.err_send, 'error');
  });
})();
