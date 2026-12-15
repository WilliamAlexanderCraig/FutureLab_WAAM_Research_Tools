// The Explore map: a graph you build. Add a node (any text, or a topic or reference by name), expand a node to pull
// in the closest topics and references (embedding model, server side), and find connections between nodes already
// on the map. Maps are saved on the server (adjacent_maps) as you go.
(function () {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  const store = {
    get(k, d) { try { const v = localStorage.getItem('ex.' + k); return v === null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem('ex.' + k, JSON.stringify(v)); } catch (_) {} },
  };
  const post = async (url, body) => {
    const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const j = await r.json().catch(() => ({error: 'HTTP ' + r.status}));
    if (!r.ok || j.error) throw new Error(j.error || 'HTTP ' + r.status);
    return j;
  };
  const COL = {note: 'var(--accent)', method: 'var(--pie-7)', defect: 'var(--pie-2)', material: 'var(--pie-3)',
               process: 'var(--pie-4)', adjacent: 'var(--pie-1)', paper: 'var(--pie-6)'};
  const SUBNAME = {note: 'your note', method: 'method', defect: 'defect', material: 'material', process: 'process',
                   adjacent: 'adjacent item', paper: 'database paper'};
  const EDGE = {found: {col: 'var(--muted)', dash: null, text: 'found by expanding'},
                similar: {col: 'var(--pie-8)', dash: '5 4', text: 'similar in meaning'},
                tagged: {col: 'var(--pie-3)', dash: null, text: 'tagged'},
                manual: {col: 'var(--ink)', dash: null, text: 'joined by you'},
                researched: {col: 'var(--accent)', dash: null, text: 'found by researching it on the web'}};
  const sub = n => n.type === 'note' ? 'note' : n.sub;
  const pct = s => s >= 0.9995 ? 'top 0.05%' : s >= 0.999 ? 'top 0.1%' : s >= 0.995 ? 'top 0.5%' : s >= 0.99 ? 'top 1%' : 'top ' + Math.round((1 - s) * 100) + '%';

  const ui = {map: $('exmap'), add: $('exadd'), addbtn: $('exaddbtn'), connect: $('exconnect'), auto: $('exauto'),
              strength: $('exstrength'), stats: $('exstats'), saved: $('exsaved'), panel: $('expanel')};
  ui.auto.checked = store.get('auto', true); ui.strength.value = store.get('strength', '0.999');
  let mapId = null, M = {nodes: [], edges: []}, selected = null, saveTimer = null, ready = false;

  // ------------------------------------------------------------------ the index (built once, about a minute)
  async function waitReady() {
    for (;;) {
      const s = await (await fetch('/adjacent/explore/status')).json();
      if (s.ready) { ready = true; $('exready').hidden = true; return; }
      $('exready').hidden = false;
      $('exready').textContent = s.error ? 'The search index failed: ' + s.error
        : 'Preparing the search index (embedding the topics and references; about a minute the first time)…';
      if (s.error) return;
      await new Promise(r => setTimeout(r, 2000));
    }
  }

  // ------------------------------------------------------------------ maps: load, save, new, rename, delete
  async function listMaps(selectId) {
    const maps = window.EX_MAPS;
    ui.map.innerHTML = maps.length ? maps.map(m => `<option value="${m.id}">${esc(m.name)}</option>`).join('') : '<option value="">No maps yet</option>';
    if (selectId) ui.map.value = selectId;
  }
  async function openMap(id) {
    if (!id) { mapId = null; M = {nodes: [], edges: []}; selected = null; render(); showEmptyPanel(); return; }
    const j = await (await fetch('/adjacent/explore/maps/' + id)).json();
    mapId = j.id; M = j.data; M.nodes = M.nodes || []; M.edges = M.edges || [];
    store.set('map', mapId); selected = null; userZoomed = false; sim.nodes([]); render(); showEmptyPanel();
    M.nodes.filter(n => n.research).forEach(n => followResearch(n));
  }
  function save() {
    clearTimeout(saveTimer);
    ui.saved.textContent = 'saving…';
    saveTimer = setTimeout(async () => {
      if (!mapId) return;
      const data = {nodes: M.nodes.map(n => ({key: n.key, label: n.label, text: n.text, type: n.type, sub: n.sub,
                     x: Math.round(n.x || 0), y: Math.round(n.y || 0), info: n.info, research: n.research})), edges: M.edges};
      try { await post('/adjacent/explore/maps/' + mapId, {data}); ui.saved.textContent = 'saved'; }
      catch (e) { ui.saved.textContent = 'not saved: ' + e.message; }
    }, 600);
  }
  async function newMap(name) {
    const r = await (await fetch('/adjacent/explore/maps', {method: 'POST', body: new URLSearchParams({name})})).json();
    window.EX_MAPS.unshift({id: r.id, name: r.name}); await listMaps(r.id); await openMap(r.id);
    return r.id;
  }
  $('exnew').onclick = async () => { const name = prompt('Name the new map:', 'Untitled map'); if (name !== null) newMap(name || 'Untitled map'); };
  $('exrename').onclick = async () => {
    if (!mapId) return;
    const m = window.EX_MAPS.find(x => x.id === mapId), name = prompt('Rename the map:', m ? m.name : '');
    if (!name) return;
    await post('/adjacent/explore/maps/' + mapId, {name}); if (m) m.name = name; listMaps(mapId);
  };
  $('exdelete').onclick = async () => {
    if (!mapId || !confirm('Delete this map? Its nodes and links go; nothing in the databases changes.')) return;
    await post('/adjacent/explore/maps/' + mapId, {delete: true});
    window.EX_MAPS = window.EX_MAPS.filter(x => x.id !== mapId);
    await listMaps(); openMap(window.EX_MAPS[0] ? window.EX_MAPS[0].id : null);
  };
  ui.map.onchange = () => openMap(+ui.map.value || null);

  // ------------------------------------------------------------------ changing the map
  const nodeBy = k => M.nodes.find(n => n.key === k);
  const joined = (a, b) => M.edges.some(e => (e.a === a && e.b === b) || (e.a === b && e.b === a));
  async function ensureMap() { if (!mapId) await newMap('Untitled map'); }
  async function addNode(n, near) {
    await ensureMap();
    if (nodeBy(n.key)) { select(nodeBy(n.key)); return nodeBy(n.key); }
    const c = near || {x: width() / 2, y: height() / 2};
    n.x = c.x + (Math.random() - 0.5) * 80; n.y = c.y + (Math.random() - 0.5) * 80;
    M.nodes.push(n); render(); save();
    return n;
  }
  function addEdge(a, b, how, strength, why) {
    if (a === b || joined(a, b)) return false;
    M.edges.push({a, b, how, strength: strength ?? null, why: why || null}); return true;
  }
  function removeNode(n) {
    M.nodes = M.nodes.filter(x => x !== n); M.edges = M.edges.filter(e => e.a !== n.key && e.b !== n.key);
    selected = null; render(); save(); showEmptyPanel();
  }
  const forServer = n => ({key: n.key, text: n.text || n.label});

  async function expand(n, what, k, subs) {
    if (!ready) { alert('The search index is still being prepared; try again in a moment.'); return; }
    const btn = $('exexpandbtn'); if (btn) { btn.disabled = true; btn.textContent = 'Expanding…'; }
    try {
      const r = await post('/adjacent/explore/expand', {node: forServer(n), on_map: M.nodes.filter(x => x !== n).map(forServer), what, k, subs});
      const ring = r.found.length, R = 140;
      r.found.forEach((f, i) => {
        if (!nodeBy(f.key)) {
          const a = 2 * Math.PI * i / Math.max(ring, 1);
          M.nodes.push({key: f.key, label: f.label, type: f.type, sub: f.sub, info: infoOf(f), x: n.x + R * Math.cos(a), y: n.y + R * Math.sin(a)});
        }
        addEdge(n.key, f.key, 'found', f.strength);
      });
      render(); save();
      toast(r.found.length ? 'Added ' + plural(r.found.length, 'node') + ' around “' + n.label.slice(0, 40) + '”.' : 'Nothing new found.');
      if (ui.auto.checked && r.found.length) await findConnections(true);
    } catch (e) { alert('Expanding failed: ' + e.message); }
    if (selected === n) select(n);
  }
  const infoOf = f => ({items: f.items, waam: f.waam, field: f.field, kind: f.kind, year: f.year, slug: f.slug});

  // ------------------------------------------------------------------ research this topic (the research agent)
  // One web lookup of the node's topic in a field, as a job; with "keep researching" it's also a saved search the
  // agent re-runs weekly. Whatever those lookups add comes onto the map, joined to the node.
  async function research(n, topic, field, count, keep) {
    const q = new URLSearchParams({model: 'claude-haiku-5-5', count});
    const est = await (await fetch('/adjacent/estimate?' + q)).json();
    if (!est.credentials) { alert('Researching uses the Claude API, and no API key is set up yet (ANTHROPIC_API_KEY in .env).'); return; }
    if (!confirm('Send the research agent to search the web for “' + topic + '” in ' + field + '?\nUp to ' + est.searches
        + ' web searches with ' + est.model + ', about $' + est.cost.toFixed(2) + (keep ? ' now, and again every week while the agent is on' : '')
        + '.\n\nWhat it finds goes into the Adjacent fields list and onto this map.')) return;
    const before = (await (await fetch('/adjacent/explore/researched?topic=' + encodeURIComponent(topic))).json()).max_id;
    let job, searchId = null;
    try {
      if (keep) {
        const s = await (await fetch('/adjacent/searches', {method: 'POST', body: new URLSearchParams({topic, field, kind: 'any', count, every_days: 7, origin: 'map'})})).json();
        if (s.error) throw new Error(s.error);
        searchId = s.id;
        job = await (await fetch('/jobs', {method: 'POST', body: new URLSearchParams({action: 'adjacent_run', backend: 'claude', search: s.id})})).json();
      } else {
        job = await (await fetch('/jobs', {method: 'POST', body: new URLSearchParams({action: 'adjacent', backend: 'claude', topic, field, kind: 'any', count, model: 'claude-haiku-5-5'})})).json();
      }
      if (job.error) throw new Error(job.error);
    } catch (e) { alert('Could not start the research: ' + e.message); return; }
    n.research = {topic, field, after: before, job: job.id, search: searchId, keep: !!keep, started: new Date().toISOString().slice(0, 10)};
    save(); if (selected === n) select(n);
    if (typeof seenRunning !== 'undefined') { seenRunning.add(job.id); poll(); }
    followResearch(n);
  }
  const following = new Set();
  async function followResearch(n) {
    if (!n.research || following.has(n.key)) return;
    following.add(n.key);
    try {
      while (n.research && n.research.job) {               // wait for the job (it may queue behind the agent)
        const s = await (await fetch('/jobs/' + n.research.job)).json().catch(() => ({status: 'gone'}));
        if (!['queued', 'running'].includes(s.status)) { n.research.job = null; n.research.last = s.status; break; }
        n.research.state = s.status === 'queued' ? 'waiting for the agent to finish another job' : (s.current || 'searching the web');
        if (selected === n) $('exresstate') && ($('exresstate').textContent = 'Researching: ' + n.research.state + '…');
        await new Promise(r => setTimeout(r, 4000));
      }
      if (n.research) await collectResearch(n);
    } finally { following.delete(n.key); }
  }
  async function collectResearch(n, loud) {
    const r = n.research; if (!r) return;
    const got = await (await fetch('/adjacent/explore/researched?topic=' + encodeURIComponent(r.topic) + '&after=' + (r.after || 0))).json();
    let added = 0;
    got.items.forEach((f, i) => {
      if (!nodeBy(f.key)) {
        const a = 2 * Math.PI * i / Math.max(got.items.length, 1) + 0.4;
        M.nodes.push({key: f.key, label: f.label, type: f.type, sub: f.sub, info: infoOf(f), x: n.x + 170 * Math.cos(a), y: n.y + 170 * Math.sin(a)});
        added++;
      }
      addEdge(n.key, f.key, 'researched', null, 'found by researching “' + r.topic + '”');
    });
    r.after = got.max_id; r.checked = new Date().toISOString().slice(0, 10);
    if (!r.keep && !r.job) r.done = true;
    render(); save();
    if (added || loud) toast(added ? 'Research on “' + r.topic.slice(0, 40) + '” added ' + plural(added, 'item') + ' to the map.' : 'No new results yet.');
    if (added && ui.auto.checked) await findConnections(true);
    if (selected === n) select(n);
  }
  async function stopResearch(n) {
    const r = n.research; if (!r) return;
    if (r.search) await fetch('/adjacent/searches/' + r.search, {method: 'POST', body: new URLSearchParams({active: '0'})});
    n.research = null; save(); select(n);
  }

  async function findConnections(quiet) {
    if (!ready || M.nodes.length < 2) { if (!quiet) toast('Add at least two nodes first.'); return; }
    ui.connect.disabled = true; ui.connect.textContent = 'Looking…';
    try {
      const r = await post('/adjacent/explore/connect', {nodes: M.nodes.map(forServer), edges: M.edges.map(e => [e.a, e.b]), min_strength: +ui.strength.value});
      let added = 0;
      for (const l of r.links) if (addEdge(l.a, l.b, l.how, l.strength, l.why)) { added++; fresh.add(l.a + '|' + l.b); }
      if (added) { render(); save(); setTimeout(() => { fresh.clear(); render(); }, 2500); }
      toast(added ? 'Found ' + plural(added, 'new connection') + '.' : quiet ? '' : 'No new connections at this strength.');
    } catch (e) { alert('Finding connections failed: ' + e.message); }
    ui.connect.disabled = false; ui.connect.textContent = 'Find connections';
    if (selected) select(selected);
  }
  ui.connect.onclick = () => findConnections(false);
  ui.auto.onchange = () => store.set('auto', ui.auto.checked);
  ui.strength.onchange = () => store.set('strength', ui.strength.value);

  // adding: free text becomes your note; picking a suggestion adds that topic or reference
  let suggestions = [], sugTimer = null;
  ui.add.addEventListener('input', () => {
    clearTimeout(sugTimer);
    const q = ui.add.value.trim();
    sugTimer = setTimeout(async () => {
      if (q.length < 2 || !ready) { $('exsug').innerHTML = ''; return; }
      suggestions = (await (await fetch('/adjacent/explore/search?q=' + encodeURIComponent(q))).json()).results || [];
      $('exsug').innerHTML = suggestions.map((s, i) => `<button type="button" data-sug="${i}"><span class="exsw" style="background:${COL[s.sub]}"></span>${esc(s.label.slice(0, 90))} <span class="note">${SUBNAME[s.sub]}</span></button>`).join('');
      $('exsug').querySelectorAll('[data-sug]').forEach(b => b.onclick = async () => {
        const s = suggestions[+b.dataset.sug]; $('exsug').innerHTML = ''; ui.add.value = '';
        select(await addNode({key: s.key, label: s.label, type: s.type, sub: s.sub, info: infoOf(s)}));
      });
    }, 200);
  });
  async function addNote() {
    const text = ui.add.value.trim(); if (!text) return;
    ui.add.value = ''; $('exsug').innerHTML = '';
    const n = await addNode({key: 'n:' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6), label: text, text, type: 'note', sub: 'note'});
    select(n);
    if (ui.auto.checked && M.nodes.length > 1) findConnections(true);
  }
  ui.addbtn.onclick = addNote;
  ui.add.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); addNote(); } if (ev.key === 'Escape') $('exsug').innerHTML = ''; });

  // ------------------------------------------------------------------ drawing
  const svg = d3.select('#exsvg'), zoomLayer = svg.append('g');
  const linkLayer = zoomLayer.append('g'), nodeLayer = zoomLayer.append('g');
  let userZoomed = false;
  const zoom = d3.zoom().scaleExtent([0.15, 5]).on('zoom', ev => { zoomLayer.attr('transform', ev.transform); if (ev.sourceEvent) userZoomed = true; });
  svg.call(zoom).on('dblclick.zoom', null).on('dblclick', ev => { if (ev.target === svg.node()) { userZoomed = false; fit(); } });
  const width = () => $('exsvg').clientWidth, height = () => $('exsvg').clientHeight;
  function fit() {
    if (!M.nodes.length) return;
    const pad = 60, xs = M.nodes.map(n => n.x), ys = M.nodes.map(n => n.y);
    const x0 = Math.min(...xs) - pad - 100, x1 = Math.max(...xs) + pad + 100, y0 = Math.min(...ys) - pad, y1 = Math.max(...ys) + pad;
    const kk = Math.min(1.6, Math.max(0.15, Math.min(width() / (x1 - x0), height() / (y1 - y0))));
    svg.transition().duration(400).call(zoom.transform, d3.zoomIdentity.translate((width() - kk * (x0 + x1)) / 2, (height() - kk * (y0 + y1)) / 2).scale(kk));
  }
  const sim = d3.forceSimulation().alphaDecay(0.05).velocityDecay(0.5)
    .force('charge', d3.forceManyBody().strength(-260).distanceMax(400))
    .force('link', d3.forceLink().id(d => d.key).distance(110).strength(0.25))
    .force('collide', d3.forceCollide(30)).on('tick', tick)
    .on('end', () => { if (!userZoomed) fit(); save(); });
  const radius = n => n.type === 'note' ? 13 : n.type === 'topic' ? 10 : 8;
  const short = n => n.label.length > 48 ? n.label.slice(0, 46) + '…' : n.label;
  const fresh = new Set();
  let nodeSel = nodeLayer.selectAll('g'), linkSel = linkLayer.selectAll('line');

  function render() {
    $('exempty').hidden = M.nodes.length > 0;
    const idx = new Map(M.nodes.map(n => [n.key, n]));
    M.edges = M.edges.filter(e => idx.has(e.a) && idx.has(e.b));
    linkSel = linkSel.data(M.edges, e => e.a + '|' + e.b).join('line')
      .attr('stroke', e => EDGE[e.how].col).attr('stroke-dasharray', e => EDGE[e.how].dash)
      .attr('stroke-width', e => fresh.has(e.a + '|' + e.b) ? 5 : e.strength ? 1 + 3 * Math.max(0, (e.strength - 0.98) / 0.02) : 1.8)
      .attr('stroke-opacity', e => fresh.has(e.a + '|' + e.b) ? 1 : 0.6).style('cursor', 'pointer')
      .on('click', (ev, e) => { ev.stopPropagation(); showEdge(e); })
      .on('mouseenter', (ev, e) => tip(ev, '<b>' + esc(short(idx.get(e.a))) + '</b> — <b>' + esc(short(idx.get(e.b))) + '</b><br>' + EDGE[e.how].text + (e.strength ? ' · ' + pct(e.strength) : '')))
      .on('mouseleave', () => tip());
    nodeSel = nodeSel.data(M.nodes, n => n.key).join(enter => {
      const g = enter.append('g').style('cursor', 'pointer');
      g.append('circle'); g.append('text');
      return g;
    });
    nodeSel.select('circle').attr('r', radius).attr('fill', n => COL[sub(n)]).attr('fill-opacity', n => n.type === 'ref' ? 0.75 : 0.95)
      .attr('stroke', n => n === selected ? 'var(--ink)' : 'var(--panel)').attr('stroke-width', n => n === selected ? 3 : 1.5);
    nodeSel.select('text').text(short).attr('dx', n => radius(n) + 4).attr('dy', 4)
      .style('font-weight', n => n.type === 'note' ? 700 : null).style('font-size', n => n.type === 'ref' ? '10px' : null);
    nodeSel.on('click', (ev, n) => { ev.stopPropagation(); select(n); })
      .on('dblclick', (ev, n) => { ev.stopPropagation(); select(n); expand(n, store.get('what', 'both'), +store.get('k', 6), null); })
      .on('mouseenter', (ev, n) => { highlight(n.key); tip(ev, '<b>' + esc(n.label) + '</b><br>' + SUBNAME[sub(n)]); })
      .on('mouseleave', () => { highlight(null); tip(); })
      .call(d3.drag().on('start', (ev, n) => { if (!ev.active) sim.alphaTarget(0.2).restart(); n.fx = n.x; n.fy = n.y; })
        .on('drag', (ev, n) => { n.fx = ev.x; n.fy = ev.y; })
        .on('end', (ev, n) => { if (!ev.active) sim.alphaTarget(0); n.fx = null; n.fy = null; save(); }));
    sim.nodes(M.nodes);
    sim.force('link').links(M.edges.map(e => ({source: e.a, target: e.b})));
    sim.alpha(0.5).restart();
    const by = {}; M.edges.forEach(e => { by[e.how] = (by[e.how] || 0) + 1; });
    ui.stats.textContent = M.nodes.length ? plural(M.nodes.length, 'node') + ' · ' + plural(M.edges.length, 'link')
      + (by.similar ? ' (' + by.similar + ' similar' + (by.tagged ? ', ' + by.tagged + ' tagged' : '') + ')' : by.tagged ? ' (' + by.tagged + ' tagged)' : '') : '';
  }
  function tick() {
    nodeSel.attr('transform', n => `translate(${n.x},${n.y})`);
    const idx = new Map(M.nodes.map(n => [n.key, n]));
    linkSel.attr('x1', e => idx.get(e.a).x).attr('y1', e => idx.get(e.a).y).attr('x2', e => idx.get(e.b).x).attr('y2', e => idx.get(e.b).y);
  }
  function highlight(k) {
    if (!k) { linkSel.attr('stroke-opacity', e => fresh.has(e.a + '|' + e.b) ? 1 : 0.6); nodeSel.style('opacity', 1); return; }
    const near = new Set([k]); M.edges.forEach(e => { if (e.a === k) near.add(e.b); if (e.b === k) near.add(e.a); });
    linkSel.attr('stroke-opacity', e => e.a === k || e.b === k ? 1 : 0.08);
    nodeSel.style('opacity', n => near.has(n.key) ? 1 : 0.25);
  }
  function tip(ev, html) {
    const t = $('extip');
    if (!ev) { t.hidden = true; return; }
    const box = $('exsvg').getBoundingClientRect();
    t.innerHTML = html; t.hidden = false;
    t.style.left = Math.min(ev.clientX - box.left + 14, box.width - 300) + 'px'; t.style.top = (ev.clientY - box.top + 12) + 'px';
  }
  let toastTimer = null;
  function toast(msg) { const t = $('extoast'); if (!msg) return; t.textContent = msg; t.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 3500); }
  svg.on('click', () => { highlight(null); });
  window.addEventListener('resize', () => render());

  // ------------------------------------------------------------------ the side panel
  function showEmptyPanel() {
    ui.panel.innerHTML = `<p class="note"><b>How it works.</b> Type an idea, method or defect above and press <b>Add</b>
      (or pick a suggestion to add that topic or reference). Click a node, then <b>Expand</b> to pull in the closest topics
      and references found by the embedding model; double-clicking a node expands it too. <b>Find connections</b> joins
      nodes already on the map that are close in meaning (dashed red) or tagged together (green).</p>
      <p class="note">${Object.keys(COL).map(k => `<span class="exsw" style="background:${COL[k]}"></span>${SUBNAME[k]}`).join(' &nbsp;')}</p>`;
  }
  async function select(n) {
    selected = n; render();
    const mine = M.edges.filter(e => e.a === n.key || e.b === n.key)
      .sort((a, b) => (b.strength || 0) - (a.strength || 0));
    const what = store.get('what', 'both'), k = store.get('k', 6);
    ui.panel.innerHTML = `<h3>${esc(n.label)}</h3><p class="note"><span class="exsw" style="background:${COL[sub(n)]}"></span>${SUBNAME[sub(n)]}${n.info && n.info.year ? ' · ' + n.info.year : ''}</p>
      ${n.type === 'note' ? `<textarea id="exnotetext" rows="2" aria-label="What this node is">${esc(n.text || n.label)}</textarea>` : ''}
      <div class="exexpand"><select id="exwhat" aria-label="What to look for"><option value="both">Topics and references</option><option value="topics">Topics only</option><option value="refs">References only</option></select>
      <select id="exk" aria-label="How many">${[3, 5, 6, 8, 12].map(x => `<option value="${x}">${x} of each</option>`).join('')}</select>
      <button type="button" id="exexpandbtn">Expand</button></div>
      ${researchHtml(n)}
      <div class="exrow"><input type="text" id="exjoin" list="exmapnames" placeholder="join to another node on the map…" aria-label="Join to another node"><button type="button" class="ghost" id="exjoinbtn">Join</button>
      <button type="button" class="linkbtn exremove" id="exremove">remove from map</button></div>
      <datalist id="exmapnames">${M.nodes.filter(x => x !== n).map(x => `<option value="${esc(x.label)}">`).join('')}</datalist>
      ${mine.length ? `<p><b>Connections</b> <span class="note">${mine.length}</span></p><ul class="exlinks">` + mine.map(e => {
        const o = nodeBy(e.a === n.key ? e.b : e.a);
        return `<li><button class="linkbtn" data-go="${esc(o.key)}">${esc(short(o))}</button> <span class="note">${EDGE[e.how].text}${e.strength ? ' · ' + pct(e.strength) : ''}</span> <button class="split" data-unlink="${esc(o.key)}" title="Remove this link">✕</button></li>`; }).join('') + '</ul>' : ''}
      <div id="exdetails" class="note">${n.type === 'note' ? '' : 'Loading…'}</div>`;
    $('exwhat').value = what; $('exk').value = String(k);
    $('exwhat').onchange = () => store.set('what', $('exwhat').value); $('exk').onchange = () => store.set('k', +$('exk').value);
    $('exexpandbtn').onclick = () => expand(n, $('exwhat').value, +$('exk').value, null);
    $('exremove').onclick = () => removeNode(n);
    bindResearch(n);
    $('exjoinbtn').onclick = () => {
      const v = $('exjoin').value.trim(), o = M.nodes.find(x => x !== n && x.label === v);
      if (!o) { alert('Pick a node on the map from the list.'); return; }
      if (addEdge(n.key, o.key, 'manual')) { render(); save(); select(n); }
    };
    if (n.type === 'note') $('exnotetext').onchange = () => { n.text = n.label = $('exnotetext').value.trim() || n.label; render(); save(); select(n); };
    ui.panel.querySelectorAll('[data-go]').forEach(b => b.onclick = () => select(nodeBy(b.dataset.go)));
    ui.panel.querySelectorAll('[data-unlink]').forEach(b => b.onclick = () => {
      M.edges = M.edges.filter(e => !((e.a === n.key && e.b === b.dataset.unlink) || (e.b === n.key && e.a === b.dataset.unlink))); render(); save(); select(n); });
    if (n.type !== 'note') details(n);
  }
  function researchHtml(n) {
    const r = n.research;
    if (r && r.job) return `<div class="exbusy" id="exresstate">Researching “${esc(r.topic)}”: ${esc(r.state || 'starting')}…</div>`;
    const status = r ? `<p class="note">Researched “${esc(r.topic)}” on ${esc(r.started)}${r.keep ? '; the agent repeats it weekly' : ''}${r.last && r.last !== 'done' ? ' (the last run ' + esc(r.last) + ')' : ''}.
      <button class="linkbtn" id="excheckres">check for new results</button>${r.keep ? ' · <button class="linkbtn" id="exstopres">stop researching</button>' : ''}</p>` : '';
    const field = store.get('rfield', 'Other metal AM');
    return `<details class="exresearch" ${r ? '' : 'open'}><summary><b>Research this topic</b> <span class="note">send the research agent to search the web</span></summary>${status}
      <input type="text" id="exrtopic" value="${esc(n.text || n.label)}" aria-label="What to search for">
      <div class="exexpand"><select id="exrfield" aria-label="Which field" title="The field next to WAAM to search in">${window.EX_FIELDS.map(f => `<option ${f === field ? 'selected' : ''}>${esc(f)}</option>`).join('')}</select>
      <select id="exrcount" aria-label="How many items">${[5, 8, 12].map(c => `<option value="${c}" ${c === store.get('rcount', 8) ? 'selected' : ''}>${c} items</option>`).join('')}</select></div>
      <label class="note"><input type="checkbox" id="exrkeep"> keep researching it (a saved search the agent repeats weekly)</label>
      <div class="exexpand"><button type="button" id="exresbtn">Research this topic</button></div></details>`;
  }
  function bindResearch(n) {
    if ($('excheckres')) $('excheckres').onclick = () => collectResearch(n, true);
    if ($('exstopres')) $('exstopres').onclick = () => { if (confirm('Stop the weekly search for this topic? What it found stays.')) stopResearch(n); };
    if (!$('exresbtn')) return;
    $('exrfield').onchange = () => store.set('rfield', $('exrfield').value);
    $('exrcount').onchange = () => store.set('rcount', +$('exrcount').value);
    $('exresbtn').onclick = () => {
      const topic = $('exrtopic').value.trim(); if (!topic) return;
      research(n, topic, $('exrfield').value, $('exrcount').value, $('exrkeep').checked);
    };
  }
  async function details(n) {
    let d;
    try { d = await (await fetch('/adjacent/explore/node?key=' + encodeURIComponent(n.key))).json(); } catch (_) { $('exdetails').textContent = 'Could not load the details.'; return; }
    if (selected !== n || !$('exdetails')) return;
    const addBtn = x => nodeBy(x.key) ? '<span class="note">on the map</span>' : `<button class="linkbtn" data-add="${esc(x.key)}">+ add</button>`;
    const refRow = x => `<li><span class="exsw" style="background:${COL[x.sub]}"></span>${x.sub === 'paper' ? `<a href="/paper/${encodeURIComponent(x.slug || '')}">${esc(x.label)}</a>` : `<a href="/adjacent?q=${encodeURIComponent(x.label.slice(0, 60))}">${esc(x.label)}</a>`}
      <span class="note">${x.year || ''}${x.field ? ' · ' + esc(x.field) : ''}</span> ${addBtn(x)}</li>`;
    let html = '';
    if (n.key.startsWith('a:')) {
      html = `${d.url ? `<p><a href="${esc(d.url)}" target="_blank" rel="noopener"><b>Open the source</b></a>` : '<p>'}${d.copy ? ` · <a href="/adjacent/file/${d.id}" target="_blank" rel="noopener">${d.copy === 'pdf' ? 'PDF' : 'saved page text'}</a>` : ''} · <a href="/adjacent?q=${encodeURIComponent(n.label.slice(0, 60))}">in the list</a></p>
        <p class="note">${esc(d.field || '')} · ${esc(d.kind || '')}${d.year ? ' · ' + d.year : ''}${d.source ? ' · ' + esc(d.source) : ''}</p>
        ${d.summary ? `<p>${esc(d.summary)}</p>` : ''}${d.relevance ? `<p><b>For WAAM detection:</b> ${esc(d.relevance)}</p>` : ''}`;
    } else if (n.key.startsWith('p:')) {
      html = `<p><a href="/paper/${encodeURIComponent(d.slug || '')}"><b>Open the paper</b></a> <span class="note">a paper in your database${d.year ? ', ' + d.year : ''}</span></p>`;
    } else if (n.key.startsWith('t:')) {
      html = `<p class="note">Tagged on ${plural(d.items || 0, 'adjacent item')}; used or reported in ${plural(d.waam || 0, 'database paper')}.</p>`
        + (d.refs && d.refs.length ? `<details class="awrefs" open><summary><b>References</b> <span class="note">${d.refs.length}</span></summary><ul class="exrefs">${d.refs.map(refRow).join('')}</ul></details>` : '')
        + (d.papers && d.papers.length ? `<details class="awrefs"><summary><b>Database papers</b> <span class="note">${d.papers.length}</span></summary><ul class="exrefs">${d.papers.map(refRow).join('')}</ul></details>` : '');
    }
    $('exdetails').outerHTML = '<div id="exdetails">' + html + '</div>';
    ui.panel.querySelectorAll('[data-add]').forEach(b => b.onclick = async () => {
      const x = [...(d.refs || []), ...(d.papers || [])].find(y => y.key === b.dataset.add);
      const m = await addNode({key: x.key, label: x.label, type: x.type, sub: x.sub, info: infoOf(x)}, n);
      addEdge(n.key, m.key, 'tagged', null, x.sub === 'paper' ? 'the paper uses or reports it' : 'the item is tagged with it');
      render(); save(); select(n);
    });
  }
  function showEdge(e) {
    const a = nodeBy(e.a), b = nodeBy(e.b);
    ui.panel.innerHTML = `<h3>${esc(short(a))} — ${esc(short(b))}</h3><p class="note">${EDGE[e.how].text}${e.strength ? ' · closer than ' + (e.strength * 100).toFixed(2) + '% of random pairs of the same kinds' : ''}${e.why ? ' · ' + esc(e.why) : ''}</p>
      <p><button class="linkbtn" id="exa">${esc(short(a))}</button><br><button class="linkbtn" id="exb">${esc(short(b))}</button></p>
      <button type="button" class="ghost" id="exunlink">Remove this link</button>`;
    $('exa').onclick = () => select(a); $('exb').onclick = () => select(b);
    $('exunlink').onclick = () => { M.edges = M.edges.filter(x => x !== e); render(); save(); showEmptyPanel(); };
  }

  // ------------------------------------------------------------------ start
  listMaps(store.get('map', null));
  const first = window.EX_MAPS.find(m => m.id === store.get('map', null)) || window.EX_MAPS[0];
  if (first) { ui.map.value = first.id; openMap(first.id); } else { render(); showEmptyPanel(); }
  waitReady();
})();
