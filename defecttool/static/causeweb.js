// The Cause web tab: two views of the cause chains.
//  - "Causes → defects": causes and defects as a directed network, grouped live by a slider.
//  - "Defect → defect": only defects, with an arrow where one leads to another (directly, or through a mechanism).
// Data (/causes/data.json): names (the merge tree's leaves first, then names added since the last build, then
// defects), merges [[a, b, distance, size]], links [[src, dst, state, paper, grounded, fact]], papers {id: [level,
// wire_beam]}, dnames / ddgroup / dlinks [[a, b, paper, fact, direct, grounded]] for the defect view.
// Everything below (grouping, filtering, adding links up) happens here, so the controls are instant.
(function () {
  const TYPES = ['process parameter', 'condition or material', 'mechanism', 'defect', 'consequence'];
  const TYPE_COL = ['var(--pie-7)', 'var(--pie-4)', 'var(--pie-3)', 'var(--ink)', 'var(--pie-2)'];
  const STATE = ['more of it', 'less of it', 'its presence'];
  const STATE_COL = ['var(--pie-8)', 'var(--pie-1)', 'var(--muted)'];
  const MARK = STATE_COL.concat(['var(--line)', 'var(--ink)', 'var(--pie-2)']);   // arrowheads: states, mixed, defect view, consequence
  const COLX = [0.07, 0.27, 0.48, 0.68, 0.88];
  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  const store = {
    get(k, d) { try { const v = localStorage.getItem('cw.' + k); return v === null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem('cw.' + k, JSON.stringify(v)); } catch (_) {} },
  };
  const ui = {
    dist: $('cwdist'), min: $('cwmin'), level: $('cwlevel'), dgroups: $('cwdgroups'), grounded: $('cwgrounded'),
    beam: $('cwbeam'), find: $('cwfind'), steps: $('cwsteps'), clear: $('cwclear'), source: $('cwsource'),
  };
  ui.source.value = store.get('source', 'all');
  ui.conseq = $('cwconseq');                            // show what the defects result in (consequence reading)
  if (ui.conseq) ui.conseq.checked = store.get('conseq', true);
  const conseqOn = () => !ui.conseq || ui.conseq.checked;
  ui.unsup = $('cwunsup');                              // leave out links the support check found unsupported
  if (ui.unsup) ui.unsup.checked = store.get('unsup', true);
  ui.ends = $('cwends');                                 // defect view: lay out left to right, ending in final forms
  if (ui.ends) ui.ends.checked = store.get('ends', false);
  const endsOn = () => mode === 'defects' && ui.ends && ui.ends.checked;
  let mode = store.get('mode', 'causes') === 'defects' ? 'defects' : 'causes';
  const MIN_DEFAULT = {causes: 3, defects: 1};
  ui.dist.value = store.get('dist', 0.15); ui.level.value = store.get('level', '1');
  ui.dgroups.checked = store.get('dgroups', false); ui.grounded.checked = store.get('grounded', false);
  ui.beam.checked = window.CW_BEAM; ui.steps.value = store.get('steps', '2');
  const hidden = new Set(store.get('hidden', []));      // defects hidden in the defect view
  let focus = null;                                       // a name; its group is the focus

  let D, groupOf, view = {nodes: [], edges: []};
  const pos = new Map();             // name -> {x, y}: where each name's node last stood, so groups stay put
  const nm = i => mode === 'defects' ? (i < D.dnames.length ? D.dnames[i] : D.cnames[i - D.dnames.length]) : D.names[i];
  const allNames = () => mode === 'defects' ? D.dnames : D.names;

  // ------------------------------------------------------------------ grouping and filtering
  // one tree cut at `dist`: leaf index -> root (the root is the leaf itself, or n + the merge that made its group)
  function cutTree(n, merges, dist) {
    const parent = new Int32Array(2 * Math.max(n, 1));
    for (let i = 0; i < parent.length; i++) parent[i] = i;
    const find = x => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
    merges.forEach(([a, b, d], i) => { if (d <= dist) { parent[find(a)] = n + i; parent[find(b)] = n + i; } });
    return Array.from({length: n}, (_, i) => find(i));
  }
  // name index -> group key, for both trees cut at `dist`: causes ('g'), defects ('e', or the Defect x sensor group
  // 'D:' when "group defects" is ticked); names added since the last build stay on their own
  function cut(dist) {
    const n = D.n_tree, nd = D.n_dtree, off = D.d_off;
    const croot = cutTree(n, D.merges, dist), droot = cutTree(nd, D.dmerges || [], dist);
    const key = new Array(D.names.length);
    for (let i = 0; i < D.names.length; i++) {
      if (i < n) key[i] = 'g' + croot[i];
      else if (D.types[i] !== 3) key[i] = 'n' + i;
      else if (ui.dgroups.checked) key[i] = 'D:' + (D.dgroup[i] || 'Other');
      else key[i] = i >= off && i < off + nd ? 'e' + droot[i - off] : 'd' + i;
    }
    const cg = new Set(croot).size + D.n_new, dg = new Set(droot).size;
    $('cwgroups').textContent = cg.toLocaleString() + ' cause groups of ' + (n + D.n_new).toLocaleString()
      + (ui.dgroups.checked ? ' · defects in Defect × sensor groups' : ' · ' + dg + ' defect groups of ' + nd);
    return key;
  }
  const groupName = k => k[0] === 'g' ? D.gname.get(+k.slice(1)) : k[0] === 'e' ? D.dgname.get(+k.slice(1)) : null;

  // source: 0 a defect example's cause, 1 the full-paper reading (the authors' own results), 2 (cited or general)
  // consequences (source 3) have their own tick box, so the source menu always lets them through
  const SOURCE_OK = {all: () => true, ex: s => s === 0 || s === 3, read: s => s > 0, own: s => s === 1 || s === 3};
  // materials: null = all; otherwise a Set of family indexes. A link counts when any of its materials is picked.
  let matSel = null;
  const matOk = ms => matSel === null || ms === undefined || D.msets[ms].some(i => matSel.has(i));
  const keepPaper = (pid, gr, src, sup, ms) => {
    const p = D.papers[pid] || [3, 0];
    return !(p[0] > +ui.level.value || (ui.beam.checked && p[1]) || (ui.grounded.checked && !gr) || !SOURCE_OK[ui.source.value](src || 0)
             || (ui.unsup && ui.unsup.checked && sup === 0)) && matOk(ms);
  };
  function endName(m, i, pid) { let p = m.get(i); if (!p) m.set(i, p = new Set()); p.add(pid); }
  function addTo(nodes, k, i, pid, type) {
    let g = nodes.get(k);
    if (!g) nodes.set(k, g = {key: k, papers: new Set(), names: new Map(), types: [0, 0, 0, 0, 0]});
    g.papers.add(pid); g.types[type]++;
    let ps = g.names.get(i); if (!ps) g.names.set(i, ps = new Set()); ps.add(pid);
  }
  // the focus node's group and everything within N steps upstream or downstream of it
  function applyFocus(E, keep, fkey) {
    if (!fkey || !keep.has(fkey)) return [E, keep];
    const steps = +ui.steps.value, near = new Map([[fkey, 0]]);
    for (const dir of ['up', 'down']) {
      let front = [fkey];
      for (let k = 1; k <= steps; k++) {
        const next = [];
        for (const e of E) {
          const [from, to] = dir === 'up' ? [e.t, e.s] : [e.s, e.t];
          if (front.includes(from) && !near.has(to)) { near.set(to, k); next.push(to); }
        }
        front = next;
      }
    }
    return [E.filter(e => near.has(e.s) && near.has(e.t)), new Set(near.keys())];
  }

  function computeCauses() {
    const key = groupOf, nodes = new Map(), edges = new Map();
    for (const [s, t, st, pid, gr, fact, src, sup, ms] of D.links) {
      if (!keepPaper(pid, gr, src, sup, ms) || (src === 3 && !conseqOn())) continue;
      const ks = key[s], kt = key[t];
      if (ks === kt) continue;
      const ek = ks + '>' + kt;
      let e = edges.get(ek); if (!e) edges.set(ek, e = {key: ek, s: ks, t: kt, papers: new Set(), facts: [], st: [0, 0, 0], pairs: new Map(), sn: new Map(), tn: new Map()});
      e.papers.add(pid); e.facts.push(fact); e.st[st]++; endName(e.sn, s, pid); endName(e.tn, t, pid);
      if (D.types[t] === 4) e.cons = true;              // defect -> what it results in
      const pk = D.names[s] + ' → ' + D.names[t]; e.pairs.set(pk, (e.pairs.get(pk) || 0) + 1);
      addTo(nodes, ks, s, pid, D.types[s]); addTo(nodes, kt, t, pid, D.types[t]);
    }
    let E = [...edges.values()].filter(e => e.papers.size >= +ui.min.value), keep = new Set();
    E.forEach(e => { keep.add(e.s); keep.add(e.t); });
    const fi = focus === null ? -1 : D.names.indexOf(focus), fkey = fi >= 0 ? key[fi] : null;
    [E, keep] = applyFocus(E, keep, fkey);
    const N = [];
    for (const k of keep) {
      const g = nodes.get(k); if (!g) continue;
      const names = [...g.names.entries()].map(([i, ps]) => [i, ps.size]).sort((a, b) => b[1] - a[1]);
      const type = k.startsWith('D:') ? 3 : g.types.indexOf(Math.max(...g.types));
      const gname = groupName(k);                         // Claude's name for a group of 3+ names
      N.push({key: k, label: k.startsWith('D:') ? k.slice(2) : gname || D.names[names[0][0]], gname, names, type,
              papers: g.papers.size, focus: k === fkey});
    }
    return {nodes: N, edges: E};
  }

  function computeDefects() {
    // the same groups as the cause view: the defect tree cut by the slider (or the Defect x sensor groups)
    const keyOf = i => ui.dgroups.checked ? 'D:' + (D.ddgroup[i] || 'Other') : D.dn_idx[i] >= 0 ? groupOf[D.dn_idx[i]] : 'x' + i;
    const nodes = new Map(), edges = new Map();
    for (const [a, b, pid, fact, direct, gr, src, sup, ms] of D.dlinks) {
      if (hidden.has(D.dnames[a]) || hidden.has(D.dnames[b]) || !keepPaper(pid, gr, src, sup, ms)) continue;
      const ka = keyOf(a), kb = keyOf(b);
      if (ka === kb) continue;
      const ek = ka + '>' + kb;
      let e = edges.get(ek); if (!e) edges.set(ek, e = {key: ek, s: ka, t: kb, papers: new Set(), facts: [], st: [0, 0, 0], direct: 0, via: 0, pairs: new Map(), sn: new Map(), tn: new Map()});
      e.papers.add(pid); e.facts.push(fact); if (direct) e.direct++; else e.via++; endName(e.sn, a, pid); endName(e.tn, b, pid);
      const pk = D.dnames[a] + ' → ' + D.dnames[b] + (direct ? '' : ' (through a mechanism)');
      e.pairs.set(pk, (e.pairs.get(pk) || 0) + 1);
      addTo(nodes, ka, a, pid, 3); addTo(nodes, kb, b, pid, 3);
    }
    if (conseqOn()) for (const [a, c, pid, key, own, ms] of D.clinks || []) {
      if (hidden.has(D.dnames[a]) || !keepPaper(pid, 1, 3, 1, ms)) continue;      // source 3: the source menu doesn't apply
      const ka = keyOf(a), kc = 'c' + c, ek = ka + '>' + kc;
      let e = edges.get(ek); if (!e) edges.set(ek, e = {key: ek, s: ka, t: kc, papers: new Set(), facts: [], st: [0, 0, 0], direct: 0, via: 0, cons: true, pairs: new Map(), sn: new Map(), tn: new Map()});
      e.papers.add(pid); e.facts.push(key); e.direct++; endName(e.sn, a, pid); endName(e.tn, D.dnames.length + c, pid);
      const pk = D.dnames[a] + ' → ' + D.cnames[c]; e.pairs.set(pk, (e.pairs.get(pk) || 0) + 1);
      addTo(nodes, ka, a, pid, 3); addTo(nodes, kc, D.dnames.length + c, pid, 4);
    }
    let E = [...edges.values()].filter(e => e.papers.size >= +ui.min.value), keep = new Set();
    E.forEach(e => { keep.add(e.s); keep.add(e.t); });
    const fi = focus === null ? -1 : D.dnames.indexOf(focus), fkey = fi >= 0 ? keyOf(fi) : null;
    [E, keep] = applyFocus(E, keep, fkey);
    const N = [];
    for (const k of keep) {
      const g = nodes.get(k); if (!g) continue;
      const names = [...g.names.entries()].map(([i, ps]) => [i, ps.size]).sort((a, b) => b[1] - a[1]);
      if (k[0] === 'c') {                                 // a consequence: what the defects result in
        N.push({key: k, label: D.cnames[+k.slice(1)], group: 'consequence', colour: TYPE_COL[4], names, type: 4,
                papers: g.papers.size, focus: false});
        continue;
      }
      const group = k.startsWith('D:') ? k.slice(2) : D.ddgroup[names[0][0]] || 'Other', gname = groupName(k);
      N.push({key: k, label: k.startsWith('D:') ? group : gname || D.dnames[names[0][0]], gname, group, colour: D.gcol.get(group) || 'var(--pie-rest)',
              names, type: 3, papers: g.papers.size, focus: k === fkey});
    }
    const out = {nodes: N, edges: E};
    endsOf(out);
    return out;
  }

  // Where everything ends up: a final form is a defect that leads to no other defect among the arrows shown (a loop
  // of defects that feed each other and nothing else ends up final together). Each defect's depth is the longest
  // run of arrows from it to a final form, so the layout puts final forms on the right and starting defects on the
  // left. Every final form also gets the defects that end up there and the papers on the arrows on the way.
  function endsOf(v) {
    const keys = v.nodes.map(n => n.key), out = new Map(keys.map(k => [k, []])), inn = new Map(keys.map(k => [k, []]));
    v.edges.forEach(e => { out.get(e.s).push(e.t); inn.get(e.t).push(e.s); });
    // strongly connected components (Tarjan), so loops count as one step
    let i = 0; const idx = new Map(), low = new Map(), stack = [], on = new Set(), comp = new Map(), comps = [];
    const visit = v0 => {
      const work = [[v0, 0]]; idx.set(v0, i); low.set(v0, i); i++; stack.push(v0); on.add(v0);
      while (work.length) {
        const top = work[work.length - 1], [x, j] = top, nb = out.get(x);
        if (j < nb.length) {
          top[1]++; const y = nb[j];
          if (!idx.has(y)) { idx.set(y, i); low.set(y, i); i++; stack.push(y); on.add(y); work.push([y, 0]); }
          else if (on.has(y)) low.set(x, Math.min(low.get(x), idx.get(y)));
        } else {
          work.pop();
          if (work.length) { const p = work[work.length - 1][0]; low.set(p, Math.min(low.get(p), low.get(x))); }
          if (low.get(x) === idx.get(x)) {
            const c = []; let y; do { y = stack.pop(); on.delete(y); comp.set(y, comps.length); c.push(y); } while (y !== x);
            comps.push(c);
          }
        }
      }
    };
    keys.forEach(k => { if (!idx.has(k)) visit(k); });
    // depth: longest path to a final component, over the components (Tarjan gives them in reverse topological order)
    const cdepth = new Array(comps.length).fill(0);
    comps.forEach((c, ci) => {
      let d = 0;
      for (const x of c) for (const y of out.get(x)) if (comp.get(y) !== ci) d = Math.max(d, cdepth[comp.get(y)] + 1);
      cdepth[ci] = d;
    });
    v.maxDepth = Math.max(0, ...cdepth);
    const byKey = new Map(v.nodes.map(n => [n.key, n]));
    v.nodes.forEach(n => { n.depth = cdepth[comp.get(n.key)]; n.final = n.depth === 0 && out.get(n.key).length + inn.get(n.key).length > 0; n.loop = comps[comp.get(n.key)].length > 1; });
    v.finals = v.nodes.filter(n => n.final).map(n => {
      const up = new Set(), todo = [n.key];
      while (todo.length) for (const y of inn.get(todo.pop())) if (!up.has(y) && y !== n.key) { up.add(y); todo.push(y); }
      const papers = new Set(), direct = new Set(), into = new Map();
      v.edges.forEach(e => {
        if (up.has(e.s) && (up.has(e.t) || e.t === n.key)) e.papers.forEach(p => papers.add(p));
        if (e.t === n.key) { e.papers.forEach(p => direct.add(p)); into.set(e.s, e.papers.size); }
      });
      // the defects that lead straight here first (most papers first), then the ones further back
      const ups = [...up].map(k => byKey.get(k)).sort((a, b) => (into.get(b.key) || 0) - (into.get(a.key) || 0) || b.papers - a.papers);
      return {node: n, up: ups, into, papers: papers.size, direct: direct.size};
    }).filter(f => f.up.length).sort((a, b) => b.direct - a.direct || b.papers - a.papers);
  }

  // ------------------------------------------------------------------ drawing
  const svg = d3.select('#cwsvg'), zoomLayer = svg.append('g');
  const defs = svg.append('defs');
  MARK.forEach((c, i) => defs.append('marker').attr('id', 'cwarrow' + i)
    .attr('viewBox', '0 -4 8 8').attr('refX', 8).attr('markerWidth', 7).attr('markerHeight', 7).attr('orient', 'auto')
    .attr('markerUnits', 'userSpaceOnUse').append('path').attr('d', 'M0,-4L8,0L0,4').attr('fill', c));
  const linkLayer = zoomLayer.append('g'), nodeLayer = zoomLayer.append('g');
  // zoom: more names are labelled the closer you zoom in; double-click empty space to fit everything in view
  let zoomK = 1, userZoomed = false;
  const zoom = d3.zoom().scaleExtent([0.2, 6]).on('zoom', ev => {
    zoomLayer.attr('transform', ev.transform);
    if (ev.sourceEvent) userZoomed = true;
    if (Math.abs(ev.transform.k - zoomK) > 0.05) { zoomK = ev.transform.k; labels(); }
  });
  svg.call(zoom).on('dblclick.zoom', null).on('dblclick', () => { userZoomed = false; fit(); });
  function fit() {
    if (!view.nodes.length) return;
    const pad = 40, xs = view.nodes.map(n => n.x), ys = view.nodes.map(n => n.y);
    const top = mode === 'defects' ? $('cwdlegend').offsetHeight + 20 : 30;      // room for the legend along the top
    const x0 = Math.min(...xs) - pad, x1 = Math.max(...xs) + pad + 120, y0 = Math.min(...ys) - pad, y1 = Math.max(...ys) + pad;
    const kk = Math.min(2, Math.max(0.2, Math.min(width() / (x1 - x0), (height() - top) / (y1 - y0))));
    svg.transition().duration(400).call(zoom.transform, d3.zoomIdentity.translate((width() - kk * (x0 + x1)) / 2, top + (height() - top - kk * (y0 + y1)) / 2).scale(kk));
  }
  const sim = d3.forceSimulation().alphaDecay(0.045).velocityDecay(0.45)
    .force('charge', d3.forceManyBody().distanceMax(350))
    .force('link', d3.forceLink().id(d => d.key))
    .force('y', d3.forceY()).on('tick', tick)
    .on('end', () => { if (!userZoomed) fit(); });
  const radius = d => Math.min(26, (mode === 'defects' ? 5 : 3) + 1.5 * Math.sqrt(d.papers));
  const width = () => $('cwsvg').clientWidth, height = () => $('cwsvg').clientHeight;
  // which arrow colour: in the cause view the direction (more / less / presence, or mixed); in the defect view,
  // solid ink when a paper names the link directly, grey dashed when it only runs through a mechanism
  const edgeStyle = e => {
    if (e.cons) return 5;
    if (mode === 'defects') return e.direct ? 4 : 2;
    const m = Math.max(...e.st), top = e.st.indexOf(m);
    return m >= 0.75 * (e.st[0] + e.st[1] + e.st[2]) ? top : 3;
  };
  const dashed = e => mode === 'defects' ? !e.direct : edgeStyle(e) === 3;
  let nodeSel = nodeLayer.selectAll('g'), linkSel = linkLayer.selectAll('line');

  function render() {
    view = mode === 'defects' ? computeDefects() : computeCauses();
    view.index = new Map(view.nodes.map(n => [n.key, n]));
    const before = new Map(sim.nodes().map(o => [o.key, o]));
    const W = width(), H = height();
    // a node starts where its names last stood (merging groups don't jump), else in its column (or anywhere)
    for (const n of view.nodes) {
      const old = before.get(n.key);
      if (old) { n.x = old.x; n.y = old.y; n.vx = old.vx; n.vy = old.vy; continue; }
      const seen = n.names.map(([i]) => pos.get(mode + ':' + nm(i))).filter(Boolean);
      if (seen.length) { n.x = d3.mean(seen, p => p.x); n.y = d3.mean(seen, p => p.y); }
      else if (endsOn()) { n.x = endX(n, W); n.y = H * (0.15 + 0.7 * Math.random()); }
      else if (mode === 'defects') { n.x = W * (0.2 + 0.6 * Math.random()); n.y = H * (0.15 + 0.7 * Math.random()); }
      else { n.x = W * COLX[n.type] + (Math.random() - 0.5) * 40; n.y = H * (0.15 + 0.7 * Math.random()); }
    }
    [...view.nodes].sort((a, b) => b.papers - a.papers).forEach((n, i) => { n.rank = i; });
    linkSel = linkSel.data(view.edges, e => e.key).join('line')
      .attr('stroke', e => MARK[edgeStyle(e)])
      .attr('stroke-dasharray', e => dashed(e) ? '4 3' : null)
      .attr('stroke-width', e => Math.min(9, 0.8 + 1.1 * Math.sqrt(e.papers.size)))
      .attr('stroke-opacity', 0.55).attr('marker-end', e => 'url(#cwarrow' + edgeStyle(e) + ')')
      .style('cursor', 'pointer').on('click', (ev, e) => { ev.stopPropagation(); showEdge(e); })
      .on('mouseenter', (ev, e) => tip(ev, '<b>' + esc(label(e.s)) + ' → ' + esc(label(e.t)) + '</b><br>' + plural(e.papers.size, 'paper') + stateText(e)))
      .on('mouseleave', () => tip());
    nodeSel = nodeSel.data(view.nodes, n => n.key).join(enter => {
      const g = enter.append('g').style('cursor', 'pointer');
      g.append('circle'); g.append('text').attr('class', 'cnt'); g.append('text').attr('class', 'lbl');
      return g;
    });
    const fill = n => n.colour || TYPE_COL[n.type];
    nodeSel.select('circle').attr('r', radius).attr('fill', fill)
      .attr('fill-opacity', n => n.names.length > 1 ? 0.55 : 0.9)
      .attr('stroke', n => n.focus ? 'var(--accent)' : endsOn() && n.final ? 'var(--ink)' : n.names.length > 1 ? fill(n) : 'var(--panel)')
      .attr('stroke-width', n => n.focus ? 4 : endsOn() && n.final ? 3 : n.names.length > 1 ? Math.min(6, 1.5 + Math.log2(n.names.length)) : 1.5);
    nodeSel.select('.cnt').text(n => n.names.length > 1 && radius(n) >= 9 ? n.names.length : '');
    nodeSel.select('.lbl').text(n => n.label).style('font-weight', n => endsOn() && n.final ? 700 : null)
      .attr('text-anchor', n => n.type >= 3 ? 'start' : 'end').attr('dx', n => (radius(n) + 4) * (n.type >= 3 ? 1 : -1)).attr('dy', 4);
    nodeSel.on('click', (ev, n) => { ev.stopPropagation(); showNode(n); })
      .on('mouseenter', (ev, n) => { highlight(n.key); tip(ev, '<b>' + esc(n.label) + '</b><br>' + esc(n.group || TYPES[n.type]) + ' · ' + plural(n.papers, 'paper') + (n.names.length > 1 ? ' · ' + n.names.length + ' names grouped' : '')); })
      .on('mouseleave', () => { highlight(null); tip(); })
      .call(d3.drag().on('start', (ev, n) => { if (!ev.active) sim.alphaTarget(0.2).restart(); n.fx = n.x; n.fy = n.y; })
        .on('drag', (ev, n) => { n.fx = ev.x; n.fy = ev.y; })
        .on('end', (ev, n) => { if (!ev.active) sim.alphaTarget(0); n.fx = null; n.fy = null; }));
    labels();
    const web = mode === 'defects';
    sim.nodes(view.nodes);
    sim.force('link').links(view.edges.map(e => ({source: e.s, target: e.t}))).distance(web ? 120 : 80).strength(web ? 0.2 : 0.04);
    sim.force('charge').strength(web ? -420 : -170);
    sim.force('x', endsOn() ? d3.forceX(n => endX(n, W)).strength(0.9)
                             : web ? d3.forceX(W / 2).strength(0.04) : d3.forceX(n => W * COLX[n.type]).strength(0.9));
    sim.force('y').y(H / 2).strength(web ? 0.05 : 0.025);
    sim.force('collide', d3.forceCollide(n => radius(n) + (web ? 8 : 3)));
    sim.alpha(0.6).restart();
    const nl = view.nodes.length, el = view.edges.length;
    $('cwstats').innerHTML = 'showing ' + plural(nl, 'node') + ', ' + plural(el, 'link')
      + (web && hidden.size ? ` · ${hidden.size} defect${hidden.size === 1 ? '' : 's'} hidden <button class="linkbtn" id="cwunhide">show all</button>` : '');
    if ($('cwunhide')) $('cwunhide').onclick = () => { hidden.clear(); store.set('hidden', []); render(); };
    ui.clear.hidden = focus === null;
    if (ui.ends) ui.ends.parentElement.hidden = mode !== 'defects';
    legend();
    const again = selected && nodeWithName(selected.name);
    if (again) showNode(again);
    else if (endsOn() && focus === null) showEnds();
    else if (selected) { selected = null; panel.innerHTML = '<p class="note">That node isn\'t on the graph with these settings.</p>'; }
  }
  const endX = (n, W) => W * (view.maxDepth ? 0.86 - 0.74 * n.depth / view.maxDepth : 0.5);
  const byKey = k => view.index && view.index.get(k);
  const label = k => (byKey(k) || {label: k}).label;
  const stateText = e => {
    if (mode === 'defects') return '<br>' + (e.cons ? 'what the defect results in: ' + e.direct :
      [e.direct ? 'named directly: ' + e.direct : '', e.via ? 'through a mechanism: ' + e.via : ''].filter(Boolean).join(' · '));
    const t = e.st[0] + e.st[1] + e.st[2];
    return '<br>' + e.st.map((n, i) => n ? STATE[i] + ': ' + n : '').filter(Boolean).join(' · ') + (t !== e.papers.size ? ' (' + t + ' causes)' : '');
  };

  function tick() {
    nodeSel.attr('transform', n => `translate(${n.x},${n.y})`);
    linkSel.each(function (e) {
      const s = byKey(e.s), t = byKey(e.t); if (!s || !t) return;
      const dx = t.x - s.x, dy = t.y - s.y, d = Math.hypot(dx, dy) || 1, rs = radius(s), rt = radius(t) + 2;
      this.setAttribute('x1', s.x + dx * rs / d); this.setAttribute('y1', s.y + dy * rs / d);
      this.setAttribute('x2', t.x - dx * rt / d); this.setAttribute('y2', t.y - dy * rt / d);
    });
    for (const n of view.nodes) for (const [i] of n.names) pos.set(mode + ':' + nm(i), {x: n.x, y: n.y});
  }

  function labels(hover) {          // the biggest nodes are named; more as you zoom in; always the focus and hover
    const shown = 28 * zoomK * zoomK;
    nodeSel.select('.lbl').style('display', n => n.rank < shown || n.focus || n.type >= 3 && n.rank < shown * 2 || (hover && hover.has(n.key)) ? null : 'none');
  }
  function highlight(k) {
    if (!k) { linkSel.attr('stroke-opacity', 0.55); nodeSel.style('opacity', 1); labels(); return; }
    const near = new Set([k]);
    view.edges.forEach(e => { if (e.s === k) near.add(e.t); if (e.t === k) near.add(e.s); });
    labels(near);
    linkSel.attr('stroke-opacity', e => e.s === k || e.t === k ? 0.95 : 0.08);
    nodeSel.style('opacity', n => near.has(n.key) ? 1 : 0.25);
  }
  function tip(ev, html) {
    const t = $('cwtip');
    if (!ev) { t.hidden = true; return; }
    const box = $('cwsvg').getBoundingClientRect();
    t.innerHTML = html; t.hidden = false;
    t.style.left = Math.min(ev.clientX - box.left + 14, box.width - 300) + 'px'; t.style.top = (ev.clientY - box.top + 12) + 'px';
  }
  function legend() {
    const web = mode === 'defects';
    $('cwcols').hidden = web; $('cwdlegend').hidden = !web;
    if (!web) return;
    const groups = [...new Set(view.nodes.filter(n => n.type === 3).map(n => n.group))].sort((a, b) => (a === 'Other') - (b === 'Other') || a.localeCompare(b));
    $('cwdlegend').innerHTML = groups.map(g => `<span><span class="sw" style="background:${D.gcol.get(g) || 'var(--pie-rest)'}"></span>${esc(g)}</span>`).join('')
      + (conseqOn() ? `<span><span class="sw" style="background:${TYPE_COL[4]}"></span>consequence (what it results in)</span>` : '')
      + '<span><span class="cwkey" style="--c:var(--ink)"></span> named directly</span><span><span class="cwkey dash"></span> through a mechanism</span>'
      + (endsOn() ? '<span>· left to right: starting defects → <b>final forms</b> (ringed)</span>' : '');
  }

  // ------------------------------------------------------------------ the side panel
  const panel = $('cwpanel');
  // what the panel shows, so it can be redrawn when the graph regroups or a filter changes
  let selected = null;                                   // {name: the clicked node's main name}
  const nodeWithName = name => view.nodes.find(n => n.names.some(([i]) => nm(i) === name));
  function showNode(n) {
    selected = {name: nm(n.names[0][0])};
    const out = view.edges.filter(e => e.s === n.key).sort((a, b) => b.papers.size - a.papers.size);
    const inc = view.edges.filter(e => e.t === n.key).sort((a, b) => b.papers.size - a.papers.size);
    const dir = e => mode === 'defects' ? (e.direct ? '' : ', through a mechanism') : e.st[0] && !e.st[1] ? ', more' : e.st[1] && !e.st[0] ? ', less' : '';
    const row = (e, other) => `<li><button class="linkbtn" data-edge="${esc(e.key)}">${esc(label(other))}</button> <span class="note">${plural(e.papers.size, 'paper')}${dir(e)}</span></li>`;
    // "each name": the same links, split back into the names at the other end (and which graph node holds each)
    const byName = (edges, end) => {
      const m = new Map();
      for (const e of edges) for (const [i, ps] of e[end === 't' ? 'tn' : 'sn']) {
        let r = m.get(i); if (!r) m.set(i, r = {i, papers: new Set(), edge: e});
        ps.forEach(p => r.papers.add(p)); if (e.papers.size > r.edge.papers.size) r.edge = e;
      }
      return [...m.values()].sort((a, b) => b.papers.size - a.papers.size);
    };
    const nameRow = (r, end) => { const g = label(r.edge[end]); return `<li><button class="linkbtn" data-edge="${esc(r.edge.key)}">${esc(nm(r.i))}</button> <span class="note">${plural(r.papers.size, 'paper')}${g !== nm(r.i) ? ' · in “' + esc(g) + '”' : ''}</span></li>`; };
    const listMode = store.get('listmode', 'graph');
    const outN = byName(out, 't'), incN = byName(inc, 's');
    const lists = listMode === 'graph'
      ? (out.length ? `<p><b>Leads to</b> <span class="note">${plural(out.length, 'node')} on the graph</span></p><ul>` + out.map(e => row(e, e.t)).join('') + '</ul>' : '')
        + (inc.length ? `<p><b>Comes from</b> <span class="note">${plural(inc.length, 'node')} on the graph</span></p><ul>` + inc.map(e => row(e, e.s)).join('') + '</ul>' : '')
      : (outN.length ? `<p><b>Leads to</b> <span class="note">${plural(outN.length, 'name')}</span></p><ul>` + outN.map(r => nameRow(r, 't')).join('') + '</ul>' : '')
        + (incN.length ? `<p><b>Comes from</b> <span class="note">${plural(incN.length, 'name')}</span></p><ul>` + incN.map(r => nameRow(r, 's')).join('') + '</ul>' : '');
    const toggle = out.length + inc.length ? `<div class="cwseg" role="group" aria-label="How to list the links">
      <button type="button" data-lm="graph" class="${listMode === 'graph' ? 'on' : ''}" title="One line per node as grouped on the graph now">As grouped on the graph (${out.length + inc.length})</button>
      <button type="button" data-lm="names" class="${listMode === 'names' ? 'on' : ''}" title="One line per name, before grouping">Each name (${outN.length + incN.length})</button></div>` : '';
    const factor = n.type <= 3 && !n.key.startsWith('D:'), lead = nm(n.names[0][0]);   // can be merged and split
    const names = n.names.slice(0, 60).map(([i, c]) => `<li>${esc(nm(i))} <span class="note">${c}</span>${factor && n.names.length > 1 ?
      ` <button class="split" data-split="${i}" title="Split this name off: it will never share a group with “${esc(nm(i) === lead ? nm(n.names[1][0]) : lead)}”">✕ split off</button>` : ''}</li>`).join('');
    const canHide = mode === 'defects' && n.type === 3 && !n.key.startsWith('D:');
    panel.innerHTML = `<h3>${esc(n.label)}</h3><p class="note">${esc(n.group || TYPES[n.type])} · ${plural(n.papers, 'paper')}${n.gname ? ' · group named by Claude Haiku' : ''}</p>
      <button type="button" class="ghost" id="cwfocusbtn">Focus on this</button>
      ${canHide ? '<button type="button" class="ghost" id="cwhidebtn" title="Leave this defect out of this view (show all brings it back)">Hide this defect</button>' : ''}
      ${factor ? `<div class="cwmerge"><input type="text" id="cwmergewith" list="cwnames" placeholder="merge with: another name…" aria-label="Merge with another name"><button type="button" class="ghost" id="cwmergebtn">Merge</button></div>` : ''}
      ${toggle}${lists}
      ${n.names.length > 1 || factor ? `<p><b>${n.names.length > 1 ? n.names.length + ' names grouped here' : 'Name'}</b> <span class="note">(papers)</span></p><ul>${names}</ul>` : ''}
      ${n.names.length > 60 ? '<p class="note">and ' + (n.names.length - 60) + ' more</p>' : ''}`;
    panel.querySelectorAll('[data-edge]').forEach(b => b.onclick = () => showEdge(view.edges.find(e => e.key === b.dataset.edge)));
    panel.querySelectorAll('[data-lm]').forEach(b => b.onclick = () => { store.set('listmode', b.dataset.lm); showNode(n); });
    $('cwfocusbtn').onclick = () => setFocus(lead);
    if (canHide) $('cwhidebtn').onclick = () => { hidden.add(lead); store.set('hidden', [...hidden]); if (focus === lead) focus = null; render(); panel.innerHTML = '<p class="note">' + esc(lead) + ' is hidden in this view.</p>'; };
    panel.querySelectorAll('[data-split]').forEach(b => b.onclick = () => {
      const name = nm(+b.dataset.split), other = name === lead ? nm(n.names[1][0]) : lead;
      fix('apart', [name, other], 'Split off “' + name + '”');
    });
    if (factor) $('cwmergebtn').onclick = () => {
      const v = $('cwmergewith').value.trim(), hit = allNames().concat(D.names).find(x => x.toLowerCase() === v.toLowerCase());
      if (!hit) { alert('Pick a name from the list (start typing to see them).'); return; }
      const isDefect = x => D.dnames.includes(x) || D.types[D.names.indexOf(x)] === 3;
      if (isDefect(hit) !== (n.type === 3)) { alert(n.type === 3 ? 'Merge defects with defects.' : 'Merge causes with causes; defects are grouped separately.'); return; }
      fix('together', [lead, hit], 'Merged “' + hit + '” into “' + n.label + '”');
    };
  }

  async function showEdge(e) {
    if (!e) return;
    selected = null;
    const pairs = [...e.pairs.entries()].sort((a, b) => b[1] - a[1]).slice(0, 12)
      .map(([pk, c]) => `<li>${esc(pk)} <span class="note">${c}</span></li>`).join('');
    panel.innerHTML = `<h3>${esc(label(e.s))} → ${esc(label(e.t))}</h3><p class="note">${plural(e.papers.size, 'paper')}${stateText(e)}</p>
      <p><b>As the papers put it</b></p><ul>${pairs}</ul><p><b>The causes behind it</b></p><div id="cwev" class="note">Loading…</div>`;
    const q = new URLSearchParams(); [...new Set(e.facts)].slice(0, 200).forEach(f => q.append('fact', f));
    let ev = [];
    try { ev = await (await fetch('/causes/evidence?' + q)).json(); } catch (_) { $('cwev').textContent = 'Could not load the quotes.'; return; }
    $('cwev').outerHTML = ev.map(x => `<div class="ev"><a href="/paper/${encodeURIComponent(x.slug)}">${esc(x.title)}</a> <span class="note">${x.year || ''}</span>
      <div><b>${esc(x.defect)}:</b> ${esc(x.cause)}</div>
      <div class="chain note">${x.chain.map(l => esc(l.src) + ' <span style="color:' + STATE_COL[['high', 'low', 'present'].indexOf(l.state)] + '">(' + esc(l.state) + ')</span>').join(' → ')} → ${esc(x.chain.length ? x.chain[x.chain.length - 1].dst : '')}</div>
      ${x.quotes.map(qq => `<div class="q">“${esc(qq.quote)}” <span class="note">p. ${qq.page || '?'}${qq.found ? '' : ' · not found'}</span></div>`).join('')}</div>`).join('')
      + (e.facts.length > 200 ? '<p class="note">Showing the first 200.</p>' : '');
  }

  // ------------------------------------------------------------------ fixes: save, rebuild the groups, reload
  async function fix(kind, names, what, remove) {
    const body = new URLSearchParams({kind}); names.forEach(x => body.append('name', x)); if (remove) body.append('remove', '1');
    const r = await (await fetch('/causes/fix', {method: 'POST', body})).json();
    if (r.error) { alert(r.error); return; }
    rebuild(what);
  }
  async function rebuild(what) {
    const msg = (what ? what + '. ' : '') + 'Regrouping… (about 10 seconds)';
    panel.insertAdjacentHTML('afterbegin', '<div class="cwbusy" id="cwbusy">' + esc(msg) + '</div>');
    $('cwbuildmsg').textContent = 'Regrouping…'; $('cwrebuild').disabled = true;
    try {
      const j = await (await fetch('/jobs', {method: 'POST', body: new URLSearchParams({action: 'causegroups'})})).json();
      if (j.error) throw new Error(j.error);
      for (let t = 0; t < 300; t++) {
        await new Promise(r => setTimeout(r, 1000));
        const s = await (await fetch('/jobs/' + j.id)).json();
        if (!['queued', 'running'].includes(s.status)) { if (s.status !== 'done') throw new Error((s.log || []).slice(-1)[0] || s.status); break; }
      }
      await load();
      $('cwbuildmsg').textContent = 'Done.';
      const b = $('cwbusy'); if (b) b.textContent = (what ? what + '. ' : '') + 'Groups rebuilt.';
    } catch (err) {
      $('cwbuildmsg').textContent = 'Rebuilding failed: ' + err.message;
      const b = $('cwbusy'); if (b) b.textContent = 'Rebuilding failed: ' + err.message;
    }
    $('cwrebuild').disabled = false;
  }
  function showFixes() {
    const f = D.fixes || {together: [], apart: []}, n = f.together.length + f.apart.length;
    $('cwfixcount').textContent = n ? '(' + n + ')' : '(none yet)';
    const item = (kind, g) => `<li>${g.map(esc).join(kind === 'together' ? ' + ' : ' ✕ ')} <button class="linkbtn" data-kind="${kind}" data-names="${esc(JSON.stringify(g))}">remove</button></li>`;
    $('cwfixlist').innerHTML = (f.together.length ? '<p><b>Always together</b></p><ul>' + f.together.map(g => item('together', g)).join('') + '</ul>' : '')
      + (f.apart.length ? '<p><b>Never together</b></p><ul>' + f.apart.map(g => item('apart', g)).join('') + '</ul>' : '');
    $('cwfixlist').querySelectorAll('[data-kind]').forEach(b => b.onclick = () => fix(b.dataset.kind, JSON.parse(b.dataset.names), 'Removed a fix', true));
  }
  $('cwrebuild').onclick = () => rebuild('');

  function showEnds() {
    if (!endsOn()) return;
    selected = null;
    const f = view.finals || [];
    panel.innerHTML = `<h3>Where it ends up</h3><p class="note">A final form is a defect (or, with consequences shown, a
      consequence for the part) that leads to nothing else among the arrows shown; it is ringed and on the right. Each one lists the defects that lead to it, through any number of steps.
      One paper is enough to make a link, so raise <b>links with at least</b> to ignore one-off claims.</p>`
      + (f.length ? f.map(x => `<div class="ev"><button class="linkbtn" data-final="${esc(x.node.key)}"><b>${esc(x.node.label)}</b></button>
          <span class="note">${plural(x.direct, 'paper')} on the arrows straight in · ${x.papers} on the way · ${plural(x.up.length, 'defect')} lead${x.up.length === 1 ? 's' : ''} here${x.node.loop ? ' · part of a loop' : ''}</span>
          <div class="note">${x.up.slice(0, 12).map(u => esc(u.label) + (x.into.get(u.key) ? ' (' + x.into.get(u.key) + ')' : '')).join(', ')}${x.up.length > 12 ? ', and ' + (x.up.length - 12) + ' more' : ''}</div></div>`).join('')
        : '<p class="note">No defect leads to another with these filters.</p>');
    panel.querySelectorAll('[data-final]').forEach(b => b.onclick = () => showNode(view.nodes.find(n => n.key === b.dataset.final)));
  }

  function setFocus(name) {
    focus = name; ui.find.value = name || ''; render();
    const n = view.nodes.find(x => x.focus); if (n) showNode(n);
  }

  // ------------------------------------------------------------------ controls
  function minText() { $('cwminv').textContent = plural(+ui.min.value, 'paper'); }
  function fillNames() {
    const list = $('cwnames'); list.innerHTML = '';
    allNames().forEach(n => { const o = document.createElement('option'); o.value = n; list.appendChild(o); });
  }
  function setMode(m) {
    mode = m; store.set('mode', m); focus = null; ui.find.value = ''; selected = null;
    document.querySelectorAll('[data-cwmode]').forEach(b => b.classList.toggle('on', b.dataset.cwmode === m));
    $('cwdistwrap').hidden = false; $('cwfixes').hidden = false;
    ui.min.value = store.get('min.' + m, MIN_DEFAULT[m]); minText();
    ui.find.placeholder = m === 'defects' ? 'focus on: porosity, cracking…' : 'focus on: porosity, heat input…';
    panel.innerHTML = '<p class="note">' + (m === 'defects'
      ? 'Each arrow means one defect leads to another in the papers\' cause chains: solid when a paper names it directly, dashed when it runs through a mechanism (spatter → gas entrapment → porosity). Click a defect or an arrow for the papers and quotes.'
      : 'Click a node or an arrow to see what it groups, the papers behind it and their quotes.') + '</p>';
    userZoomed = false; fillNames(); render();
  }
  function regroup() { $('cwdistv').textContent = (+ui.dist.value).toFixed(3); groupOf = cut(+ui.dist.value); render(); }
  document.querySelectorAll('[data-cwmode]').forEach(b => b.onclick = () => setMode(b.dataset.cwmode));
  ui.dist.addEventListener('input', () => { store.set('dist', +ui.dist.value); regroup(); });
  ui.min.addEventListener('input', () => { minText(); store.set('min.' + mode, +ui.min.value); render(); });
  ui.level.addEventListener('change', () => { store.set('level', ui.level.value); render(); });
  ui.dgroups.addEventListener('change', () => { store.set('dgroups', ui.dgroups.checked); regroup(); });
  ui.grounded.addEventListener('change', () => { store.set('grounded', ui.grounded.checked); render(); });
  ui.beam.addEventListener('change', render);
  ui.source.addEventListener('change', () => { store.set('source', ui.source.value); render(); });
  if (ui.unsup) ui.unsup.addEventListener('change', () => { store.set('unsup', ui.unsup.checked); render(); });
  if (ui.conseq) ui.conseq.addEventListener('change', () => { store.set('conseq', ui.conseq.checked); userZoomed = false; render(); });
  if (ui.ends) ui.ends.addEventListener('change', () => { store.set('ends', ui.ends.checked); userZoomed = false; sim.nodes([]); render(); });
  ui.steps.addEventListener('change', () => { store.set('steps', ui.steps.value); render(); });
  ui.find.addEventListener('change', () => { const v = ui.find.value.trim(); const hit = allNames().find(x => x.toLowerCase() === v.toLowerCase()); if (hit) setFocus(hit); });
  ui.clear.addEventListener('click', () => setFocus(null));
  svg.on('click', () => { highlight(null); });
  window.addEventListener('resize', () => { userZoomed = false; render(); });

  // ------------------------------------------------------------------ the material dropdown
  function buildMaterials() {
    const saved = store.get('mats', null);                 // names, so a new material list keeps the choice
    matSel = saved === null ? null : new Set(saved.map(n => D.mats.indexOf(n)).filter(i => i >= 0));
    const papers = D.mats.map(() => new Set());
    D.links.forEach(l => D.msets[l[8]].forEach(i => papers[i].add(l[3])));
    $('cwmatlist').innerHTML = D.mats.map((m, i) => `<label><input type="checkbox" data-mat="${i}" ${matSel === null || matSel.has(i) ? 'checked' : ''}> ${esc(m)} <span class="note">${papers[i].size}</span></label>`).join('');
    $('cwmatlist').querySelectorAll('[data-mat]').forEach(b => b.onchange = () => {
      const on = [...$('cwmatlist').querySelectorAll('[data-mat]')].filter(x => x.checked).map(x => +x.dataset.mat);
      setMaterials(on.length === D.mats.length ? null : new Set(on));
    });
    matSummary();
  }
  function setMaterials(sel) {
    matSel = sel; store.set('mats', sel === null ? null : [...sel].map(i => D.mats[i]));
    $('cwmatlist').querySelectorAll('[data-mat]').forEach(x => { x.checked = sel === null || sel.has(+x.dataset.mat); });
    matSummary(); render();
  }
  function matSummary() {
    const n = matSel === null ? D.mats.length : matSel.size;
    $('cwmatsum').textContent = matSel === null ? 'All materials' : n === 0 ? 'No materials' :
      n <= 2 ? [...matSel].map(i => D.mats[i]).join(', ') : n + ' materials';
  }
  $('cwmatall').onclick = () => setMaterials(null);
  $('cwmatnone').onclick = () => setMaterials(new Set());
  document.addEventListener('click', ev => { const d = $('cwmatdrop'); if (d.open && !d.contains(ev.target)) d.open = false; });

  async function load(first) {
    D = await (await fetch('/causes/data.json')).json();
    D.gname = new Map((D.gnames || []).map(([i, n]) => [D.n_tree + i, n]));
    D.dgname = new Map((D.dgnames || []).map(([i, n]) => [D.n_dtree + i, n]));
    // defect-group colours: the groups with most defects first, in fixed palette order; "Other" stays grey
    const count = new Map(); D.ddgroup.forEach(g => count.set(g, (count.get(g) || 0) + 1));
    D.gcol = new Map([...count.keys()].filter(g => g !== 'Other').sort((a, b) => count.get(b) - count.get(a) || a.localeCompare(b))
      .map((g, i) => [g, i < 8 ? 'var(--pie-' + (i + 1) + ')' : 'var(--pie-rest)']));
    showFixes();
    buildMaterials();
    if (first) { groupOf = cut(+ui.dist.value); $('cwdistv').textContent = (+ui.dist.value).toFixed(3); setMode(mode); }
    else regroup();                  // after a rebuild: keep the view, focus and panel
  }
  load(true);
})();
