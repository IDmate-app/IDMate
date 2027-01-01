/* Small SVG charts without a library: bars (also below zero) and lines with
 * gaps, crosshair and tooltip. Text only ever goes in as text. */
window.VIZ = (function () {
  const NS = 'http://www.w3.org/2000/svg', LANG = document.documentElement.lang || 'de';
  const num = (x, d = 1) => x == null ? '–' : (+x.toFixed(d) || 0).toLocaleString(LANG, {minimumFractionDigits: d, maximumFractionDigits: d}).replace('-', '−');
  const signed = (x, d = 1) => x == null ? '–' : ((+x.toFixed(d) || 0) > 0 ? '+' : '') + num(x, d);
  const fill = (s, ...v) => s.replace(/\{(\d)\}/g, (_, i) => v[i]).replace(/ ([%€])/g, '\u00a0$1');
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
  const key = (color, bar) => el('i', {class: 'vz-key' + (bar ? ' bar' : ''), style: {background: color}});

  /* o: {labels, long, series: [{name, color, values, dash, bar}], digits, unit, zero, height, max}
   * Series with bar: true are drawn as bars (color2 below zero), several of them side by side; all others as lines. */
  function chart(box, o) {
    const W = Math.max(280, box.clientWidth), H = o.height || 230, L = 42, R = 10, TOP = 16, B = 24, n = o.labels.length;
    box.replaceChildren();
    const vals = o.series.flatMap(s => s.values).filter(v => v != null);
    if (!vals.length || !n) { box.append(el('p', {class: 'pw-note', text: '–'})); return; }
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (o.zero || o.series.some(s => s.bar)) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
    if (hi === lo) hi = lo + 1;
    const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    if (o.max != null) hi = Math.min(hi, o.max);
    const slot = (W - L - R) / n, X = i => L + slot * (i + 0.5), Y = v => TOP + (hi - v) / (hi - lo) * (H - TOP - B);
    const s = svg('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', tabindex: 0, 'aria-label': o.series.map(x => x.name).join(', ') + (o.unit ? ' (' + o.unit + ')' : '')});
    for (let v = lo; v <= hi + step / 2; v += step) s.append(svg('line', {x1: L, x2: W - R, y1: Y(v), y2: Y(v), style: {stroke: Math.abs(v) < step / 1e6 ? 'var(--border)' : 'var(--border-soft)'}}), svg('text', {x: L - 6, y: Y(v) + 4, 'text-anchor': 'end'}, num(v, step < 1 ? 1 : 0)));
    const every = Math.ceil(n / Math.max(1, Math.floor((W - L - R) / (o.labelWidth || 34))));
    o.labels.forEach((t, i) => { if (i % every === 0) s.append(svg('text', {x: X(i), y: H - 6, 'text-anchor': 'middle'}, t)); });
    const hover = svg('rect', {y: TOP, height: H - TOP - B, width: slot, visibility: 'hidden', style: {fill: 'var(--text-1)', opacity: 0.07}});
    s.append(hover);
    const bars = o.series.filter(r => r.bar), gap = bars.length > 1 ? 2 : 0;
    o.series.forEach(r => {
      if (r.bar) {
        const w = Math.min(28, Math.max(3, (slot - 4) / bars.length - gap)), off = (bars.indexOf(r) - (bars.length - 1) / 2) * (w + gap);
        r.values.forEach((v, i) => {
          if (!v) return;
          const y0 = Y(0), y = Y(v), h = Math.max(1, Math.abs(y - y0)), q = Math.min(4, h, w / 2), x = X(i) + off - w / 2, up = v > 0 ? 1 : -1;
          s.append(svg('path', {d: `M${x} ${y0}V${y + up * q}Q${x} ${y} ${x + q} ${y}H${x + w - q}Q${x + w} ${y} ${x + w} ${y + up * q}V${y0}Z`, style: {fill: v < 0 && r.color2 ? r.color2 : r.color}}));
          if (r.label && slot > 30) s.append(svg('text', {x: X(i), y: v > 0 ? y - 5 : y + 13, 'text-anchor': 'middle', style: {fill: 'var(--text-1)'}}, signed(v, 0)));
        });
        return;
      }
      let run = [];
      const flush = () => {
        if (run.length > 1) s.append(svg('polyline', {points: run.map(([i, v]) => `${X(i)},${Y(v)}`).join(' '), fill: 'none', 'stroke-linejoin': 'round', 'stroke-linecap': 'round', 'stroke-dasharray': r.dash ? '4 5' : 'none', style: {stroke: r.color, strokeWidth: r.dash ? 1.8 : 2.4}}));
        else if (run.length) s.append(svg('circle', {cx: X(run[0][0]), cy: Y(run[0][1]), r: 3.5, style: {fill: r.color}}));
        run = [];
      };
      r.values.forEach((v, i) => { if (v == null) flush(); else run.push([i, v]); });
      flush();
    });
    box.append(s);
    const tip = el('div', {class: 'vz-tip', hidden: ''}); box.append(tip);
    let at = n - 1;
    function show(i) {
      at = Math.max(0, Math.min(n - 1, i));
      hover.setAttribute('x', L + slot * at); hover.setAttribute('visibility', 'visible');
      tip.replaceChildren(el('span', {text: (o.long || o.labels)[at]}), ...o.series.map(r => el('div', {}, key(r.bar && r.values[at] < 0 && r.color2 ? r.color2 : r.color, r.bar),
        el('b', {text: num(r.values[at], o.digits == null ? 1 : o.digits) + (o.unit ? '\u00a0' + o.unit : '')}), el('span', {text: r.name}))));
      tip.hidden = false;
      const x = X(at) * box.clientWidth / W, w = tip.offsetWidth;
      tip.style.left = Math.max(0, x + 14 + w > box.clientWidth ? x - 14 - w : x + 14) + 'px';
    }
    const hide = () => { hover.setAttribute('visibility', 'hidden'); tip.hidden = true; };
    const find = e => { const b = s.getBoundingClientRect(); show(Math.floor(((e.clientX - b.left) / b.width * W - L) / slot)); };
    s.addEventListener('pointermove', find); s.addEventListener('pointerdown', find);
    s.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') hide(); });
    s.addEventListener('blur', hide);
    s.addEventListener('focus', () => { if (s.matches(':focus-visible')) show(at); });
    s.addEventListener('keydown', e => { const d = {ArrowLeft: -1, ArrowRight: 1}[e.key]; if (d) { e.preventDefault(); show(at + d); } });
  }
  const legend = (box, items) => box.replaceChildren(...items.map(([c, t, bar]) => el('span', {}, key(c, bar), t)));
  return {num, signed, fill, el, svg, key, chart, legend, LANG};
})();
