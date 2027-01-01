/* The document of the charging statement (/charges/print): its charts, and what
 * pdfFromElement (idmate.js) needs to put it on A4 pages. The editor calls it. */
(function () {
  const LANG = document.documentElement.lang === 'en' ? 'en' : 'de';
  const DARK = '#12b08c', LIGHT = '#8fe9d1', PALE = '#def9f2', INK = '#0E1B2C', MUTED = '#5b6878', GRID = '#e2efeb', FONT = "'Inter Print',Arial,sans-serif";

  // ── Charts ──
  // One value above each bar: with stacked bars the sum, without the parts flagged
  // `aside` (the saving up to the home level). A month without a value gets an "X" at the
  // baseline: an empty slot or a 0 would claim a measurement that does not exist.
  const values = digits => ({
    id: 'values',
    afterDatasetsDraw(c) {
      const {ctx} = c, {x, y} = c.scales, sets = c.data.datasets, text = v => v.toLocaleString(LANG, {minimumFractionDigits: digits, maximumFractionDigits: digits});
      ctx.save(); ctx.textAlign = 'center'; ctx.textBaseline = 'bottom'; ctx.font = `600 10px ${FONT}`;
      c.data.labels.forEach((_, i) => {
        const have = sets.map((s, n) => [s, c.getDatasetMeta(n).data[i]]).filter(([s]) => s.data[i] != null);
        ctx.fillStyle = have.length ? INK : MUTED;
        if (have.length) ctx.fillText(text(have.reduce((sum, [s]) => sum + (s.aside ? 0 : s.data[i]), 0)), x.getPixelForValue(i), Math.min(...have.map(([, bar]) => bar.y)) - 3);
        else ctx.fillText('X', x.getPixelForValue(i), y.getPixelForValue(0) - 3);
      });
      ctx.restore();
    },
  });
  function bars(id, labels, digits, sets) {
    const at = document.getElementById(id);
    if (!at) return;
    const top = i => Math.max(...sets.map((s, n) => s.data[i] > 0 ? n : -1));   // only the upper end is round, a gap only between two parts
    new window.Chart(at, {
      type: 'bar', plugins: [values(digits)],
      data: {labels, datasets: sets.map((s, n) => ({maxBarThickness: 22, borderSkipped: false, borderRadius: c => top(c.dataIndex) === n ? {topLeft: 4, topRight: 4} : 0,
        borderColor: '#fff', borderWidth: c => sets.some((b, m) => m < n && b.data[c.dataIndex] > 0) ? {bottom: 2} : 0, ...s}))},
      options: {
        responsive: true, maintainAspectRatio: false, animation: false, devicePixelRatio: 3, locale: LANG, layout: {padding: {top: 16}},
        plugins: {legend: {display: false}, tooltip: {enabled: false}},
        scales: {
          x: {stacked: true, grid: {display: false}, border: {display: false}, ticks: {color: MUTED, font: {family: FONT, size: 10}, maxRotation: 0, autoSkip: false}},
          y: {stacked: true, beginAtZero: true, border: {display: false}, grid: {color: GRID, drawTicks: false}, ticks: {color: MUTED, font: {family: FONT, size: 10}, maxTicksLimit: 5, padding: 8}},
        },
      },
    });
  }
  function charts(S) {
    const month = data => [{data, backgroundColor: data.map((_, i) => i === data.length - 1 ? DARK : LIGHT)}];      // the billed month stands out
    bars('chartKwh', S.labels, 0, month(S.dataKwh));
    bars('chartCons', S.labels, 1, month(S.dataCons));
    // With the charges on the road: home dark, road light
    bars('chartKwhExt', S.labels, 0, [{data: S.dataKwh, backgroundColor: DARK}, {data: S.dataKwhExt.map(v => v || null), backgroundColor: LIGHT}]);
    bars('chartConsExt', S.labels, 1, month(S.dataConsExt));
    // Cost against the home value of the same month: above it the surcharge of the charges on the
    // road, below it a pale part up to the home level, the saving. Without a home value the whole
    // bar comes from the road.
    const home = S.dataCost, all = S.dataCostExt, base = all.map((v, i) => v == null ? null : Math.min(home[i] ?? 0, v));
    bars('chartCostExt', S.labels, 2, [
      {data: base, backgroundColor: DARK},
      {data: all.map((v, i) => v == null ? null : Math.max(v - base[i], 0)), backgroundColor: LIGHT},
      {data: all.map((v, i) => v == null || home[i] == null ? null : Math.max(home[i] - v, 0)), backgroundColor: PALE, borderColor: LIGHT, borderWidth: 1, aside: true},
    ]);
  }
  if (window.STATEMENT_STATS && window.Chart) document.fonts.load(`600 10px ${FONT}`).catch(() => {}).then(() => charts(window.STATEMENT_STATS));

  // ── A4 pages ──
  // A sheet that is too long goes on on a new one with the same head: tables between two
  // rows, with their column titles again; everything else as a whole.
  const bottom = e => e.getBoundingClientRect().bottom;
  function paginate(root, height) {
    for (let sheet = root.querySelector('.sheet'); sheet; sheet = sheet.nextElementSibling) {
      const end = sheet.getBoundingClientRect().top + height;
      const blocks = [...sheet.children], over = blocks.findIndex((b, i) => i > 0 && bottom(b) > end);
      if (over < 0) continue;
      const block = blocks[over], rest = blocks.slice(over + 1), moved = [];
      if (block.matches('table.split')) {
        const rows = [...block.tBodies[0].rows];
        let cut = rows.findIndex(r => bottom(r) > end);
        if (cut < 0) cut = rows.length - 1;                   // the sum never stands alone
        if (cut >= Math.min(3, rows.length - 1) && cut > 0) {  // no single row below the column titles
          const widths = [...block.tHead.rows[0].cells].map(c => c.getBoundingClientRect().width);
          const next = block.cloneNode(false);
          next.append(block.tHead.cloneNode(true), document.createElement('tbody'));
          next.tBodies[0].append(...rows.slice(cut));
          if (block.tFoot) next.append(block.tFoot);
          [block, next].forEach(t => { t.style.tableLayout = 'fixed'; [...t.tHead.rows[0].cells].forEach((c, i) => { c.style.width = widths[i] + 'px'; }); });
          moved.push(next);
        } else if (over > 1) moved.push(block);
      } else if (over > 1) moved.push(block);
      if (!moved.length) { if (!rest.length) continue; }       // taller than a page by itself
      const more = sheet.cloneNode(false);
      more.classList.add('page-break-before');
      more.append(blocks[0].cloneNode(true), ...moved, ...rest);
      // a title does not stay behind without what follows it
      const last = sheet.lastElementChild;
      if (last.tagName === 'H2') more.insertBefore(last, more.children[1]);
      sheet.after(more);
    }
  }
  const root = document.getElementById('printRoot');
  window.statementPdf = {
    prepare: height => paginate(root, height),
    foot: (page, pages) => [root.dataset.made, root.dataset.page.replace('{0}', page).replace('{1}', pages)],
  };
})();
