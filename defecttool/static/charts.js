// The Charts tab: many ways to show the database's own numbers (CG, from chartdata.build), for choosing how the next
// version of the tool should show its data. Each chart is one card() call that can be read and copied on its own.
// d3 (and d3-sankey for the two flow charts) come from jsdelivr. Colours follow the dataviz rules: marks in the
// validated --pie palette, at most 8 categories (fewer for scatter-like forms), text always in ink tokens, one hue
// for magnitude, emphasis (one colour, the rest grey) where the point is one thing, and every chart has a table view.
(function () {
  'use strict';
  const root = document.getElementById('cgroot');
  if (!root || typeof CG === 'undefined') return;
  if (typeof d3 === 'undefined') { root.textContent = 'These charts need d3, loaded from cdn.jsdelivr.net: is the internet on?'; return; }

  // ------------------------------------------------------------------ helpers
  const SLOT = i => `var(--pie-${i + 1})`, GREY = 'var(--pie-rest)';
  // a second shade of a hue, mixed towards the text colour, so it stays visible on light and dark surfaces alike
  const ALT1 = 'color-mix(in srgb, var(--pie-1) 50%, var(--ink))', ALT8 = 'color-mix(in srgb, var(--pie-8) 50%, var(--ink))';
  const fmt = d3.format(','), pct = d3.format('.0%');
  const short = (s, n) => (s || '').length > n ? s.slice(0, n - 1) + '…' : (s || '');
  // a share from 0 (grey) to 1 (blue): neither end fades into the surface, unlike an amount
  const mixShare = f => `color-mix(in srgb, var(--pie-1) ${Math.round(100 * Math.max(0, Math.min(1, f)))}%, var(--muted))`;
  const shade = f => `color-mix(in srgb, var(--pie-1) ${Math.round(12 + 83 * Math.max(0, Math.min(1, f)))}%, var(--panel))`;   // one hue, near-zero recedes

  const tip = d3.select('body').append('div').attr('class', 'cgtip').style('display', 'none');
  function moveTip(e) {
    const n = tip.node(), w = n.offsetWidth, h = n.offsetHeight;
    let x = e.clientX + 14, y = e.clientY + 14;
    if (x + w > innerWidth - 8) x = e.clientX - w - 14;
    if (y + h > innerHeight - 8) y = e.clientY - h - 14;
    tip.style('left', x + 'px').style('top', y + 'px');
  }
  function showTip(e, title, rows) {
    tip.html('').style('display', 'block');
    tip.append('b').text(title);
    for (const [k, v] of rows || []) { const r = tip.append('div'); r.append('span').attr('class', 'k').text(k + ': '); r.append('span').text(v); }
    moveTip(e);
  }
  const hideTip = () => tip.style('display', 'none');
  // hover(selection, d => [title, [[label, value], ...]], onEnter?, onLeave?)
  function hover(sel, fn, enter, leave) {
    sel.on('pointerenter', (e, d) => { const [t, r] = fn(d); showTip(e, t, r); enter && enter(d); })
      .on('pointermove', moveTip).on('pointerleave', (e, d) => { hideTip(); leave && leave(d); });
  }
  // A bar growing right from x0, square at the baseline, its data end rounded (4px).
  function hbar(x0, y, len, h, r = 4) {
    if (len <= 0) return '';
    r = Math.min(r, len, h / 2);
    return `M${x0},${y}h${len - r}a${r},${r} 0 0 1 ${r},${r}v${h - 2 * r}a${r},${r} 0 0 1 ${-r},${r}h${-(len - r)}z`;
  }
  function vbar(x, y0, len, w, r = 4) {            // a column growing up from the baseline y0
    if (len <= 0) return '';
    r = Math.min(r, len, w / 2);
    return `M${x},${y0}v${-(len - r)}a${r},${r} 0 0 1 ${r},${-r}h${w - 2 * r}a${r},${r} 0 0 1 ${r},${r}v${len - r}z`;
  }
  function legend(plot, items) {
    const l = d3.select(plot).append('div').attr('class', 'cglegend');
    for (const [label, colour, shape] of items) {
      const s = l.append('span');
      s.append('i').style('background', colour).style('border-radius', shape === 'dot' ? '50%' : '3px');
      s.append('span').text(label);
    }
  }
  function controls(plot, label, options, current, onPick) {
    const c = d3.select(plot).append('div').attr('class', 'cgctl');
    c.append('span').attr('class', 'note').text(label);
    for (const o of options) c.append('button').attr('type', 'button').attr('aria-pressed', String(o === current)).text(o).on('click', () => onPick(o));
  }
  const svgIn = (plot, w, h) => d3.select(plot).append('svg').attr('viewBox', `0 0 ${w} ${h}`).attr('width', w).attr('height', h);

  // Sections and cards. draw(plot, width, state, redraw) builds the chart; table() gives [headers, rows] for the
  // table view. Charts are redrawn when their width changes; `state` keeps a card's choices across redraws.
  function section(id, title, intro) {
    const s = d3.select(root).append('section').attr('class', 'cgsec').attr('id', 'cg-' + id);
    s.append('h2').text(title);
    s.append('p').attr('class', 'note').text(intro);
    return s.append('div').attr('class', 'cggrid').node();
  }
  function card(grid, o, draw) {
    const c = d3.select(grid).append('div').attr('class', 'card cgcard' + (o.wide ? ' wide' : ''));
    const head = c.append('div').attr('class', 'cghead');
    head.append('h3').text(o.title);
    const tbtn = head.append('button').attr('type', 'button').attr('class', 'linkbtn cgtab').text('Show as a table');
    c.append('p').attr('class', 'cgq').text(o.q);
    c.append('p').attr('class', 'note cggood').html('');
    c.select('.cggood').append('b').text('Good for: '); c.select('.cggood').append('span').text(o.good);
    const plot = c.append('div').attr('class', 'cgplot').node(), tbox = c.append('div').node();
    const state = {};
    let lastW = 0;
    const render = force => {
      const w = Math.max(280, Math.floor(plot.clientWidth));
      if (!force && Math.abs(w - lastW) < 24) return;
      lastW = w;
      plot.replaceChildren();
      try { draw(plot, w, state, () => render(true)); } catch (err) { console.error(err); plot.textContent = 'This chart failed: ' + err.message; }
    };
    tbtn.on('click', () => {
      if (tbox.firstChild) { tbox.replaceChildren(); tbtn.text('Show as a table'); return; }
      const [hs, rows] = o.table();
      const wrap = d3.select(tbox).append('div').attr('class', 'cgtablewrap'), t = wrap.append('table').attr('class', 'cgtable');
      const isNum = rows.length ? hs.map((_, i) => typeof rows[0][i] === 'number') : [];
      t.append('tr').selectAll('th').data(hs).join('th').attr('class', (_, i) => isNum[i] ? 'num' : null).text(d => d);
      t.selectAll('tr.r').data(rows).join('tr').attr('class', 'r').selectAll('td').data(r => r).join('td')
        .attr('class', (_, i) => isNum[i] ? 'num' : null).text(v => typeof v === 'number' ? (Number.isInteger(v) ? fmt(v) : v.toFixed(1)) : (v ?? ''));
      tbtn.text('Hide the table');
    });
    requestAnimationFrame(() => render(true));
    new ResizeObserver(() => requestAnimationFrame(() => render(false))).observe(plot);
  }

  // ================================================================== compare and rank
  const RANK = section('rank', 'Compare and rank', 'Which is biggest, and by how much? Bars on one baseline are the most exact way to compare.');

  card(RANK, {title: 'Ranked bars', q: 'Which defects have the most examples?',
    good: 'any "top N" list: defects, sensors, materials, institutions. One hue, largest first, the value at the tip.',
    table: () => [['Defect', 'Group', 'Examples'], CG.defects.map(d => [d.name, d.group, d.n])]}, (plot, w) => {
    const rows = CG.defects, rowH = 26, lw = Math.min(190, w * 0.38), h = rows.length * rowH + 6;
    const x = d3.scaleLinear([0, d3.max(rows, d => d.n)], [0, w - lw - 50]);
    const svg = svgIn(plot, w, h);
    const g = svg.selectAll('g').data(rows).join('g').attr('transform', (d, i) => `translate(0,${i * rowH})`);
    g.append('rect').attr('x', 0).attr('width', w).attr('height', rowH).attr('fill', 'transparent');   // a generous hover target
    g.append('text').attr('class', 'ink').attr('x', lw - 8).attr('y', rowH / 2 + 4).attr('text-anchor', 'end').text(d => short(d.name, 28));
    g.append('path').attr('d', d => hbar(lw, (rowH - 16) / 2, x(d.n), 16)).attr('fill', SLOT(0));
    g.append('text').attr('x', d => lw + x(d.n) + 6).attr('y', rowH / 2 + 4).text(d => fmt(d.n));
    hover(g, d => [d.name, [['Examples', fmt(d.n)], ['Group', d.group]]]);
  });

  card(RANK, {title: 'Dumbbell', q: 'For each kind of sensing, how often is a defect found during the build compared with after it?',
    good: 'two values per item, before / after, or in situ / post-print: the gap between the dots is the story.',
    table: () => [['Sensor group', 'In situ', 'Between layers', 'After the build'], CG.timing.map(t => [t.group, t.in_situ, t.between_layers, t.post_print])]}, (plot, w) => {
    const rows = CG.timing.map(t => ({...t, during: t.in_situ + t.between_layers})).sort((a, b) => (b.during + b.post_print) - (a.during + a.post_print));
    legend(plot, [['During the build (in situ or between layers)', SLOT(0), 'dot'], ['After the build', ALT1, 'dot']]);
    const rowH = 28, lw = Math.min(210, w * 0.42), h = rows.length * rowH + 28;
    const x = d3.scaleSqrt([0, d3.max(rows, d => Math.max(d.during, d.post_print))], [0, w - lw - 24]).nice();
    const svg = svgIn(plot, w, h);
    svg.append('g').attr('class', 'grid').attr('transform', `translate(${lw},0)`).selectAll('line').data(x.ticks(5)).join('line')
      .attr('x1', d => x(d)).attr('x2', d => x(d)).attr('y1', 0).attr('y2', h - 22);
    svg.append('g').attr('class', 'axis').attr('transform', `translate(${lw},${h - 22})`).call(d3.axisBottom(x).ticks(5, ',d').tickSize(0)).call(a => a.select('.domain').remove());
    const g = svg.selectAll('g.r').data(rows).join('g').attr('class', 'r').attr('transform', (d, i) => `translate(0,${i * rowH})`);
    g.append('rect').attr('width', w).attr('height', rowH).attr('fill', 'transparent');
    g.append('text').attr('class', 'ink').attr('x', lw - 10).attr('y', rowH / 2 + 4).attr('text-anchor', 'end').text(d => short(d.group, Math.floor((lw - 14) / 6)));
    g.append('line').attr('x1', d => lw + x(d.during)).attr('x2', d => lw + x(d.post_print)).attr('y1', rowH / 2).attr('y2', rowH / 2).attr('stroke', 'var(--line)').attr('stroke-width', 2);
    g.append('circle').attr('cx', d => lw + x(d.post_print)).attr('cy', rowH / 2).attr('r', 5.5).attr('fill', ALT1).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    g.append('circle').attr('cx', d => lw + x(d.during)).attr('cy', rowH / 2).attr('r', 5.5).attr('fill', SLOT(0)).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    hover(g, d => [d.group, [['During the build', fmt(d.during)], ['After the build', fmt(d.post_print)], ['Share during', pct(d.during / Math.max(1, d.during + d.post_print))]]]);
    d3.select(plot).append('p').attr('class', 'note').text('Square-root scale, so the small "during the build" counts stay readable next to the large ones.');
  });

  card(RANK, {title: 'Diverging bars', q: 'Do papers report sensors failing to find a defect, or only succeeding?',
    good: 'two opposite outcomes per item (found / missed, supported / unsupported) on either side of one baseline.',
    table: () => [['Sensor', 'Detected', 'Partly', 'Missed'], CG.results.map(r => [r.sensor, r.detected, r.partial, r.missed])]}, (plot, w) => {
    const rows = CG.results;
    legend(plot, [['Missed', SLOT(7)], ['Partly', ALT8], ['Detected', SLOT(0)]]);
    const rowH = 24, lw = Math.min(170, w * 0.32), h = rows.length * rowH + 26, mid = lw + (w - lw) * 0.22;
    const max = d3.max(rows, r => r.detected), x = d3.scaleLinear([0, max], [0, w - mid - 40]);
    const svg = svgIn(plot, w, h);
    svg.append('line').attr('x1', mid).attr('x2', mid).attr('y1', 0).attr('y2', h - 20).attr('stroke', 'var(--muted)');
    const g = svg.selectAll('g').data(rows).join('g').attr('transform', (d, i) => `translate(0,${i * rowH})`);
    g.append('rect').attr('width', w).attr('height', rowH).attr('fill', 'transparent');
    g.append('text').attr('class', 'ink').attr('x', lw - 8).attr('y', rowH / 2 + 4).attr('text-anchor', 'end').text(d => short(d.sensor, 24));
    g.append('path').attr('d', d => hbar(mid, 4, x(d.detected), rowH - 8)).attr('fill', SLOT(0));
    // the failures grow left from the baseline: mirror a right-growing bar
    g.append('path').attr('transform', `translate(${2 * mid},0) scale(-1,1)`).attr('d', d => hbar(mid, 4, x(d.partial + d.missed), rowH - 8)).attr('fill', ALT8);
    g.append('path').attr('transform', `translate(${2 * mid},0) scale(-1,1)`).attr('d', d => hbar(mid, 4, x(d.missed), rowH - 8)).attr('fill', SLOT(7));
    g.filter(d => d.partial + d.missed > 0).append('text').attr('x', d => mid - x(d.partial + d.missed) - 5).attr('y', rowH / 2 + 4).attr('text-anchor', 'end').text(d => d.partial + d.missed);
    g.append('text').attr('x', d => mid + x(d.detected) + 5).attr('y', rowH / 2 + 4).text(d => fmt(d.detected));
    svg.append('text').attr('x', mid - 6).attr('y', h - 4).attr('text-anchor', 'end').text('← partly or missed');
    svg.append('text').attr('x', mid + 6).attr('y', h - 4).text('detected →');
    hover(g, d => [d.sensor, [['Detected', fmt(d.detected)], ['Partly', d.partial], ['Missed', d.missed]]]);
    const miss = d3.sum(rows, r => r.missed + r.partial), all = d3.sum(rows, r => r.detected + r.missed + r.partial);
    d3.select(plot).append('p').attr('class', 'note').text(`Only ${pct(miss / all)} of these claims are partial or missed: papers seldom report a sensor failing, a bias worth showing.`);
  });

  // ================================================================== evidence and gaps
  const GAPS = section('gaps', 'Where the evidence is, and the gaps', 'Two categories crossed: what has been tried, and what hasn\'t. Systematic reviews call this an evidence-and-gap map.');

  card(GAPS, {title: 'Evidence-and-gap map', wide: true, q: 'For each kind of defect and each kind of sensing, how many examples are there, and how many were found during the build?',
    good: 'the core question of this tool at a glance: the circle size is the amount of evidence, its shade how much of it is in situ, and empty cells are the gaps.',
    table: () => [['Defect group', 'Sensor group', 'Examples', 'During the build'], CG.gap.cells.map(c => [c[0], c[1], c[2], c[3]]).sort((a, b) => b[2] - a[2])]}, (plot, w) => {
    const {rows, cols, cells} = CG.gap, lw = Math.min(200, w * 0.24), top = 110;
    const cw = Math.min(78, (w - lw - 10) / cols.length), ch = Math.min(52, cw), h = top + rows.length * ch + 10;
    const at = new Map(cells.map(c => [c[0] + '|' + c[1], c]));
    const r = d3.scaleSqrt([0, d3.max(cells, c => c[2])], [0, Math.min(cw, ch) * 0.46]);
    legend(plot, [['circle size: examples', 'var(--ink)', 'dot'], ['grey: all found after the build', mixShare(0), 'dot'], ['blue: all found during it', mixShare(1), 'dot'], ['small ring: no examples, a gap', 'transparent', 'dot']]);
    const svg = svgIn(plot, w, h);
    svg.append('g').selectAll('text').data(cols).join('text').attr('class', 'ink')
      .attr('transform', (d, i) => `translate(${lw + i * cw + cw / 2},${top - 8}) rotate(-38)`).text(d => short(d, 24));
    svg.append('g').selectAll('text').data(rows).join('text').attr('class', 'ink').attr('x', lw - 10).attr('y', (d, i) => top + i * ch + ch / 2 + 4).attr('text-anchor', 'end').text(d => short(d, 30));
    svg.append('g').attr('class', 'grid').selectAll('line').data(rows).join('line').attr('x1', lw).attr('x2', lw + cols.length * cw).attr('y1', (d, i) => top + i * ch + ch / 2).attr('y2', (d, i) => top + i * ch + ch / 2);
    const data = rows.flatMap((a, i) => cols.map((b, j) => ({a, b, i, j, c: at.get(a + '|' + b)})));
    const g = svg.append('g').selectAll('g').data(data).join('g').attr('transform', d => `translate(${lw + d.j * cw + cw / 2},${top + d.i * ch + ch / 2})`);
    g.append('rect').attr('x', -cw / 2).attr('y', -ch / 2).attr('width', cw).attr('height', ch).attr('fill', 'transparent');
    g.filter(d => !d.c).append('circle').attr('r', 3).attr('fill', 'var(--panel)').attr('stroke', 'var(--muted)');
    g.filter(d => d.c).append('circle').attr('r', d => Math.max(3, r(d.c[2]))).attr('fill', d => mixShare(d.c[3] / d.c[2])).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    g.filter(d => d.c && r(d.c[2]) > 11).append('text').attr('class', 'ink b').attr('text-anchor', 'middle').attr('y', 4)
      .attr('stroke', 'var(--panel)').attr('stroke-width', 3).attr('paint-order', 'stroke').text(d => d.c[2]);   // a halo: readable on any fill
    hover(g, d => [`${d.a} × ${d.b}`, d.c ? [['Examples', fmt(d.c[2])], ['Found during the build', `${fmt(d.c[3])} (${pct(d.c[3] / d.c[2])})`]] : [['Examples', 'none: a gap']]]);
  });

  card(GAPS, {title: 'UpSet plot', wide: true, q: 'Which kinds of sensing do papers use together?',
    good: 'overlaps between more than three sets, where a Venn diagram fails: which sensors are combined, and how often each combination appears.',
    table: () => [['Combination', 'Papers'], CG.upset.combos.map(([s, n]) => [s.join(' + '), n])]}, (plot, w) => {
    const {sets, set_sizes: sizes, combos} = CG.upset, lw = Math.min(250, w * 0.34), top = 120, rowH = 20;
    const colW = Math.min(34, (w - lw - 10) / combos.length), h = top + sets.length * rowH + 10;
    const yb = d3.scaleLinear([0, d3.max(combos, c => c[1])], [0, top - 22]);
    const xs = d3.scaleLinear([0, d3.max(sizes)], [0, lw - 158]);   // the bars stop short of the names
    const svg = svgIn(plot, w, h);
    sets.forEach((s, i) => {
      const y = top + i * rowH;
      if (i % 2 === 0) svg.append('rect').attr('x', 0).attr('y', y).attr('width', lw + combos.length * colW).attr('height', rowH).attr('fill', 'var(--chip)').attr('opacity', 0.5);
      svg.append('text').attr('class', 'ink').attr('x', 140).attr('y', y + rowH / 2 + 4).attr('text-anchor', 'end').text(short(s, 21));
      svg.append('path').attr('transform', `translate(${2 * (lw - 8)},0) scale(-1,1)`).attr('d', hbar(lw - 8, y + 4, xs(sizes[i]), rowH - 8)).attr('fill', ALT1);
    });
    const col = svg.selectAll('g.c').data(combos).join('g').attr('class', 'c').attr('transform', (d, i) => `translate(${lw + i * colW},0)`);
    col.append('rect').attr('width', colW).attr('height', h).attr('fill', 'transparent');
    col.append('path').attr('d', d => vbar(colW / 2 - 7, top - 6, yb(d[1]), 14)).attr('fill', SLOT(0));
    col.append('text').attr('x', colW / 2).attr('y', d => top - 10 - yb(d[1])).attr('text-anchor', 'middle').text(d => d[1]);
    col.each(function (d) {
      const g = d3.select(this), on = sets.map(s => d[0].includes(s)), idx = on.map((v, i) => v ? i : -1).filter(i => i >= 0);
      if (idx.length > 1) g.append('line').attr('x1', colW / 2).attr('x2', colW / 2).attr('y1', top + idx[0] * rowH + rowH / 2).attr('y2', top + idx[idx.length - 1] * rowH + rowH / 2).attr('stroke', 'var(--ink)').attr('stroke-width', 2);
      sets.forEach((s, i) => g.append('circle').attr('cx', colW / 2).attr('cy', top + i * rowH + rowH / 2).attr('r', 4.5).attr('fill', on[i] ? 'var(--ink)' : 'var(--line)'));
    });
    hover(col, d => [d[0].join(' + '), [['Papers', fmt(d[1])], ['Only this combination', 'yes: papers using exactly these groups']]]);
    d3.select(plot).append('p').attr('class', 'note').text(`${fmt(CG.upset.papers)} papers with detections. Bars on the left: papers using each group at all; columns: papers using exactly that combination (the 16 commonest).`);
  });

  // ================================================================== distribution
  const DIST = section('dist', 'How values are spread', 'Every value, not just an average, so clusters and outliers show.');

  card(DIST, {title: 'Beeswarm with medians', wide: true, q: 'How accurate do papers say their detection methods are, by kind of sensing?',
    good: 'tens to hundreds of values per group (accuracies, frame rates, sample rates, costs): each dot is one result, the dark tick the median.',
    table: () => {
      const by = d3.group(CG.accuracy, a => a.group);
      return [['Sensor group', 'Results', 'Median %', 'Lowest %', 'Highest %'], [...by].map(([k, v]) => [k, v.length, d3.median(v, a => a.v), d3.min(v, a => a.v), d3.max(v, a => a.v)]).sort((a, b) => b[1] - a[1])];
    }}, (plot, w) => {
    const by = [...d3.group(CG.accuracy, a => a.group)].filter(([, v]) => v.length >= 5).sort((a, b) => d3.median(b[1], a => a.v) - d3.median(a[1], a => a.v));
    const lw = Math.min(170, w * 0.25), bandH = 64, h = by.length * bandH + 30, r = 4;
    const x = d3.scaleLinear([Math.min(50, d3.min(CG.accuracy, a => a.v)), 100], [lw, w - 16]);
    const svg = svgIn(plot, w, h);
    svg.append('g').attr('class', 'grid').selectAll('line').data(x.ticks(6)).join('line').attr('x1', d => x(d)).attr('x2', d => x(d)).attr('y1', 0).attr('y2', h - 22);
    svg.append('g').attr('class', 'axis').attr('transform', `translate(0,${h - 22})`).call(d3.axisBottom(x).ticks(6).tickFormat(d => d + '%').tickSize(0)).call(a => a.select('.domain').remove());
    by.forEach(([grp, vals], i) => {
      const cy = i * bandH + bandH / 2;
      svg.append('text').attr('class', 'ink').attr('x', lw - 12).attr('y', cy + 4).attr('text-anchor', 'end').text(grp);
      svg.append('text').attr('x', lw - 12).attr('y', cy + 17).attr('text-anchor', 'end').text(`${vals.length} results`);
      // the swarm: each dot pulled to its value, pushed apart so none overlap
      const nodes = vals.map(v => ({...v, x: x(v.v), y: cy}));
      const sim = d3.forceSimulation(nodes).force('x', d3.forceX(d => x(d.v)).strength(1)).force('y', d3.forceY(cy).strength(0.08))
        .force('c', d3.forceCollide(r + 1)).stop();
      for (let k = 0; k < 160; k++) sim.tick();
      const med = d3.median(vals, a => a.v);
      svg.append('line').attr('x1', x(med)).attr('x2', x(med)).attr('y1', cy - bandH / 2 + 6).attr('y2', cy + bandH / 2 - 6).attr('stroke', 'var(--ink)').attr('stroke-width', 2);
      const nearEdge = x(med) > w - 100;                // keep the label inside the chart
      svg.append('text').attr('x', x(med) + (nearEdge ? -5 : 5)).attr('y', cy - bandH / 2 + 14).attr('text-anchor', nearEdge ? 'end' : 'start').text(`median ${med.toFixed(1)}%`);
      const dots = svg.append('g').selectAll('circle').data(nodes).join('circle').attr('cx', d => d.x).attr('cy', d => Math.max(cy - bandH / 2 + 4, Math.min(cy + bandH / 2 - 4, d.y)))
        .attr('r', r).attr('fill', SLOT(0)).attr('stroke', 'var(--panel)').attr('stroke-width', 1.5);
      hover(dots, d => [`${d.v}% accuracy`, [['Method', d.method || '—'], ['Paper', d.title]]]);
    });
  });

  // ================================================================== over time
  const TIME = section('time', 'Change over the years', 'When the work was published: trends, shifts in attention, and how rankings move.');
  const streamData = (() => {
    const {years, groups, values} = CG.stream;
    const totals = groups.map((g, i) => d3.sum(values, v => v[i]));
    const keep = groups.map((g, i) => [g, totals[i]]).sort((a, b) => b[1] - a[1]).slice(0, 5).map(x => x[0]);
    const keys = [...keep, 'Other'];
    const rows = years.map((y, k) => {
      const r = {year: y};
      keep.forEach(g => { r[g] = values[k][groups.indexOf(g)]; });
      r.Other = d3.sum(groups.filter(g => !keep.includes(g)), g => values[k][groups.indexOf(g)]);
      return r;
    });
    return {keys, rows};
  })();
  const keyColour = (k, i) => k === 'Other' ? GREY : SLOT(i);

  card(TIME, {title: 'Stream, stacked area, or share', wide: true, q: 'How has each kind of sensing grown in the papers, year by year?',
    good: 'volumes by category over time. Stacked shows the total, 100% shows the mix, the stream is the most striking but the hardest to read exactly.',
    table: () => [['Year', ...streamData.keys], streamData.rows.map(r => [r.year, ...streamData.keys.map(k => r[k])])]}, (plot, w, st, redraw) => {
    st.mode = st.mode || 'Stacked';
    controls(plot, 'Show as', ['Stacked', '100%', 'Stream'], st.mode, m => { st.mode = m; redraw(); });
    const {keys, rows} = streamData;
    legend(plot, keys.map((k, i) => [k, keyColour(k, i)]));
    const h = 300, m = {l: 44, r: 12, t: 8, b: 24};
    const offset = st.mode === 'Stream' ? d3.stackOffsetWiggle : st.mode === '100%' ? d3.stackOffsetExpand : d3.stackOffsetNone;
    const series = d3.stack().keys(keys).offset(offset).order(st.mode === 'Stream' ? d3.stackOrderInsideOut : d3.stackOrderNone)(rows);
    const x = d3.scaleLinear(d3.extent(rows, r => r.year), [m.l, w - m.r]);
    const y = d3.scaleLinear([d3.min(series, s => d3.min(s, p => p[0])), d3.max(series, s => d3.max(s, p => p[1]))], [h - m.b, m.t]).nice();
    const svg = svgIn(plot, w, h);
    if (st.mode !== 'Stream') {
      svg.append('g').attr('class', 'grid').selectAll('line').data(y.ticks(5)).join('line').attr('x1', m.l).attr('x2', w - m.r).attr('y1', d => y(d)).attr('y2', d => y(d));
      svg.append('g').attr('class', 'axis').attr('transform', `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(5, st.mode === '100%' ? '.0%' : ',d').tickSize(0)).call(a => a.select('.domain').remove());
    }
    svg.append('g').attr('class', 'axis').attr('transform', `translate(0,${h - m.b})`).call(d3.axisBottom(x).ticks(Math.min(10, rows.length)).tickFormat(d3.format('d')).tickSize(0)).call(a => a.select('.domain').remove());
    const area = d3.area().x(d => x(d.data.year)).y0(d => y(d[0])).y1(d => y(d[1])).curve(d3.curveMonotoneX);
    svg.append('g').selectAll('path').data(series).join('path').attr('d', area).attr('fill', (s, i) => keyColour(s.key, i)).attr('stroke', 'var(--panel)').attr('stroke-width', 1.5);
    // crosshair: the nearest year's numbers
    const cross = svg.append('line').attr('y1', m.t).attr('y2', h - m.b).attr('stroke', 'var(--ink)').attr('opacity', 0);
    svg.append('rect').attr('x', m.l).attr('y', m.t).attr('width', w - m.l - m.r).attr('height', h - m.t - m.b).attr('fill', 'transparent')
      .on('pointermove', e => {
        const [px] = d3.pointer(e), yr = Math.round(x.invert(px)), r = rows.find(q => q.year === yr);
        if (!r) return;
        cross.attr('x1', x(yr)).attr('x2', x(yr)).attr('opacity', 0.5);
        const tot = d3.sum(keys, k => r[k]);
        showTip(e, String(yr), [...keys].reverse().map(k => [k, `${fmt(r[k])}${tot ? ` (${pct(r[k] / tot)})` : ''}`]).concat([['All', fmt(tot)]]));
      }).on('pointerleave', () => { cross.attr('opacity', 0); hideTip(); });
  });

  card(TIME, {title: 'Small multiples', wide: true, q: 'How has each kind of sensing grown in the papers, each on its own panel?',
    good: 'many series that would tangle on one chart: one small panel each, on the same scale, so they compare at a glance.',
    table: () => [['Year', ...CG.stream.groups], CG.stream.years.map((y, k) => [y, ...CG.stream.values[k]])]}, (plot, w) => {
    const {years, groups, values} = CG.stream;
    const cols = w > 900 ? 5 : w > 600 ? 4 : 2, pw = Math.floor((w - (cols - 1) * 12) / cols), ph = 96;
    const max = d3.max(values, v => d3.max(v));
    const x = d3.scaleLinear(d3.extent(years), [4, pw - 4]), y = d3.scaleLinear([0, max], [ph - 18, 22]);
    const wrap = d3.select(plot).append('div').style('display', 'grid').style('grid-template-columns', `repeat(${cols}, ${pw}px)`).style('gap', '12px');
    groups.forEach((g, gi) => {
      const pts = years.map((yr, k) => ({yr, v: values[k][gi]})), total = d3.sum(pts, p => p.v);
      const svg = wrap.append('svg').attr('viewBox', `0 0 ${pw} ${ph}`).attr('width', pw).attr('height', ph);
      svg.append('text').attr('class', 'ink b').attr('x', 4).attr('y', 11).text(short(g, Math.floor((pw - 44) / 6.4)));   // room left for the total
      svg.append('text').attr('x', pw - 4).attr('y', 11).attr('text-anchor', 'end').text(fmt(total));
      svg.append('line').attr('x1', 4).attr('x2', pw - 4).attr('y1', ph - 18).attr('y2', ph - 18).attr('stroke', 'var(--line)');
      svg.append('path').datum(pts).attr('d', d3.area().x(p => x(p.yr)).y0(ph - 18).y1(p => y(p.v)).curve(d3.curveMonotoneX)).attr('fill', 'var(--pie-1)').attr('opacity', 0.12);
      svg.append('path').datum(pts).attr('d', d3.line().x(p => x(p.yr)).y(p => y(p.v)).curve(d3.curveMonotoneX)).attr('fill', 'none').attr('stroke', SLOT(0)).attr('stroke-width', 2).attr('stroke-linejoin', 'round');
      svg.append('text').attr('x', 4).attr('y', ph - 5).text(years[0]); svg.append('text').attr('x', pw - 4).attr('y', ph - 5).attr('text-anchor', 'end').text(years[years.length - 1]);
      const dot = svg.append('circle').attr('r', 4).attr('fill', SLOT(0)).attr('stroke', 'var(--panel)').attr('stroke-width', 2).attr('opacity', 0);
      svg.append('rect').attr('width', pw).attr('height', ph).attr('fill', 'transparent').on('pointermove', e => {
        const [px] = d3.pointer(e), yr = Math.round(x.invert(px)), p = pts.find(q => q.yr === yr);
        if (!p) return;
        dot.attr('cx', x(yr)).attr('cy', y(p.v)).attr('opacity', 1);
        showTip(e, `${g}, ${yr}`, [['Detection claims', fmt(p.v)]]);
      }).on('pointerleave', () => { dot.attr('opacity', 0); hideTip(); });
    });
    d3.select(plot).append('p').attr('class', 'note').text('Every panel shares one scale, so a flat panel really is small. Counts are all detection claims, during and after the build.');
  });

  card(TIME, {title: 'Bump chart', q: 'Which defects have papers paid most attention to, and how has that changed?',
    good: 'rankings over time (most-studied defects, most-used sensors, most active institutions): crossings show rises and falls.',
    table: () => [['Defect', ...CG.bump.periods], CG.bump.defects.map((d, i) => [d, ...CG.bump.ranks[i].map(r => r ?? '—')])]}, (plot, w) => {
    const {periods, defects, ranks, counts} = CG.bump, lw = 14, rw = Math.min(170, w * 0.3), h = defects.length * 30 + 40;
    const x = d3.scalePoint(periods, [lw + 20, w - rw]), y = d3.scaleLinear([1, defects.length], [24, h - 24]);
    // emphasis: the three at the top now in colour, the rest grey; hover lifts any one
    const order = defects.map((d, i) => [i, ranks[i][ranks[i].length - 1] ?? 99]).sort((a, b) => a[1] - b[1]).map(a => a[0]);
    const colour = i => { const k = order.indexOf(i); return k < 3 ? SLOT(k) : GREY; };
    const svg = svgIn(plot, w, h);
    svg.append('g').selectAll('text').data(periods).join('text').attr('x', d => x(d)).attr('y', 12).attr('text-anchor', 'middle').text(d => d);
    const lines = svg.append('g').selectAll('g').data(defects.map((d, i) => ({d, i, pts: periods.map((p, k) => ({p, r: ranks[i][k], n: counts[i][k]}))}))).join('g');
    const line = d3.line().defined(p => p.r && p.r <= defects.length + 4).x(p => x(p.p)).y(p => y(Math.min(p.r, defects.length))).curve(d3.curveBumpX);
    lines.append('path').attr('d', s => line(s.pts)).attr('fill', 'none').attr('stroke', s => colour(s.i)).attr('stroke-width', 2.5);
    lines.append('path').attr('d', s => line(s.pts)).attr('fill', 'none').attr('stroke', 'transparent').attr('stroke-width', 14);
    lines.selectAll('circle').data(s => s.pts.filter(p => p.r && p.r <= defects.length).map(p => ({...p, s}))).join('circle')
      .attr('cx', p => x(p.p)).attr('cy', p => y(p.r)).attr('r', 4.5).attr('fill', p => colour(p.s.i)).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    lines.append('text').attr('class', 'ink').attr('x', w - rw + 10).attr('y', s => { const last = s.pts[s.pts.length - 1].r; return y(Math.min(last ?? defects.length, defects.length)) + 4; }).text(s => `${s.pts[s.pts.length - 1].r ?? '—'}. ${short(s.d, 22)}`);
    hover(lines, s => [s.d, s.pts.map(p => [p.p, p.r ? `#${p.r} (${fmt(p.n)} examples)` : '—'])],
      s => lines.classed('dim', o => o !== s), () => lines.classed('dim', false));
  });

  // ================================================================== part to whole
  const PART = section('part', 'What it is made of', 'One whole split into parts, and parts within parts.');

  card(PART, {title: 'Treemap or sunburst', wide: true, q: 'Which defects make up the examples, within their groups?',
    good: 'a two-level breakdown with many parts: rectangles (treemap) are easier to compare; rings (sunburst) show the levels more clearly.',
    table: () => [['Group', 'Defect', 'Examples'], CG.hierarchy.children.flatMap(g => g.children.map(c => [g.name, c.name, c.value]))]}, (plot, w, st, redraw) => {
    st.mode = st.mode || 'Treemap';
    controls(plot, 'Show as', ['Treemap', 'Sunburst'], st.mode, m => { st.mode = m; redraw(); });
    const rootH = d3.hierarchy(CG.hierarchy).sum(d => d.value || 0).sort((a, b) => b.value - a.value);
    const total = rootH.value, maxLeaf = d3.max(rootH.leaves(), l => l.value);
    const tipFor = d => [d.data.name, [['Examples', fmt(d.value)], ['Share of all', pct(d.value / total)]].concat(d.depth === 2 ? [['Group', d.parent.data.name]] : [])];
    if (st.mode === 'Treemap') {
      const h = 420;
      d3.treemap().size([w, h]).paddingOuter(2).paddingTop(18).paddingInner(2).round(true)(rootH);   // paddingOuter after paddingTop would undo it
      const svg = svgIn(plot, w, h);
      const groups = svg.selectAll('g.grp').data(rootH.children).join('g').attr('class', 'grp');
      groups.append('rect').attr('x', d => d.x0).attr('y', d => d.y0).attr('width', d => d.x1 - d.x0).attr('height', d => d.y1 - d.y0).attr('fill', 'var(--chip)').attr('rx', 4);
      groups.filter(d => d.x1 - d.x0 > 60).append('text').attr('class', 'ink b').attr('x', d => d.x0 + 5).attr('y', d => d.y0 + 13).text(d => short(d.data.name, Math.floor((d.x1 - d.x0) / 6.5)));
      const leaf = svg.selectAll('g.leaf').data(rootH.leaves()).join('g').attr('class', 'leaf');
      leaf.append('rect').attr('x', d => d.x0).attr('y', d => d.y0).attr('width', d => Math.max(0, d.x1 - d.x0)).attr('height', d => Math.max(0, d.y1 - d.y0)).attr('rx', 3)
        .attr('fill', d => shade(0.15 + 0.85 * Math.sqrt(d.value / maxLeaf)));
      leaf.filter(d => d.x1 - d.x0 > 56 && d.y1 - d.y0 > 18).append('text').attr('x', d => d.x0 + 5).attr('y', d => d.y0 + 14)
        .style('fill', d => Math.sqrt(d.value / maxLeaf) > 0.45 ? '#fff' : 'var(--ink)').text(d => short(d.data.name, Math.floor((d.x1 - d.x0 - 8) / 6)));
      hover(leaf, tipFor);
    } else {
      const size = Math.min(w, 460), rad = size / 2;
      d3.partition().size([2 * Math.PI, rad])(rootH);
      const arc = d3.arc().startAngle(d => d.x0).endAngle(d => d.x1).padAngle(0.004).padRadius(rad / 2).innerRadius(d => d.depth === 1 ? rad * 0.28 : rad * 0.62).outerRadius(d => d.depth === 1 ? rad * 0.6 : rad - 2);
      const svg = d3.select(plot).append('svg').attr('viewBox', `${-size / 2} ${-size / 2} ${size} ${size}`).attr('width', size).attr('height', size).style('margin', '0 auto');
      const seg = svg.selectAll('path').data(rootH.descendants().filter(d => d.depth)).join('path').attr('d', arc)
        .attr('fill', d => d.depth === 1 ? 'var(--chip)' : shade(0.15 + 0.85 * Math.sqrt(d.value / maxLeaf))).attr('stroke', 'var(--panel)').attr('stroke-width', 1);
      svg.append('text').attr('class', 'ink b').attr('text-anchor', 'middle').attr('y', -2).text(fmt(total));
      svg.append('text').attr('text-anchor', 'middle').attr('y', 13).text('examples');
      svg.selectAll('text.l').data(rootH.descendants().filter(d => d.depth === 1 && d.x1 - d.x0 > 0.32)).join('text').attr('class', 'l ink')
        .attr('transform', d => { const a = (d.x0 + d.x1) / 2 * 180 / Math.PI, r = rad * 0.44; return `rotate(${a - 90}) translate(${r},0) rotate(${a < 180 ? 0 : 180})`; })
        .attr('text-anchor', 'middle').attr('dy', 4).style('font-size', '10px').text(d => short(d.data.name, 16));
      hover(seg, tipFor);
    }
  });

  card(PART, {title: 'Waffle', q: 'How many of the defect examples passed every check?',
    good: 'one share people should feel, not just read: 100 squares, each one per cent. Status colours, so a label goes with them.',
    table: () => [['Status', 'Examples'], [['verified', CG.status.verified], ['flagged', CG.status.flagged]]]}, (plot, w) => {
    const {verified, flagged} = CG.status, tot = verified + flagged, nv = Math.round(verified / tot * 100);
    legend(plot, [[`✓ verified: ${fmt(verified)} (${pct(verified / tot)})`, 'var(--ok)'], [`! flagged: ${fmt(flagged)} (${pct(flagged / tot)})`, 'var(--warn)']]);
    const s = Math.min(22, (Math.min(w, 300) - 18) / 10), svg = svgIn(plot, s * 10 + 2, s * 10 + 2);
    const sq = svg.selectAll('rect').data(d3.range(100)).join('rect').attr('x', i => (i % 10) * s + 1).attr('y', i => Math.floor(i / 10) * s + 1)
      .attr('width', s - 2).attr('height', s - 2).attr('rx', 3).attr('fill', i => i < nv ? 'var(--ok)' : 'var(--warn)');
    hover(sq, i => [i < nv ? '✓ verified' : '! flagged', [['Examples', fmt(i < nv ? verified : flagged)], ['Share', pct((i < nv ? verified : flagged) / tot)]]]);
    d3.select(plot).append('p').attr('class', 'note').text('Flagged mostly means a new vocabulary term or a fact with support hints still waiting for a judge, not a wrong quote.');
  });

  card(PART, {title: 'Segmented bar', q: 'When are defects detected: during the build, between layers, or after it?',
    good: 'one whole in a few parts (up to 6), read at a glance, with the share printed where it fits. Kinder than a pie.',
    table: () => [['When', 'Detection claims'], [['In situ', CG.split.in_situ], ['Between layers', CG.split.between_layers], ['After the build', CG.split.post_print]]]}, (plot, w) => {
    const parts = [['In situ', CG.split.in_situ], ['Between layers', CG.split.between_layers], ['After the build', CG.split.post_print]];
    const tot = d3.sum(parts, p => p[1]), bw = w - 4, svg = svgIn(plot, w, 34);
    let x = 1;
    const segs = parts.map(([k, v], i) => { const s = {k, v, i, x, len: Math.max(0, v / tot * bw - 2)}; x += v / tot * bw; return s; });
    const g = svg.selectAll('g').data(segs).join('g');
    g.append('rect').attr('x', s => s.x).attr('y', 2).attr('width', s => s.len).attr('height', 28).attr('rx', 4).attr('fill', s => SLOT(s.i));
    g.filter(s => s.len > 44).append('text').attr('x', s => s.x + 8).attr('y', 21).style('fill', '#fff').style('font-weight', 600).text(s => pct(s.v / tot));
    hover(g, s => [s.k, [['Detection claims', fmt(s.v)], ['Share', pct(s.v / tot)]]]);
    legend(plot, parts.map(([k], i) => [k, SLOT(i)]));
  });

  // ================================================================== flow
  const FLOW = section('flow', 'Where it leads', 'Amounts moving from one category to the next. Hover a band or a block to follow it.');
  function sankeyChart(plot, w, h, nodes, links, opts) {
    if (!d3.sankey) { plot.textContent = 'This chart needs d3-sankey from cdn.jsdelivr.net.'; return; }
    const ml = opts.ml, mr = opts.mr;
    const graph = d3.sankey().nodeId(d => d.id).nodeWidth(10).nodePadding(8).nodeSort(null).extent([[ml, 6], [w - mr, h - 6]])
      ({nodes: nodes.map(d => ({...d})), links: links.map(d => ({...d}))});
    const svg = svgIn(plot, w, h);
    const link = svg.append('g').attr('fill', 'none').selectAll('path').data(graph.links).join('path').attr('d', d3.sankeyLinkHorizontal())
      .attr('stroke', d => opts.linkColour(d)).attr('stroke-opacity', 0.35).attr('stroke-width', d => Math.max(1, d.width));
    const node = svg.append('g').selectAll('g').data(graph.nodes).join('g');
    node.append('rect').attr('x', d => d.x0).attr('y', d => d.y0).attr('width', d => d.x1 - d.x0).attr('height', d => Math.max(1, d.y1 - d.y0)).attr('rx', 2).attr('fill', 'var(--ink)');
    node.append('text').attr('class', 'ink').attr('x', d => d.x0 < w / 2 ? d.x0 - 6 : d.x1 + 6).attr('y', d => (d.y0 + d.y1) / 2 + 4)
      .attr('text-anchor', d => d.x0 < w / 2 ? 'end' : 'start').attr('stroke', 'var(--panel)').attr('stroke-width', 3).attr('paint-order', 'stroke')   // a halo over the bands
      .text(d => short(d.label, Math.max(8, Math.floor(((d.x0 < w / 2 ? ml : mr) - 44) / 6.2))) + (d.y1 - d.y0 > 12 ? `  ${fmt(d.value)}` : ''));
    const focus = d => link.attr('stroke-opacity', l => (l === d || l.source === d || l.target === d) ? 0.75 : 0.08);
    hover(link, d => [`${d.source.label} → ${d.target.label}`, [[opts.unit, fmt(d.value)]]], focus, () => link.attr('stroke-opacity', 0.35));
    hover(node, d => [d.label, [[opts.unit, fmt(d.value)]]], focus, () => link.attr('stroke-opacity', 0.35));
  }

  card(FLOW, {title: 'Sankey in three stages: cause → defect → result', wide: true,
    q: 'Which process parameters lead to which defects, and what do those defects lead to?',
    good: 'the cause web as one picture, read left to right. Left half: causes the papers give for each defect example; right half: the consequences papers report for that defect (a separate reading, so the two halves are counted differently).',
    table: () => [['From', 'To', 'Count'], [...CG.chain.param_defect, ...CG.chain.defect_conseq].map(r => [r[0], r[1], r[2]]).sort((a, b) => b[2] - a[2])]}, (plot, w) => {
    const C = CG.chain;
    if (!C.param_defect.length) { plot.textContent = 'No cause links yet (the Cause web tab builds them).'; return; }
    legend(plot, [['causes: cause facts naming that parameter', 'var(--pie-1)'], ['results: consequences reported', 'var(--pie-2)']]);
    const ps = [...new Set(C.param_defect.map(r => r[0]))], ds = [...new Set([...C.param_defect.map(r => r[1]), ...C.defect_conseq.map(r => r[0])])], gs = [...new Set(C.defect_conseq.map(r => r[1]))];
    const nodes = [...ps.map(p => ({id: 'p:' + p, label: p})), ...ds.map(d => ({id: 'd:' + d, label: d})), ...gs.map(g => ({id: 'g:' + g, label: g}))];
    const links = [...C.param_defect.map(([p, d, n]) => ({source: 'p:' + p, target: 'd:' + d, value: n, half: 0})),
      ...C.defect_conseq.map(([d, g, n]) => ({source: 'd:' + d, target: 'g:' + g, value: n, half: 1}))];
    sankeyChart(plot, w, 440, nodes, links, {ml: Math.min(160, w * 0.2), mr: Math.min(210, w * 0.27), unit: 'Count', linkColour: l => SLOT(l.half)});
  });

  card(FLOW, {title: 'Sankey', wide: true, q: 'What do the commonest defects result in, according to the papers?',
    good: 'flows from causes to defects to consequences (the cause web as one picture): band widths are amounts.',
    table: () => [['Defect', 'Results in', 'Consequences reported'], CG.conseq.map(c => [c[0], c[1], c[2]]).sort((a, b) => b[2] - a[2])]}, (plot, w) => {
    const ds = [...new Set(CG.conseq.map(c => c[0]))], cs = [...new Set(CG.conseq.map(c => c[1]))];
    const nodes = [...ds.map(d => ({id: 'd:' + d, label: d})), ...cs.map(c => ({id: 'c:' + c, label: c}))];
    const links = CG.conseq.map(([d, c, n]) => ({source: 'd:' + d, target: 'c:' + c, value: n}));
    sankeyChart(plot, w, 380, nodes, links, {ml: Math.min(160, w * 0.25), mr: Math.min(230, w * 0.33), unit: 'Consequences reported', linkColour: () => 'var(--pie-1)'});
  });

  card(FLOW, {title: 'Alluvial (parallel sets)', wide: true, q: 'For each kind of sensing: when was the defect found, and was it found?',
    good: 'records passing through several categories in turn. Bands keep the colour of when the defect was found.',
    table: () => [['Sensor group', 'When', 'Result', 'Claims'], CG.flow.map(f => [f[0], f[1].replace('_', ' '), f[2], f[3]]).sort((a, b) => b[3] - a[3])]}, (plot, w) => {
    const T = ['in_situ', 'between_layers', 'post_print'], TL = {in_situ: 'In situ', between_layers: 'Between layers', post_print: 'After the build'};
    legend(plot, T.map((t, i) => [TL[t], SLOT(i)]));
    const groups = [...new Set(CG.flow.map(f => f[0]))], results = [...new Set(CG.flow.map(f => f[2]))];
    const nodes = [...groups.map(g => ({id: 'g:' + g, label: g})), ...T.map(t => ({id: 't:' + t, label: TL[t]})), ...results.map(r => ({id: 'r:' + r, label: r}))];
    const a = d3.rollup(CG.flow, v => d3.sum(v, f => f[3]), f => f[0], f => f[1]), b = d3.rollup(CG.flow, v => d3.sum(v, f => f[3]), f => f[1], f => f[2]);
    const links = [];
    for (const [g, m] of a) for (const [t, n] of m) links.push({source: 'g:' + g, target: 't:' + t, value: n, t});
    for (const [t, m] of b) for (const [r, n] of m) links.push({source: 't:' + t, target: 'r:' + r, value: n, t});
    sankeyChart(plot, w, 420, nodes, links, {ml: Math.min(190, w * 0.26), mr: 110, unit: 'Detection claims', linkColour: d => SLOT(T.indexOf(d.t))});
  });

  // ================================================================== networks
  const NET = section('net', 'What is connected to what', 'The same kind of data, defects seen together in the same papers, drawn several ways. Node-link webs read easily but tangle as they grow; a matrix stays readable.');
  const N = CG.network, groupColour = grp => { const k = N.groups.indexOf(grp); return k >= 0 ? SLOT(k) : GREY; };
  const netLegend = plot => legend(plot, [...N.groups.map(g => [g, groupColour(g), 'dot']), ['Other groups', GREY, 'dot']]);
  const netTable = () => [['Defect', 'Defect', 'Papers with both'], N.links.map(l => [l[0], l[1], l[2]]).sort((a, b) => b[2] - a[2])];

  card(NET, {title: 'Force-directed web', wide: true, q: 'Which defects turn up together in the same papers?',
    good: 'exploring a network by eye: clusters pull together. Drag a node; hover to see its neighbours. Lines: defects seen together in 2+ papers.',
    table: netTable}, (plot, w) => {
    netLegend(plot);
    const h = 480, nodes = N.nodes.map(d => ({...d})), links = N.links.map(([a, b, n]) => ({source: a, target: b, n}));
    const r = d3.scaleSqrt([0, d3.max(nodes, d => d.n)], [4, 20]), wl = d3.scaleLinear([2, d3.max(links, l => l.n)], [0.8, 5]);
    const svg = svgIn(plot, w, h);
    const link = svg.append('g').selectAll('line').data(links).join('line').attr('stroke', 'var(--muted)').attr('stroke-opacity', 0.3).attr('stroke-width', l => wl(l.n));
    const node = svg.append('g').selectAll('g').data(nodes).join('g').style('cursor', 'grab');
    node.append('circle').attr('r', d => r(d.n)).attr('fill', d => groupColour(d.group)).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    const top = new Set([...nodes].sort((a, b) => b.n - a.n).slice(0, 9).map(d => d.name));
    node.filter(d => top.has(d.name)).append('text').attr('class', 'ink').attr('x', d => r(d.n) + 4).attr('y', 4)
      .attr('stroke', 'var(--panel)').attr('stroke-width', 3).attr('paint-order', 'stroke').text(d => short(d.name, 22));
    const near = new Map(nodes.map(n => [n.name, new Set([n.name])]));
    links.forEach(l => { near.get(l.source).add(l.target); near.get(l.target).add(l.source); });
    hover(node, d => [d.name, [['Examples', fmt(d.n)], ['Group', d.group], ['Seen with', `${near.get(d.name).size - 1} other defects`]]],
      d => { node.attr('opacity', o => near.get(d.name).has(o.name) ? 1 : 0.15); link.attr('stroke-opacity', l => l.source.name === d.name || l.target.name === d.name ? 0.8 : 0.05); },
      () => { node.attr('opacity', 1); link.attr('stroke-opacity', 0.3); });
    const sim = d3.forceSimulation(nodes).force('link', d3.forceLink(links).id(d => d.name).distance(l => 150 - Math.min(70, l.n * 3)).strength(0.07))
      .force('charge', d3.forceManyBody().strength(-420)).force('center', d3.forceCenter(w / 2, h / 2)).force('collide', d3.forceCollide(d => r(d.n) + 14))
      .force('x', d3.forceX(w / 2).strength(0.04)).force('y', d3.forceY(h / 2).strength(0.06))
      .on('tick', () => {
        nodes.forEach(d => { d.x = Math.max(20, Math.min(w - 20, d.x)); d.y = Math.max(20, Math.min(h - 20, d.y)); });
        link.attr('x1', l => l.source.x).attr('y1', l => l.source.y).attr('x2', l => l.target.x).attr('y2', l => l.target.y);
        node.attr('transform', d => `translate(${d.x},${d.y})`);
      });
    node.call(d3.drag().on('start', (e, d) => { if (!e.active) sim.alphaTarget(0.2).restart(); d.fx = d.x; d.fy = d.y; })
      .on('drag', (e, d) => { d.fx = e.x; d.fy = e.y; }).on('end', (e, d) => { if (!e.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }));
  });

  card(NET, {title: 'Adjacency matrix', q: 'The same network as a grid: which pairs of defects share papers, and how many?',
    good: 'dense networks, where a web turns to a hairball: every pair has its own cell. Order the rows to make clusters show.',
    table: netTable}, (plot, w, st, redraw) => {
    st.order = st.order || 'By group';
    controls(plot, 'Order', ['By group', 'By examples', 'A–Z'], st.order, o => { st.order = o; redraw(); });
    const names = N.nodes.map(n => n.name), info = new Map(N.nodes.map(n => [n.name, n]));
    const order = st.order === 'A–Z' ? [...names].sort() : st.order === 'By examples' ? [...names].sort((a, b) => info.get(b).n - info.get(a).n)
      : [...names].sort((a, b) => d3.ascending(info.get(a).group, info.get(b).group) || info.get(b).n - info.get(a).n);
    const val = new Map(), max = d3.max(N.links, l => l[2]);
    N.links.forEach(([a, b, n]) => { val.set(a + '|' + b, n); val.set(b + '|' + a, n); });
    const lw = 150, top = 120, cs = Math.max(8, Math.min(18, (w - lw - 10) / order.length)), size = cs * order.length;
    const svg = svgIn(plot, lw + size + 10, top + size + 4);
    const rowT = svg.append('g').selectAll('text').data(order).join('text').attr('x', lw - 6).attr('y', (d, i) => top + i * cs + cs / 2 + 4).attr('text-anchor', 'end').style('font-size', '10px').text(d => short(d, 22));
    const colT = svg.append('g').selectAll('text').data(order).join('text').attr('transform', (d, i) => `translate(${lw + i * cs + cs / 2 + 3},${top - 6}) rotate(-60)`).style('font-size', '10px').text(d => short(d, 20));
    rowT.append('title').text(d => d);
    const cells = order.flatMap((a, i) => order.map((b, j) => ({a, b, i, j, n: a === b ? null : (val.get(a + '|' + b) || 0)})));
    const c = svg.append('g').selectAll('rect').data(cells).join('rect').attr('x', d => lw + d.j * cs).attr('y', d => top + d.i * cs).attr('width', cs - 1).attr('height', cs - 1).attr('rx', 2)
      .attr('fill', d => d.n === null ? 'var(--line)' : d.n ? shade(0.1 + 0.9 * Math.sqrt(d.n / max)) : 'var(--chip)');
    hover(c, d => [d.a === d.b ? d.a : `${d.a} & ${d.b}`, d.a === d.b ? [['Examples', fmt(info.get(d.a).n)]] : [['Papers with both', d.n ? fmt(d.n) : 'none (or just one)']]],
      d => { rowT.classed('ink', t => t === d.a); colT.classed('ink', t => t === d.b); }, () => { rowT.classed('ink', false); colT.classed('ink', false); });
  });

  card(NET, {title: 'Arc diagram', q: 'The same network on one line: groups side by side, arcs between defects that share papers.',
    good: 'networks with a natural order (by group, by year): easy to follow one node\'s links, and the order itself carries meaning.',
    table: netTable}, (plot, w) => {
    netLegend(plot);
    const order = [...N.nodes].sort((a, b) => d3.ascending(a.group, b.group) || b.n - a.n), pos = new Map(order.map((n, i) => [n.name, i]));
    const x = d3.scalePoint(order.map(n => n.name), [16, w - 16]), base = 230, h = base + 130;
    const wl = d3.scaleLinear([2, d3.max(N.links, l => l[2])], [0.8, 5]);
    const svg = svgIn(plot, w, h);
    const arcs = svg.append('g').attr('fill', 'none').selectAll('path').data(N.links).join('path')
      .attr('d', ([a, b]) => { const x1 = x(a), x2 = x(b), r = Math.abs(x2 - x1) / 2; return `M${Math.min(x1, x2)},${base} A${r},${Math.min(r, base - 10)} 0 0 1 ${Math.max(x1, x2)},${base}`; })
      .attr('stroke', 'var(--muted)').attr('stroke-opacity', 0.3).attr('stroke-width', l => wl(l[2]));
    const node = svg.append('g').selectAll('g').data(order).join('g').attr('transform', d => `translate(${x(d.name)},${base})`);
    node.append('circle').attr('r', d => 3 + Math.sqrt(d.n) / 3).attr('fill', d => groupColour(d.group)).attr('stroke', 'var(--panel)').attr('stroke-width', 2);
    node.append('text').attr('transform', 'translate(0,12) rotate(60)').style('font-size', '10px').text(d => short(d.name, 20));
    hover(node, d => [d.name, [['Examples', fmt(d.n)], ['Group', d.group]]],
      d => arcs.attr('stroke-opacity', l => l[0] === d.name || l[1] === d.name ? 0.85 : 0.05).attr('stroke', l => l[0] === d.name || l[1] === d.name ? 'var(--pie-1)' : 'var(--muted)'),
      () => arcs.attr('stroke-opacity', 0.3).attr('stroke', 'var(--muted)'));
  });

  card(NET, {title: 'Chord diagram', q: 'Which groups of defects are studied in the same papers?',
    good: 'a few groups with two-way relations between them: ribbon width is how many papers share both. Hover a group to see its ribbons.',
    table: () => [['Group', 'Group', 'Papers with both'], CG.chord.groups.flatMap((a, i) => CG.chord.groups.slice(i + 1).map((b, k) => [a, b, CG.chord.matrix[i][i + 1 + k]])).filter(r => r[2]).sort((a, b) => b[2] - a[2])]}, (plot, w) => {
    const names = CG.chord.groups, m = CG.chord.matrix.map((r, i) => r.map((v, j) => i === j ? 0 : v));
    const size = Math.min(w, 520), outer = size / 2 - 92, inner = outer - 12;
    const chords = d3.chord().padAngle(0.04).sortSubgroups(d3.descending)(m);
    const svg = d3.select(plot).append('svg').attr('viewBox', `${-size / 2} ${-size / 2} ${size} ${size}`).attr('width', size).attr('height', size).style('margin', '0 auto');
    const ribbons = svg.append('g').selectAll('path').data(chords).join('path').attr('d', d3.ribbon().radius(inner - 1))
      .attr('fill', 'var(--pie-1)').attr('fill-opacity', 0.28).attr('stroke', 'var(--panel)').attr('stroke-width', 0.5);
    const grp = svg.append('g').selectAll('g').data(chords.groups).join('g');
    grp.append('path').attr('d', d3.arc().innerRadius(inner).outerRadius(outer)).attr('fill', 'var(--ink)').attr('opacity', 0.75);
    grp.append('text').attr('class', 'ink').attr('dy', 4)
      .attr('transform', d => { const a = (d.startAngle + d.endAngle) / 2 * 180 / Math.PI - 90; return `rotate(${a}) translate(${outer + 6}) ${a > 90 ? 'rotate(180)' : ''}`; })
      .attr('text-anchor', d => (d.startAngle + d.endAngle) / 2 > Math.PI ? 'end' : 'start').style('font-size', '10.5px').text(d => short(names[d.index], 26));
    hover(grp, d => [names[d.index], [['Papers with this group', fmt(CG.chord.matrix[d.index][d.index])]]],
      d => ribbons.attr('fill-opacity', c => c.source.index === d.index || c.target.index === d.index ? 0.75 : 0.05), () => ribbons.attr('fill-opacity', 0.28));
    hover(ribbons, c => [`${names[c.source.index]} & ${names[c.target.index]}`, [['Papers with both', fmt(c.source.value)]]]);
  });

  card(NET, {title: 'Bundled edges (radial)', q: 'Which sensors find which defects, with both arranged in their groups around a circle?',
    good: 'many links between two grouped sets: links follow the groups (bundling), so the overall pattern shows without a hairball. Hover a name.',
    table: () => [['Sensor', 'Defect', 'Detection claims'], CG.pairs.links.map(l => [l[0], l[1], l[2]]).sort((a, b) => b[2] - a[2])]}, (plot, w) => {
    const P = CG.pairs, size = Math.min(w, 600), rad = size / 2 - 120;
    const tree = {name: '', children: [
      {name: 'Sensors', children: d3.groups(P.sensors, s => s.group).map(([g, ss]) => ({name: g, children: ss.map(s => ({name: s.name, side: 's'}))}))},
      {name: 'Defects', children: d3.groups(P.defects, d => d.group).map(([g, ds]) => ({name: g, children: ds.map(d => ({name: d.name, side: 'd'}))}))}]};
    const rootH = d3.cluster().size([2 * Math.PI, rad])(d3.hierarchy(tree));
    const leaf = new Map(rootH.leaves().map(l => [l.data.side + ':' + l.data.name, l]));
    const max = d3.max(P.links, l => l[2]);
    const svg = d3.select(plot).append('svg').attr('viewBox', `${-size / 2} ${-size / 2} ${size} ${size}`).attr('width', size).attr('height', size).style('margin', '0 auto');
    const line = d3.lineRadial().curve(d3.curveBundle.beta(0.85)).radius(d => d.y).angle(d => d.x);
    const links = svg.append('g').attr('fill', 'none').selectAll('path').data(P.links.map(([s, d, n]) => ({s: leaf.get('s:' + s), d: leaf.get('d:' + d), n})).filter(l => l.s && l.d)).join('path')
      .attr('d', l => line(l.s.path(l.d))).attr('stroke', 'var(--pie-1)').attr('stroke-opacity', 0.25).attr('stroke-width', l => 0.6 + 3.5 * l.n / max);
    const labels = svg.append('g').selectAll('text').data(rootH.leaves()).join('text').attr('class', 'ink').attr('dy', 4).style('font-size', '10.5px')
      .attr('transform', d => `rotate(${d.x * 180 / Math.PI - 90}) translate(${d.y + 8},0)${d.x >= Math.PI ? ' rotate(180)' : ''}`)
      .attr('text-anchor', d => d.x < Math.PI ? 'start' : 'end').text(d => short(d.data.name, 22));
    svg.append('g').selectAll('circle').data(rootH.leaves()).join('circle').attr('r', 3)
      .attr('transform', d => `rotate(${d.x * 180 / Math.PI - 90}) translate(${d.y},0)`).attr('fill', d => d.data.side === 's' ? 'var(--pie-1)' : 'var(--pie-2)');
    hover(labels, d => [d.data.name, [[d.data.side === 's' ? 'Sensor group' : 'Defect group', d.parent.data.name],
      ['Links', String(P.links.filter(l => (d.data.side === 's' ? l[0] : l[1]) === d.data.name).length)]]],
      d => links.attr('stroke-opacity', l => l.s === d || l.d === d ? 0.85 : 0.04), () => links.attr('stroke-opacity', 0.25));
    legend(plot, [['Sensors (the 12 commonest)', 'var(--pie-1)', 'dot'], ['Defects (the 12 commonest)', 'var(--pie-2)', 'dot']]);
  });
})();
