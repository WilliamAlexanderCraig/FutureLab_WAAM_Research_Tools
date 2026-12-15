// The Clipboard tab: save links quickly, tag them automatically, sort them out later. Data: CL (from
// web._clip_data: clips, models, cost per link). Every change goes to the server at once (/clips...); nothing is kept
// in the browser except your choice of model and the "auto tag as soon as saved" tick.
(function () {
  'use strict';
  const root = document.getElementById('clroot');
  if (!root || typeof CL === 'undefined') return;

  // ------------------------------------------------------------------ helpers
  function el(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
    }
    for (const k of kids.flat()) if (k != null && k !== false) e.append(k);
    return e;
  }
  const store = {
    get(k, d) { try { const v = localStorage.getItem('clip.' + k); return v === null ? d : JSON.parse(v); } catch (_) { return d; } },
    set(k, v) { try { localStorage.setItem('clip.' + k, JSON.stringify(v)); } catch (_) { /* fine without it */ } },
  };
  async function post(url, data) {
    const r = await fetch(url, {method: 'POST', body: new URLSearchParams(data || {})});
    const j = await r.json().catch(() => ({error: 'HTTP ' + r.status}));
    if (!r.ok || j.error) throw new Error(j.error || 'HTTP ' + r.status);
    return j;
  }
  // replaceChildren() would print an empty slot (null) as the word "null": leave those out
  const put = (parent, ...kids) => parent.replaceChildren(...kids.filter(k => k != null && k !== false));
  const host = u => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch (_) { return u; } };
  const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  const money = d => d < 0.01 ? `${(d * 100).toFixed(2)}¢` : `$${d.toFixed(2)}`;
  const SOURCE = {vocab: 'from the vocabulary (free)', claude: 'suggested by Claude', you: 'added by you'};

  let clips = CL.clips;
  const busy = new Map();                     // clip id -> what's happening to it
  const fresh = new Set();                    // saved in this visit: outlined
  const filters = new Set();
  let q = '';
  let model = store.get('model', CL.default);
  if (!CL.models[model]) model = CL.default;
  let autoOnSave = store.get('autoOnSave', false);

  // ------------------------------------------------------------------ the save box
  const box = el('textarea', {placeholder: 'Paste a link here (or several, one per line). ⌘V anywhere on the page works too.', 'aria-label': 'Link to save', rows: 2});
  const note = el('input', {class: 'clin', type: 'text', placeholder: 'A note, if a word or two would help later (optional)', 'aria-label': 'Note', style: 'flex:1;min-width:220px'});
  const saveBtn = el('button', {type: 'button', text: 'Save to the list'});
  const auto = el('input', {type: 'checkbox', checked: autoOnSave});
  const pick = el('select', {class: 'clin', 'aria-label': 'Model for auto tagging'},
    Object.entries(CL.models).map(([id, label]) => el('option', {value: id, text: `${label} · about ${money(CL.cost[id])} a link`, selected: id === model})));
  const said = el('span', {class: 'note', 'aria-live': 'polite'});
  root.append(el('div', {class: 'card clsave'}, box, el('div', {class: 'clrow'}, note, saveBtn),
    el('div', {class: 'clrow'}, el('label', {class: 'note'}, auto, ' Auto tag as soon as saved'), el('span', {class: 'note', text: 'Auto tag with'}), pick, said)));
  auto.addEventListener('change', () => { autoOnSave = auto.checked; store.set('autoOnSave', autoOnSave); });
  pick.addEventListener('change', () => { model = pick.value; store.set('model', model); });

  async function save() {
    const text = box.value.trim();
    if (!text) { box.focus(); return; }
    saveBtn.disabled = true;
    try {
      const j = await post('/clips', {url: text, note: note.value});
      box.value = ''; note.value = '';
      j.clips.forEach(c => { fresh.add(c.id); busy.set(c.id, 'reading the page…'); });
      clips = [...j.clips, ...clips];
      said.textContent = [j.added.length ? `Saved ${plural(j.added.length, 'link')}.` : '',
        j.already.length ? `${plural(j.already.length, 'link')} already on the list.` : '',
        j.not_links.length ? `Not a link: ${j.not_links.join(', ')}` : ''].filter(Boolean).join(' ');
      j.already.forEach(id => fresh.add(id));
      draw();
      for (const c of j.clips) {                       // read each page's title, then tag it if asked
        await refresh(c.id);
        if (autoOnSave) await tag(c.id);
      }
    } catch (err) { said.textContent = err.message; }
    finally { saveBtn.disabled = false; }
  }
  saveBtn.addEventListener('click', save);
  box.addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey || !box.value.includes('\n'))) { e.preventDefault(); save(); }
  });
  // Pasting anywhere on the page (not into another field) goes into the box.
  document.addEventListener('paste', e => {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    const text = (e.clipboardData || window.clipboardData).getData('text');
    if (!text) return;
    e.preventDefault();
    box.value = (box.value ? box.value + '\n' : '') + text.trim();
    box.focus();
  });

  // ------------------------------------------------------------------ actions on one clip
  const replace = c => { clips = clips.map(x => x.id === c.id ? c : x); };
  async function refresh(id) {
    busy.set(id, 'reading the page…'); draw();
    try { replace((await post(`/clips/${id}/fetch`)).clip); } catch (err) { said.textContent = err.message; }
    busy.delete(id); draw();
  }
  async function tag(id) {
    busy.set(id, `tagging with ${CL.models[model]}…`); draw();
    try {
      const j = await post(`/clips/${id}/tag`, {model});
      replace(j.clip);
      if (j.problem) said.textContent = `Claude's tags weren't added: ${j.problem}` + (j.clip.tags.length ? ' (vocabulary tags were).' : '.');
    } catch (err) { said.textContent = err.message; }
    busy.delete(id); draw();
  }
  async function setTags(c, tags) {
    try { replace((await post(`/clips/${c.id}/update`, {tags: JSON.stringify(tags)})).clip); draw(); } catch (err) { said.textContent = err.message; }
  }
  async function setNote(c, text) {
    try { replace((await post(`/clips/${c.id}/update`, {note: text})).clip); draw(); } catch (err) { said.textContent = err.message; }
  }

  // ------------------------------------------------------------------ the list
  const tools = el('div', {class: 'cltools'}), cloud = el('div', {class: 'clcloud', 'aria-label': 'Filter by tag'}), list = el('div');
  const search = el('input', {class: 'clin', type: 'search', placeholder: 'Search titles, links, notes and tags…', 'aria-label': 'Search the list', style: 'min-width:240px'});
  search.addEventListener('input', () => { q = search.value.trim().toLowerCase(); drawList(); });
  root.append(el('div', {class: 'card'}, tools, cloud, list));

  const tagCounts = () => {
    const m = new Map();
    clips.forEach(c => c.tags.forEach(t => m.set(t.name, (m.get(t.name) || 0) + 1)));
    return [...m].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  };
  const shown = () => clips.filter(c => [...filters].every(f => c.tags.some(t => t.name === f)) &&
    (!q || [c.title, c.url, c.note, c.description, ...c.tags.map(t => t.name)].join(' ').toLowerCase().includes(q)));

  // suggestions for the "+ tag" boxes: every tag already used
  const dl = el('datalist', {id: 'cltaglist'});
  document.body.append(dl);
  function draw() { drawTools(); drawCloud(); drawList(); dl.replaceChildren(...tagCounts().map(([t]) => el('option', {value: t}))); }
  function drawTools() {
    const untagged = clips.filter(c => !c.tags.length && !busy.has(c.id));
    put(tools, search,
      untagged.length ? el('button', {type: 'button', class: 'ghost', text: `Auto tag the ${untagged.length} untagged`, onclick: async () => {
        if (!confirm(`Auto tag ${plural(untagged.length, 'link')} with ${CL.models[model]}? About ${money(CL.cost[model] * untagged.length)} in all.`)) return;
        for (const c of untagged) await tag(c.id);
      }}) : null,
      el('span', {class: 'note', text: `${plural(clips.length, 'link')}`}),
      el('a', {href: '/clips.csv', class: 'note', text: 'Download as CSV'}),
      el('span', {class: 'note', style: 'margin-left:auto'}, el('span', {class: 'cltag vocab', text: 'vocabulary'}), ' ', el('span', {class: 'cltag claude', text: 'Claude'}), ' ', el('span', {class: 'cltag you', text: 'yours'})));
  }
  function drawCloud() {
    const tc = tagCounts();
    put(cloud, ...tc.slice(0, 30).map(([name, n]) => el('button', {type: 'button', 'aria-pressed': String(filters.has(name)), title: `Show only links tagged “${name}”`,
      onclick: () => { filters.has(name) ? filters.delete(name) : filters.add(name); drawCloud(); drawList(); }}, name, el('span', {class: 'n', text: n}))),
      filters.size ? el('button', {type: 'button', class: 'linkbtn', style: 'border:0', text: 'Clear the filter', onclick: () => { filters.clear(); drawCloud(); drawList(); }}) : null);
  }
  function drawList() {
    const rows = shown();
    if (!clips.length) { list.replaceChildren(el('p', {class: 'note', text: 'Nothing saved yet. Paste a link above.'})); return; }
    if (!rows.length) { list.replaceChildren(el('p', {class: 'note', text: 'No links match the search or tags.'})); return; }
    list.replaceChildren(...rows.map(item));
  }
  function item(c) {
    const n = c.tag_note || {};
    const tags = el('div', {class: 'cltags'}, c.tags.map((t, i) => el('span', {class: 'cltag ' + t.by, title: SOURCE[t.by] || ''}, t.name,
      el('button', {type: 'button', 'aria-label': `Remove the tag ${t.name}`, text: '×', onclick: () => setTags(c, c.tags.filter((_, k) => k !== i))}))));
    const addTag = el('input', {class: 'cladd', type: 'text', placeholder: '+ tag', 'aria-label': 'Add a tag', list: 'cltaglist'});
    addTag.addEventListener('keydown', e => {
      if (e.key !== 'Enter') return;
      const v = addTag.value.trim();
      if (v && !c.tags.some(t => t.name.toLowerCase() === v.toLowerCase())) setTags(c, [...c.tags, {name: v, by: 'you'}]);
      addTag.value = '';
    });
    tags.append(addTag);
    const noteBox = el('div', {class: 'clnote', title: 'Click to edit the note', tabindex: '0', text: c.note || '', hidden: !c.note});
    const editNote = () => {
      const ta = el('textarea', {class: 'clin', rows: 2, style: 'width:100%;box-sizing:border-box;margin-top:6px'});
      ta.value = c.note || '';
      ta.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); setNote(c, ta.value); } if (e.key === 'Escape') drawList(); });
      ta.addEventListener('blur', () => { if (ta.value !== (c.note || '')) setNote(c, ta.value); });
      noteBox.replaceWith(ta); ta.focus();
    };
    noteBox.addEventListener('click', editNote);
    noteBox.addEventListener('keydown', e => { if (e.key === 'Enter') editNote(); });
    let armed = null;
    const del = el('button', {type: 'button', class: 'linkbtn', text: 'Delete', onclick: async () => {
      if (!armed) { del.textContent = 'Click again to delete'; del.style.color = 'var(--bad)'; armed = setTimeout(() => { armed = null; del.textContent = 'Delete'; del.style.color = ''; }, 3000); return; }
      clearTimeout(armed);
      try { await post(`/clips/${c.id}/delete`); clips = clips.filter(x => x.id !== c.id); draw(); } catch (err) { said.textContent = err.message; }
    }});
    const state = busy.get(c.id);
    return el('div', {class: 'clitem' + (fresh.has(c.id) ? ' new' : '')},
      el('div', {class: 'clhead'}, el('a', {class: 't', href: c.url, target: '_blank', rel: 'noopener', text: c.title || host(c.url)}),
        n.kind ? el('span', {class: 'b mute', text: n.kind}) : null,
        n.relevance ? el('span', {class: 'b ' + (n.relevance === 'directly relevant' ? 'ok' : n.relevance === 'probably not relevant' ? 'warn' : 'info'), text: n.relevance}) : null,
        el('span', {class: 'note when', text: (c.added_on || '').slice(0, 10)})),
      el('div', {class: 'clurl', text: c.url}),
      c.description ? el('p', {class: 'cldesc', text: c.description}) : null,
      n.why ? el('p', {class: 'clwhy'}, el('b', {text: 'Why it might matter: '}), n.why) : null,
      noteBox,
      c.fetched && c.fetched !== 'ok' ? el('p', {class: 'note', style: 'margin:6px 0 0', text: `Couldn't read the page: ${c.fetched}.`}) : null,
      tags,
      el('div', {class: 'clacts'}, state ? el('span', {class: 'clbusy', text: state}) : [
        el('button', {type: 'button', class: 'linkbtn', text: c.tags.some(t => t.by !== 'you') ? 'Tag again' : 'Auto tag', onclick: () => tag(c.id),
          title: `Vocabulary tags (free) and Claude's tags (${CL.models[model]}, about ${money(CL.cost[model])})`}),
        c.note ? null : el('button', {type: 'button', class: 'linkbtn', text: 'Add a note', onclick: editNote}),
        c.fetched !== 'ok' ? el('button', {type: 'button', class: 'linkbtn', text: 'Read the page again', onclick: () => refresh(c.id)}) : null,
        n.model ? el('span', {class: 'note', text: `tagged by ${n.model}${n.cost ? ` (${money(n.cost)})` : ''}, ${c.tagged_on || ''}`}) : null,
        del]));
  }
  draw();
  if (!clips.length) box.focus();
})();
