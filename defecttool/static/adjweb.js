// The Adjacent fields graph: detection methods (left) → the defects they find (right), from the adjacent items'
// tags, grouped live by a slider, with each link marked against the WAAM papers in the database:
//   gap         no WAAM paper uses a method of this group on a defect of this group
//   after build WAAM papers do, but only after the build, never during it
//   in WAAM     WAAM papers already do it during the build
// Data (/adjacent/graph/data.json): method/defect {names, merges, n_tree, gnames, counts, waam}, items, alinks
// [[m, d, item]], wlinks [[m, d, paper, timing, result]], papers [[id, slug, title, year]].
(function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  const store = {
    get(k, d) { try { const v = localStorage.getItem('aw.' + k); return v === null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem('aw.' + k, JSON.stringify(v)); } catch (_) {} },
  };
  const STATUS = {
    gap: {col: 'var(--pie-2)', dash: null, text: 'gap: no WAAM paper in the database does this'},
    post: {col: 'var(--pie-4)', dash: '7 4', text: 'WAAM papers do this only after the build'},
    done: {col: 'var(--muted)', dash: null, text: 'WAAM papers already do this during the build'},
    waam: {col: 'var(--muted)', dash: '2 4', text: 'only in WAAM papers, not in the adjacent items'},
  };
  const ORDER = {gap: 0, post: 1, done: 2, waam: 3};
  const METHOD_NEW = 'var(--pie-7)', METHOD_KNOWN = 'var(--pie-1)', DEFECT = 'var(--pie-rest)';
  const ui = {dist: $('awdist'), min: $('awmin'), show: $('awshow'), kind: $('awkind'), waam: $('awwaam'),
              find: $('awfind'), clear: $('awclear')};
  ui.dist.value = store.get('dist', 0.15); ui.min.value = store.get('min', 2); ui.show.value = store.get('show', 'all');
  ui.kind.value = store.get('kind', ''); ui.waam.checked = store.get('waam', false);
  let D, key = {method: [], defect: []}, view = {nodes: [], edges: []}, focus = null, fieldSel = null, selected = null;
  const pos = new Map();

  // ------------------------------------------------------------------ grouping
  function cutTree(n, merges, dist) {
    const parent = new Int32Array(2 * Math.max(n, 1));
    for (let i = 0; i < parent.length; i++) parent[i] = i;
    const find = x => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
    merges.forEach(([a, b, d], i) => { if (d <= dist) { parent[find(a)] = n + i; parent[find(b)] = n + i; } });
    return Array.from({length: n}, (_, i) => find(i));
  }
  function cut() {
    const dist = +ui.dist.value, out = [];
    for (const kind of ['method', 'defect']) {
      const T = D[kind], root = cutTree(T.n_tree, T.merges, dist), p = kind[0];
      key[kind] = T.names.map((_, i) => i < T.n_tree ? p + root[i] : p + 'n' + i);
      out.push(new Set(key[kind]).size.toLocaleString() + ' ' + kind + ' groups');
    }
    $('awdistv').textContent = dist.toFixed(3);
    $('awgroups').textContent = out.join(' · ');
  }
  const gname = (kind, k) => { const m = k.match(/^[md](\d+)$/); return m ? D[kind].gmap.get(+m[1]) : null; };

  // ------------------------------------------------------------------ links, added up at the current grouping
  function compute() {
    const kindSel = ui.kind.value === '' ? null : +ui.kind.value;
    const okItem = j => { const it = D.items[j]; return (fieldSel === null || fieldSel.has(it[3])) && (kindSel === null || it[4] === kindSel); };
    // WAAM: which group pairs the database's papers cover, and when
    const W = new Map(), wname = {method: new Map(), defect: new Map()};
    for (const [m, d, p, timing] of D.wlinks) {
      const k = key.method[m] + '>' + key.defect[d];
      let w = W.get(k); if (!w) W.set(k, w = {during: new Set(), after: new Set(), rows: []});
      (timing < 2 ? w.during : w.after).add(p); w.rows.push([m, d, p, timing]);
    }
    const nodes = new Map(), edges = new Map();
    const node = (kind, k) => { let n = nodes.get(k); if (!n) nodes.set(k, n = {key: k, kind, items: new Set(), papers: new Set(), names: new Map()}); return n; };
    for (const [m, d, j] of D.alinks) {
      if (!okItem(j)) continue;
      const km = key.method[m], kd = key.defect[d], ek = km + '>' + kd;
      let e = edges.get(ek); if (!e) edges.set(ek, e = {key: ek, s: km, t: kd, items: new Set(), pairs: new Map(), fields: new Map()});
      e.items.add(j); const pk = D.method.names[m] + ' → ' + D.defect.names[d]; e.pairs.set(pk, (e.pairs.get(pk) || 0) + 1);
      const nm = node('method', km), nd = node('defect', kd);
      nm.items.add(j); nd.items.add(j);
      nm.names.set(m, (nm.names.get(m) || 0) + 1); nd.names.set(d, (nd.names.get(d) || 0) + 1);
    }
    let E = [...edges.values()].filter(e => e.items.size >= +ui.min.value);
    for (const e of E) {
      const w = W.get(e.key); e.w = w || null;
      e.status = !w ? 'gap' : w.during.size ? 'done' : 'post';
      e.size = e.items.size;
    }
    if (ui.show.value === 'gp') E = E.filter(e => e.status !== 'done');
    else if (ui.show.value === 'g') E = E.filter(e => e.status === 'gap');
    if (ui.waam.checked && ui.show.value === 'all') {     // what WAAM papers do that no adjacent item shows
      for (const [k, w] of W) {
        const papers = new Set([...w.during, ...w.after]);
        if (edges.has(k) || papers.size < +ui.min.value) continue;
        const [s, t] = k.split('>');
        const e = {key: k, s, t, items: new Set(), pairs: new Map(), w, status: 'waam', size: papers.size};
        for (const [m, d] of w.rows) { const pk = D.method.names[m] + ' → ' + D.defect.names[d]; e.pairs.set(pk, (e.pairs.get(pk) || 0) + 1);
          node('method', s).names.set(m, (node('method', s).names.get(m) || 0)); node('defect', t).names.set(d, (node('defect', t).names.get(d) || 0)); }
        papers.forEach(p => { node('method', s).papers.add(p); node('defect', t).papers.add(p); });
        E.push(e);
      }
    }
    // focus: the focus group and the links touching it
    let fkey = null;
    if (focus) { const [kind, i] = focus; fkey = key[kind][i]; E = E.filter(e => e.s === fkey || e.t === fkey); }
    const keep = new Set(); E.forEach(e => { keep.add(e.s); keep.add(e.t); });
    const N = [];
    for (const k of keep) {
      const n = nodes.get(k); if (!n) continue;
      const T = D[n.kind];
      // every name in the group, with its items (all of them, not just the visible ones) and WAAM papers
      const members = [];
      T.names.forEach((_, i) => { if (key[n.kind][i] === k) members.push(i); });
      members.sort((a, b) => (T.counts[b] + T.waam[b]) - (T.counts[a] + T.waam[a]));
      const waamPapers = members.reduce((s, i) => s + T.waam[i], 0);
      const g = gname(n.kind, k);
      N.push({key: k, kind: n.kind, members, gname: g, label: g || T.names[members[0]], waam: waamPapers,
              size: Math.max(n.items.size, n.papers.size), focus: k === fkey});
    }
    return {nodes: N, edges: E};
  }

  // ------------------------------------------------------------------ drawing
  const svg = d3.select('#awsvg'), zoomLayer = svg.append('g');
  const linkLayer = zoomLayer.append('g'), nodeLayer = zoomLayer.append('g');
  let zoomK = 1, userZoomed = false;
  const zoom = d3.zoom().scaleExtent([0.15, 6]).on('zoom', ev => {
    zoomLayer.attr('transform', ev.transform);
    if (ev.sourceEvent) userZoomed = true;
    if (Math.abs(ev.transform.k - zoomK) > 0.05) { zoomK = ev.transform.k; labels(); }
  });
  svg.call(zoom).on('dblclick.zoom', null).on('dblclick', () => { userZoomed = false; fit(); });
  const width = () => $('awsvg').clientWidth, height = () => $('awsvg').clientHeight;
  const colX = kind => width() * (kind === 'method' ? 0.3 : 0.7);
  function fit() {
    if (!view.nodes.length) return;
    const pad = 40, xs = view.nodes.map(n => n.x), ys = view.nodes.map(n => n.y);
    const x0 = Math.min(...xs) - pad - 160, x1 = Math.max(...xs) + pad + 160, y0 = Math.min(...ys) - pad, y1 = Math.max(...ys) + pad;
    const kk = Math.min(2, Math.max(0.15, Math.min(width() / (x1 - x0), (height() - 40) / (y1 - y0))));
    svg.transition().duration(400).call(zoom.transform, d3.zoomIdentity.translate((width() - kk * (x0 + x1)) / 2, 34 + (height() - 40 - kk * (y0 + y1)) / 2).scale(kk));
  }
  const sim = d3.forceSimulation().alphaDecay(0.05).velocityDecay(0.45)
    .force('charge', d3.forceManyBody().strength(-60).distanceMax(250))
    .force('link', d3.forceLink().id(d => d.key).strength(0.03))
    .force('y', d3.forceY().strength(0.03)).on('tick', tick)
    .on('end', () => { if (!userZoomed) fit(); });
  const radius = n => Math.min(24, 3 + 1.6 * Math.sqrt(n.size));
  const fill = n => n.kind === 'defect' ? DEFECT : n.waam ? METHOD_KNOWN : METHOD_NEW;
  let nodeSel = nodeLayer.selectAll('g'), linkSel = linkLayer.selectAll('path');
  const byKey = k => view.index && view.index.get(k);
  const label = k => (byKey(k) || {label: k}).label;

  function render() {
    view = compute();
    view.index = new Map(view.nodes.map(n => [n.key, n]));
    const before = new Map(sim.nodes().map(o => [o.key, o])), H = height();
    for (const n of view.nodes) {
      const old = before.get(n.key);
      if (old) { n.x = old.x; n.y = old.y; continue; }
      const seen = n.members.map(i => pos.get(n.kind + i)).filter(Boolean);
      n.x = colX(n.kind) + (Math.random() - 0.5) * 30;
      n.y = seen.length ? d3.mean(seen, p => p.y) : H * (0.1 + 0.8 * Math.random());
    }
    [...view.nodes].sort((a, b) => b.size - a.size).forEach((n, i) => { n.rank = i; });
    view.edges.sort((a, b) => ORDER[b.status] - ORDER[a.status]);        // gaps drawn on top
    linkSel = linkSel.data(view.edges, e => e.key).join('path').attr('fill', 'none')
      .attr('stroke', e => STATUS[e.status].col).attr('stroke-dasharray', e => STATUS[e.status].dash)
      .attr('stroke-width', e => Math.min(10, 0.8 + 1.2 * Math.sqrt(e.size)))
      .attr('stroke-opacity', e => e.status === 'done' || e.status === 'waam' ? 0.35 : 0.7)
      .style('cursor', 'pointer').on('click', (ev, e) => { ev.stopPropagation(); safely(() => showEdge(e)); })
      .on('mouseenter', (ev, e) => tip(ev, '<b>' + esc(label(e.s)) + ' → ' + esc(label(e.t)) + '</b><br>' +
        (e.status === 'waam' ? plural(e.size, 'WAAM paper') : plural(e.size, 'item')) + ' · ' + STATUS[e.status].text))
      .on('mouseleave', () => tip());
    linkSel.order();
    nodeSel = nodeSel.data(view.nodes, n => n.key).join(enter => {
      const g = enter.append('g').style('cursor', 'pointer');
      g.append('circle'); g.append('text').attr('class', 'cnt'); g.append('text').attr('class', 'lbl');
      return g;
    });
    nodeSel.select('circle').attr('r', radius).attr('fill', fill)
      .attr('fill-opacity', n => n.members.length > 1 ? 0.6 : 0.9)
      .attr('stroke', n => n.focus ? 'var(--accent)' : n.members.length > 1 ? fill(n) : 'var(--panel)')
      .attr('stroke-width', n => n.focus ? 4 : n.members.length > 1 ? Math.min(6, 1.5 + Math.log2(n.members.length)) : 1.5);
    nodeSel.select('.cnt').text(n => n.members.length > 1 && radius(n) >= 9 ? n.members.length : '');
    nodeSel.select('.lbl').text(n => n.label).attr('text-anchor', n => n.kind === 'method' ? 'end' : 'start')
      .attr('dx', n => (radius(n) + 4) * (n.kind === 'method' ? -1 : 1)).attr('dy', 4);
    nodeSel.on('click', (ev, n) => { ev.stopPropagation(); safely(() => showNode(n)); })
      .on('mouseenter', (ev, n) => { highlight(n.key); tip(ev, '<b>' + esc(n.label) + '</b><br>' + nodeLine(n)); })
      .on('mouseleave', () => { highlight(null); tip(); })
      .call(d3.drag().on('start', (ev, n) => { if (!ev.active) sim.alphaTarget(0.2).restart(); n.fx = n.x; n.fy = n.y; })
        .on('drag', (ev, n) => { n.fy = ev.y; n.fx = ev.x; })
        .on('end', (ev, n) => { if (!ev.active) sim.alphaTarget(0); n.fx = null; n.fy = null; }));
    labels();
    sim.nodes(view.nodes);
    sim.force('link').links(view.edges.map(e => ({source: e.s, target: e.t})));
    sim.force('x', d3.forceX(n => colX(n.kind)).strength(0.9));
    sim.force('y').y(H / 2);
    sim.force('collide', d3.forceCollide(n => radius(n) + 3));
    sim.alpha(0.7).restart();
    const counts = {gap: 0, post: 0, done: 0, waam: 0}; view.edges.forEach(e => counts[e.status]++);
    $('awstats').textContent = 'showing ' + plural(view.nodes.length, 'node') + ' · ' + counts.gap + ' gaps, '
      + counts.post + ' after the build only, ' + counts.done + ' already in WAAM' + (counts.waam ? ', ' + counts.waam + ' WAAM only' : '');
    ui.clear.hidden = !focus;
    const again = selected && selected.kind && view.nodes.find(n => n.kind === selected.kind && n.members.includes(selected.i));
    if (again) showNode(again); else if (!selected || selected.gaps) showGaps();
  }
  const nodeLine = n => (n.kind === 'method' ? 'method' : 'defect') + ' · ' + plural(n.size, 'item')
    + (n.members.length > 1 ? ' · ' + n.members.length + ' names grouped' : '')
    + (n.kind === 'method' ? (n.waam ? ' · used in ' + plural(n.waam, 'WAAM paper') : ' · <b>not used in any WAAM paper</b>') : '');

  function tick() {
    nodeSel.attr('transform', n => `translate(${n.x},${n.y})`);
    linkSel.attr('d', e => {
      const s = byKey(e.s), t = byKey(e.t); if (!s || !t) return null;
      const mx = (s.x + t.x) / 2;
      return `M${s.x + radius(s)},${s.y} C${mx},${s.y} ${mx},${t.y} ${t.x - radius(t)},${t.y}`;
    });
    for (const n of view.nodes) for (const i of n.members) pos.set(n.kind + i, {x: n.x, y: n.y});
  }
  function labels(hover) {
    const shown = 40 * zoomK * zoomK;
    nodeSel.select('.lbl').style('display', n => n.rank < shown || n.focus || (hover && hover.has(n.key)) ? null : 'none');
  }
  function highlight(k) {
    if (!k) { linkSel.attr('stroke-opacity', e => e.status === 'done' || e.status === 'waam' ? 0.35 : 0.7); nodeSel.style('opacity', 1); labels(); return; }
    const near = new Set([k]);
    view.edges.forEach(e => { if (e.s === k) near.add(e.t); if (e.t === k) near.add(e.s); });
    labels(near);
    linkSel.attr('stroke-opacity', e => e.s === k || e.t === k ? 0.95 : 0.06);
    nodeSel.style('opacity', n => near.has(n.key) ? 1 : 0.2);
  }
  function tip(ev, html) {
    const t = $('awtip');
    if (!ev) { t.hidden = true; return; }
    const box = $('awsvg').getBoundingClientRect();
    t.innerHTML = html; t.hidden = false;
    t.style.left = Math.min(ev.clientX - box.left + 14, box.width - 300) + 'px'; t.style.top = (ev.clientY - box.top + 12) + 'px';
  }

  // ------------------------------------------------------------------ the side panel
  const panel = $('awpanel');
  function safely(f) {
    try { f(); } catch (err) { console.error(err); panel.innerHTML = '<p class="note">Couldn\'t show this: ' + esc(err.message) + '. Reload the page.</p>'; }
  }
  const edgeRow = (e, other) => `<li><button class="linkbtn" data-edge="${esc(e.key)}">${esc(label(other))}</button>
    <span class="note">${e.status === 'waam' ? plural(e.size, 'WAAM paper') : plural(e.size, 'item')}</span> <span class="awst ${e.status}">${{gap: 'gap', post: 'after build only', done: 'in WAAM', waam: 'WAAM only'}[e.status]}</span></li>`;
  function bindEdges() { panel.querySelectorAll('[data-edge]').forEach(b => b.onclick = () => showEdge(view.edges.find(e => e.key === b.dataset.edge))); }

  function showGaps() {
    selected = {gaps: true};
    const gaps = view.edges.filter(e => e.status === 'gap').sort((a, b) => b.size - a.size);
    const post = view.edges.filter(e => e.status === 'post').sort((a, b) => b.size - a.size);
    const newMethods = view.nodes.filter(n => n.kind === 'method' && !n.waam).sort((a, b) => b.size - a.size);
    const list = es => '<ul>' + es.slice(0, 15).map(e => `<li><button class="linkbtn" data-edge="${esc(e.key)}">${esc(label(e.s))} → ${esc(label(e.t))}</button> <span class="note">${plural(e.size, 'item')}</span></li>`).join('') + '</ul>';
    panel.innerHTML = `<h3>The biggest gaps</h3><p class="note">At this grouping and these filters. A gap is a method used on a defect in
      the adjacent fields that no WAAM paper in your database uses on that defect. They're only as good as the tags and the
      grouping: click one to see the items and check.</p>`
      + (gaps.length ? list(gaps) : '<p class="note">No gaps with these settings.</p>')
      + (post.length ? `<h3>Used in WAAM, but only after the build</h3><p class="note">Candidates for moving into the build: the adjacent fields use them, WAAM papers only inspect afterwards.</p>` + list(post) : '')
      + (newMethods.length ? `<h3>Methods no WAAM paper uses</h3><ul>` + newMethods.slice(0, 15).map(n => `<li><button class="linkbtn" data-node="${esc(n.key)}">${esc(n.label)}</button> <span class="note">${plural(n.size, 'item')}</span></li>`).join('') + '</ul>' : '');
    bindEdges();
    panel.querySelectorAll('[data-node]').forEach(b => b.onclick = () => showNode(view.nodes.find(n => n.key === b.dataset.node)));
  }

  function showNode(n) {
    if (!n) return;
    selected = {kind: n.kind, i: n.members[0]};
    const T = D[n.kind], lead = T.names[n.members[0]];
    const mine = view.edges.filter(e => e.s === n.key || e.t === n.key).sort((a, b) => ORDER[a.status] - ORDER[b.status] || b.size - a.size);
    // every reference tagged with a name in this group (with the field and kind filters), and the WAAM papers
    const mem = new Set(n.members), col = n.kind === 'method' ? 8 : 9;
    const refs = D.items.filter(it => itemOk(it) && it[col].some(i => mem.has(i))).sort(byUseful);
    const wp = new Map();
    for (const [m, d, p, t] of D.wlinks) if (mem.has(n.kind === 'method' ? m : d)) {
      let x = wp.get(p); if (!x) wp.set(p, x = new Set()); x.add(t); }
    const wpapers = [...wp.entries()].sort((a, b) => (D.papers[b[0]][3] || 0) - (D.papers[a[0]][3] || 0));
    const refsHtml = `<details class="awrefs" open><summary><b>References</b> <span class="note">${plural(refs.length, 'adjacent item')}${refs.length ? '' : ' with these filters'}</span></summary>${refs.slice(0, 150).map(itemHtml).join('')}${refs.length > 150 ? '<p class="note">and ' + (refs.length - 150) + ' more</p>' : ''}</details>`
      + (wpapers.length ? `<details class="awrefs"><summary><b>WAAM papers in your database</b> <span class="note">${plural(wpapers.length, 'paper')}</span></summary><ul>${wpapers.slice(0, 150).map(([p, ts]) => paperHtml(p, ts)).join('')}</ul>${wpapers.length > 150 ? '<p class="note">and ' + (wpapers.length - 150) + ' more</p>' : ''}</details>` : '');
    const names = n.members.slice(0, 80).map(i => `<li>${esc(T.names[i])} <span class="note">${T.counts[i] ? plural(T.counts[i], 'item') : ''}${T.counts[i] && T.waam[i] ? ' · ' : ''}${T.waam[i] ? '<b>' + plural(T.waam[i], 'WAAM paper') + '</b>' : ''}</span>${n.members.length > 1 ?
      ` <button class="split" data-split="${i}" title="Split this name off: it will never share a group with “${esc(i === n.members[0] ? T.names[n.members[1]] : lead)}”">✕ split off</button>` : ''}</li>`).join('');
    panel.innerHTML = `<h3>${esc(n.label)}</h3><p class="note">${nodeLine(n)}${n.gname ? ' · group named by Claude Haiku' : ''}</p>
      <button type="button" class="ghost" id="awfocusbtn">Focus on this</button> <button type="button" class="linkbtn" id="awgapsbtn">back to the gaps</button>
      <div class="cwmerge"><input type="text" id="awmergewith" list="aw${n.kind}names" placeholder="merge with: another ${n.kind}…" aria-label="Merge with another name"><button type="button" class="ghost" id="awmergebtn">Merge</button></div>
      ${refsHtml}
      ${mine.length ? `<p><b>${n.kind === 'method' ? 'Used on' : 'Found with'}</b> <span class="note">${plural(mine.length, 'node')} on the graph</span></p><ul>` + mine.map(e => edgeRow(e, e.s === n.key ? e.t : e.s)).join('') + '</ul>' : ''}
      <p><b>${n.members.length > 1 ? n.members.length + ' names grouped here' : 'Name'}</b></p><ul>${names}</ul>
      ${n.members.length > 80 ? '<p class="note">and ' + (n.members.length - 80) + ' more</p>' : ''}`;
    bindEdges();
    $('awfocusbtn').onclick = () => setFocus([n.kind, n.members[0]]);
    $('awgapsbtn').onclick = showGaps;
    panel.querySelectorAll('[data-split]').forEach(b => b.onclick = () => {
      const i = +b.dataset.split, other = i === n.members[0] ? T.names[n.members[1]] : lead;
      fix(n.kind, 'apart', [T.names[i], other], 'Split off “' + T.names[i] + '”');
    });
    $('awmergebtn').onclick = () => {
      const v = $('awmergewith').value.trim().toLowerCase(), hit = T.names.find(x => x === v);
      if (!hit) { alert('Pick a ' + n.kind + ' from the list (start typing to see them).'); return; }
      fix(n.kind, 'together', [lead, hit], 'Merged “' + hit + '” into “' + n.label + '”');
    };
  }

  const itemHtml = it => `<div class="ev"><a href="${esc(it[2] || '#')}" target="_blank" rel="noopener">${esc(it[1])}</a>
       <div class="note">${esc(D.fields[it[3]])} · ${esc(D.kinds[it[4]])}${it[5] ? ' · ' + it[5] : ''}${it[6] === 1 ? ` · <a href="/adjacent/file/${it[0]}" target="_blank" rel="noopener">PDF</a>` : it[6] === 2 ? ` · <a href="/adjacent/file/${it[0]}" target="_blank" rel="noopener">page text</a>` : ''}${it[7] === 1 ? ' · marked useful' : ''}
       · <a href="/adjacent?q=${encodeURIComponent(it[1].slice(0, 60))}">in the list</a></div></div>`;
  const byUseful = (a, b) => (b[7] - a[7]) || ((b[5] || 0) - (a[5] || 0));
  const itemOk = it => (fieldSel === null || fieldSel.has(it[3])) && (ui.kind.value === '' || it[4] === +ui.kind.value);
  const paperHtml = (p, timings, pairs) => { const P = D.papers[p], T = ['in situ', 'between layers', 'after the build'];
    return `<li><a href="/paper/${encodeURIComponent(P[1])}">${esc(P[2] || P[1])}</a> <span class="note">${P[3] || ''}${timings.size ? ' · ' + [...timings].sort().map(t => T[t]).join(', ') : ''}${pairs ? ' · ' + esc(pairs) : ''}</span></li>`; };

  function showEdge(e) {
    if (!e) return;
    selected = null;
    const wrows = e.w ? [...new Map(e.w.rows.map(r => [r[2] + ':' + r[3], r])).values()] : [];
    const byPaper = new Map(); wrows.forEach(([m, d, p, t]) => { let x = byPaper.get(p); if (!x) byPaper.set(p, x = {t: new Set(), pairs: new Set()}); x.t.add(t); x.pairs.add(D.method.names[m] + ' → ' + D.defect.names[d]); });
    const waam = [...byPaper.entries()].slice(0, 40).map(([p, x]) => paperHtml(p, x.t, [...x.pairs].join('; '))).join('');
    const pairs = [...e.pairs.entries()].sort((a, b) => b[1] - a[1]).slice(0, 12).map(([pk, c]) => `<li>${esc(pk)} <span class="note">${c}</span></li>`).join('');
    const items = [...e.items].map(j => D.items[j]).sort(byUseful).map(itemHtml).join('');
    panel.innerHTML = `<h3>${esc(label(e.s))} → ${esc(label(e.t))}</h3>
      <p><span class="awst ${e.status}">${STATUS[e.status].text}</span></p>
      <button type="button" class="linkbtn" id="awgapsbtn">back to the gaps</button>
      ${e.status !== 'waam' ? `<p><b>As the items name it</b></p><ul>${pairs}</ul>` : `<ul>${pairs}</ul>`}
      ${waam ? `<p><b>In WAAM papers</b> <span class="note">${plural(byPaper.size, 'paper')}</span></p><ul>${waam}</ul>` : ''}
      ${items ? `<p><b>Adjacent items</b> <span class="note">${plural(e.items.size, 'item')}</span></p>${items}` : ''}`;
    $('awgapsbtn').onclick = showGaps;
  }

  function setFocus(f) {
    focus = f; ui.find.value = f ? D[f[0]].names[f[1]] : ''; userZoomed = false; render();
    const n = view.nodes.find(x => x.focus); if (n) showNode(n);
  }

  // ------------------------------------------------------------------ fixes and rebuilding
  async function fix(tree, kind, names, what) {
    const body = new URLSearchParams({tree, kind}); names.forEach(x => body.append('name', x));
    const r = await (await fetch('/adjacent/graph/fix', {method: 'POST', body})).json();
    if (r.error) { alert(r.error); return; }
    rebuild(what);
  }
  async function rebuild(what) {
    $('awbuildmsg').textContent = (what ? what + '. ' : '') + 'Regrouping… (about 10 seconds)'; $('awrebuild').disabled = true;
    try {
      const j = await (await fetch('/jobs', {method: 'POST', body: new URLSearchParams({action: 'adjgraph'})})).json();
      if (j.error) throw new Error(j.error);
      for (let t = 0; t < 600; t++) {
        await new Promise(r => setTimeout(r, 1000));
        const s = await (await fetch('/jobs/' + j.id)).json();
        if (!['queued', 'running'].includes(s.status)) { if (s.status !== 'done') throw new Error((s.log || []).slice(-1)[0] || s.status); break; }
      }
      await load();
      $('awbuildmsg').textContent = (what ? what + '. ' : '') + 'Groups rebuilt.';
    } catch (err) { $('awbuildmsg').textContent = 'Rebuilding failed: ' + err.message; }
    $('awrebuild').disabled = false;
  }
  function showFixes() {
    const lines = [];
    for (const kind of ['method', 'defect']) for (const how of ['together', 'apart']) for (const g of D.fixes[kind][how])
      lines.push(`<li>${g.map(esc).join(how === 'together' ? ' + ' : ' ✕ ')} <span class="note">${kind}</span> <button class="linkbtn" data-fix="${esc(JSON.stringify([kind, how, g]))}">remove</button></li>`);
    $('awfixcount').textContent = lines.length ? '(' + lines.length + ')' : '(none yet)';
    $('awfixlist').innerHTML = lines.length ? '<ul>' + lines.join('') + '</ul>' : '';
    $('awfixlist').querySelectorAll('[data-fix]').forEach(b => b.onclick = async () => {
      const [kind, how, g] = JSON.parse(b.dataset.fix), body = new URLSearchParams({tree: kind, kind: how, remove: '1'});
      g.forEach(x => body.append('name', x));
      await fetch('/adjacent/graph/fix', {method: 'POST', body}); rebuild('Removed a fix');
    });
  }
  $('awrebuild').onclick = () => rebuild('');

  // ------------------------------------------------------------------ controls
  function fieldsDrop() {
    const saved = store.get('fields', null);
    fieldSel = saved === null ? null : new Set(saved.map(f => D.fields.indexOf(f)).filter(i => i >= 0));
    const n = D.fields.map((_, i) => D.items.filter(it => it[3] === i).length);
    $('awfieldlist').innerHTML = D.fields.map((f, i) => `<label><input type="checkbox" data-field="${i}" ${fieldSel === null || fieldSel.has(i) ? 'checked' : ''}> ${esc(f)} <span class="note">${n[i]}</span></label>`).join('');
    $('awfieldlist').querySelectorAll('[data-field]').forEach(b => b.onchange = () => {
      const on = [...$('awfieldlist').querySelectorAll('[data-field]')].filter(x => x.checked).map(x => +x.dataset.field);
      setFields(on.length === D.fields.length ? null : new Set(on));
    });
    fieldSum();
  }
  function setFields(sel) {
    fieldSel = sel; store.set('fields', sel === null ? null : [...sel].map(i => D.fields[i]));
    $('awfieldlist').querySelectorAll('[data-field]').forEach(x => { x.checked = sel === null || sel.has(+x.dataset.field); });
    fieldSum(); render();
  }
  function fieldSum() {
    $('awfieldsum').textContent = fieldSel === null ? 'All fields' : fieldSel.size === 0 ? 'No fields'
      : fieldSel.size <= 2 ? [...fieldSel].map(i => D.fields[i]).join(', ') : fieldSel.size + ' fields';
  }
  $('awfieldall').onclick = () => setFields(null);
  $('awfieldnone').onclick = () => setFields(new Set());
  document.addEventListener('click', ev => { const d = $('awfielddrop'); if (d.open && !d.contains(ev.target)) d.open = false; });
  const minText = () => { $('awminv').textContent = plural(+ui.min.value, 'item'); };
  ui.dist.addEventListener('input', () => { store.set('dist', +ui.dist.value); cut(); render(); });
  ui.min.addEventListener('input', () => { minText(); store.set('min', +ui.min.value); render(); });
  ui.show.addEventListener('change', () => { store.set('show', ui.show.value); render(); });
  ui.kind.addEventListener('change', () => { store.set('kind', ui.kind.value); render(); });
  ui.waam.addEventListener('change', () => { store.set('waam', ui.waam.checked); render(); });
  ui.find.addEventListener('change', () => {
    const v = ui.find.value.trim().toLowerCase();
    for (const kind of ['method', 'defect']) { const i = D[kind].names.indexOf(v); if (i >= 0) { setFocus([kind, i]); return; } }
  });
  ui.clear.addEventListener('click', () => setFocus(null));
  svg.on('click', () => highlight(null));
  window.addEventListener('resize', () => { userZoomed = false; render(); });

  async function load() {
    D = await (await fetch('/adjacent/graph/data.json')).json();
    // each item's method and defect names (older data only has them through alinks: rebuild them from there)
    D.items.forEach(it => { if (!Array.isArray(it[8])) { it[8] = []; it[9] = []; } });
    if (!D.items.some(it => it[8].length)) for (const [m, d, j] of D.alinks) {
      const it = D.items[j]; if (!it[8].includes(m)) it[8].push(m); if (!it[9].includes(d)) it[9].push(d); }
    for (const kind of ['method', 'defect']) {
      const T = D[kind]; T.gmap = new Map(T.gnames.map(([i, n]) => [T.n_tree + i, n]));
      const list = $('aw' + kind + 'names'); list.innerHTML = '';
      T.names.forEach(n => { const o = document.createElement('option'); o.value = n; list.appendChild(o); });
    }
    const all = $('awallnames'); all.innerHTML = '';
    [...D.method.names, ...D.defect.names].forEach(n => { const o = document.createElement('option'); o.value = n; all.appendChild(o); });
    fieldsDrop(); showFixes(); minText(); cut(); render();
  }
  ui.kind.innerHTML = '<option value="">Any kind</option>';
  load().then(() => { ui.kind.innerHTML = '<option value="">Any kind</option>' + D.kinds.map((k, i) => `<option value="${i}">${esc(k)}s</option>`).join(''); ui.kind.value = store.get('kind', ''); render(); });
})();
