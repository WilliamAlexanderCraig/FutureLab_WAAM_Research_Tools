// The UI kit tab: a gallery of interface building blocks for the next version of the explorer, each one working, on
// real data (UK, from web.uikit_data: totals, defects, sensors, papers, a Defect x sensor grid, one verified example,
// recent jobs, and documents for the embedded-content examples). Nothing is saved. Each element is one card() call
// that can be read and copied on its own; they share only the helpers at the top. Plain JavaScript, no libraries,
// except PDF.js for the PDF example (loaded from cdnjs only when that example is opened).
(function () {
  'use strict';
  const root = document.getElementById('uk'), tools = document.getElementById('uktools');
  if (!root || typeof UK === 'undefined') return;

  // ------------------------------------------------------------------ helpers
  const plural = (n, w) => Number(n).toLocaleString() + ' ' + w + (n === 1 ? '' : 's');
  const short = (s, n) => (s || '').length > n ? s.slice(0, n - 1) + '…' : (s || '');
  const fmt = n => Number(n || 0).toLocaleString();
  const T = UK.totals;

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
  function svgEl(tag, attrs = {}) {
    const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    return e;
  }
  const badge = (cls, text) => el('span', {class: 'b ' + cls, text});
  const btn = (cls, text, onclick, attrs = {}) => el('button', {type: 'button', class: 'ukbtn ' + cls, onclick, ...attrs}, text);
  const ago = ts => {
    if (!ts) return '';
    const s = Date.now() / 1000 - ts;
    return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 129600 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago';
  };

  // Close a pop-up menu when the click lands outside it (and on Esc).
  function dismissable(menu, opener, onClose) {
    const away = e => { if (!menu.contains(e.target) && !opener.contains(e.target)) close(); };
    const esc = e => { if (e.key === 'Escape') { close(); opener.focus(); } };
    function close() { menu.remove(); document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', esc); onClose && onClose(); }
    setTimeout(() => { document.addEventListener('pointerdown', away, true); document.addEventListener('keydown', esc); });
    return close;
  }

  // Toasts: short messages bottom right, optionally with one action (Undo).
  const toasts = el('div', {class: 'uktoasts', 'aria-live': 'polite'});
  root.append(toasts);
  function toast(msg, action, onAction, ms = 4000) {
    const t = el('div', {class: 'uktoast'}, el('span', {text: msg}));
    if (action) t.append(el('button', {type: 'button', text: action, onclick: () => { onAction && onAction(); t.remove(); }}));
    toasts.append(t);
    setTimeout(() => t.remove(), ms);
  }

  // Sections and cards.
  const sections = [];
  function section(id, title, intro) {
    const grid = el('div', {class: 'ukgrid'});
    const s = el('section', {class: 'uksec', id: 'uk-' + id}, el('h2', {class: 'uksech', text: title}), el('p', {class: 'note', text: intro}), grid);
    root.append(s);
    sections.push(s);
    return grid;
  }
  function card(grid, name, good, build, wide) {
    const body = el('div');
    grid.append(el('div', {class: 'card ukcard' + (wide ? ' wide' : ''), 'data-search': (name + ' ' + good).toLowerCase()},
      el('h3', {class: 'ukname', text: name}), el('p', {class: 'note ukgood'}, el('b', {text: 'Good for: '}), good), body));
    try { build(body); } catch (err) { console.error(err); body.append(el('p', {class: 'note', text: 'This example failed: ' + err.message})); }
  }
  function segmented(options, start, onChange, label) {
    const g = el('div', {class: 'ukseg', role: 'group', 'aria-label': label || 'Options'});
    options.forEach((o, i) => g.append(el('button', {type: 'button', 'aria-pressed': String(i === start), text: o})));
    g.addEventListener('click', e => {
      const b = e.target.closest('button');
      if (!b) return;
      g.querySelectorAll('button').forEach(x => x.setAttribute('aria-pressed', String(x === b)));
      onChange(b.textContent, [...g.children].indexOf(b));
    });
    return g;
  }
  function sparkline(values, w = 120, h = 28) {
    const max = Math.max(...values, 1), step = w / Math.max(values.length - 1, 1);
    const pts = values.map((v, i) => `${(i * step).toFixed(1)},${(h - 2 - v / max * (h - 4)).toFixed(1)}`).join(' ');
    const s = svgEl('svg', {width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': 'true'});
    s.append(svgEl('polyline', {points: pts, fill: 'none', stroke: 'var(--accent)', 'stroke-width': 1.8, 'stroke-linejoin': 'round'}));
    return s;
  }
  const yearCounts = (() => {
    if (!UK.years.length) return [];
    const y0 = UK.years[0][0], out = new Array(UK.years[UK.years.length - 1][0] - y0 + 1).fill(0);
    UK.years.forEach(([y, c]) => { out[y - y0] = c; });
    return out;
  })();

  // ------------------------------------------------------------------ the toolbar: find, theme, spacing, jump
  const find = el('input', {type: 'search', placeholder: 'Find an element (table, modal, PDF…)', 'aria-label': 'Find an element'});
  const jump = el('nav', {class: 'ukjump', 'aria-label': 'Sections'});
  tools.append(find,
    el('span', {class: 'note'}, 'Theme '), segmented(['System', 'Light', 'Dark'], 0, (v) => {
      if (v === 'System') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', v.toLowerCase());
    }, 'Theme'),
    el('span', {class: 'note'}, 'Spacing '), segmented(['Comfortable', 'Compact'], 0, (v) => root.classList.toggle('compact', v === 'Compact'), 'Spacing'),
    jump);
  find.addEventListener('input', () => {
    const q = find.value.trim().toLowerCase();
    for (const s of sections) {
      let shown = 0;
      s.querySelectorAll('.ukcard').forEach(c => { const on = !q || c.dataset.search.includes(q); c.hidden = !on; shown += on; });
      s.hidden = !shown;
    }
  });

  // ================================================================== 1. layout and navigation
  const L = section('nav', 'Layout and navigation', 'How people find their way around: the explorer has 20 tabs, so this matters.');

  card(L, 'Tabs', 'switching between views of one thing, like a paper\'s overview, examples and references (← → move between them)', b => {
    const P = UK.table[0] || {};
    const texts = [`${P.title} (${P.year || 'no year'}), extracted by ${P.by}.`, `${plural(P.n || 0, 'defect example')}, ${fmt(P.verified)} verified.`,
      'Its reference list, each with a DOI and whether a free copy was found.'];
    const list = el('div', {class: 'uktabs', role: 'tablist'}), panel = el('div', {class: 'uktabpanel', role: 'tabpanel'});
    ['Overview', 'Examples', 'References'].forEach((n, i) => list.append(el('button', {type: 'button', role: 'tab', text: n})));
    const show = i => {
      [...list.children].forEach((t, j) => { t.setAttribute('aria-selected', String(i === j)); t.tabIndex = i === j ? 0 : -1; });
      panel.textContent = texts[i];
    };
    list.addEventListener('click', e => { const t = e.target.closest('[role=tab]'); if (t) show([...list.children].indexOf(t)); });
    list.addEventListener('keydown', e => {
      const i = [...list.children].indexOf(document.activeElement);
      if (i < 0 || (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft')) return;
      const j = (i + (e.key === 'ArrowRight' ? 1 : 2)) % 3;
      show(j); list.children[j].focus();
    });
    b.append(list, panel);
    show(0);
  });

  card(L, 'Segmented control', 'two to five options that change how the same data is shown: list, cards or table; when it was detected', b => {
    const out = el('div', {class: 'note ukout'});
    b.append(el('div', {class: 'ukstack'},
      el('div', {}, segmented(['List', 'Cards', 'Table'], 0, v => { out.textContent = 'Showing the papers as a ' + v.toLowerCase(); }, 'View')),
      el('div', {}, segmented(['In situ', 'Between layers', 'After the build'], 0, v => { out.textContent = 'Detections: ' + v.toLowerCase(); }, 'When'))), out);
  });

  card(L, 'Sidebar navigation', 'many pages grouped by purpose, with counts of what\'s waiting: more than a top bar can hold', b => {
    const groups = [['Look at the data', [['◫', 'Examples', T.examples], ['▦', 'Defect × sensor'], ['☰', 'Papers', T.papers]]],
      ['Readings', [['⚙', 'Equipment'], ['◉', 'Cameras'], ['♪', 'Microphones'], ['✓', 'Accuracy']]],
      ['Work', [['＋', 'Add papers', T.papers - T.extracted], ['▶', 'Jobs']]]];
    const nav = el('nav', {class: 'uknav', 'aria-label': 'Example navigation'});
    for (const [g, items] of groups) {
      const box = el('div');
      const head = el('button', {type: 'button', class: 'grp', 'aria-expanded': 'true'}, el('span', {text: '▾'}), g);
      head.addEventListener('click', () => {
        const open = head.getAttribute('aria-expanded') !== 'true';
        head.setAttribute('aria-expanded', String(open)); head.firstChild.textContent = open ? '▾' : '▸'; box.hidden = !open;
      });
      items.forEach(([ico, name, n]) => box.append(el('a', {href: '#', class: name === 'Examples' ? 'on' : ''},
        el('span', {class: 'ico', 'aria-hidden': 'true', text: ico}), name, n != null ? el('span', {class: 'n', text: fmt(n)}) : null)));
      nav.append(head, box);
    }
    nav.addEventListener('click', e => {
      const a = e.target.closest('a');
      if (!a) return;
      e.preventDefault();
      nav.querySelectorAll('a').forEach(x => x.classList.toggle('on', x === a));
    });
    b.append(nav);
  });

  card(L, 'Breadcrumbs', 'showing where a page sits (Papers › 2025 › one paper) and getting back up a level in one click', b => {
    const P = UK.table[0] || {};
    b.append(el('nav', {class: 'ukcrumbs', 'aria-label': 'Breadcrumb'}, el('a', {href: '#', text: 'Papers'}), '›',
      el('a', {href: '#', text: String(P.year || 'No year')}), '›', el('span', {'aria-current': 'page', text: short(P.title, 50)})));
  });

  card(L, 'Stepper', 'a workflow done in order, like Add papers: find, free copies, by hand, add, extract', b => {
    const steps = [['Find', 'Search the references and the web for papers you don\'t have.'], ['Free copies', 'Download legal open-access PDFs.'],
      ['By hand', 'Get the rest through the library, then drop them in.'], ['Add', 'Add the PDFs to the database and read their text.'],
      ['Extract', 'Have a model read each paper for its defect examples.']];
    let cur = 0;
    const ol = el('ol', {class: 'ukstep', style: 'padding:0;margin:0 0 10px'}), text = el('p', {class: 'note', style: 'margin:0 0 10px'});
    const back = btn('quiet', 'Back', () => go(cur - 1)), next = btn('pri', 'Next', () => go(cur + 1));
    function go(i) {
      cur = Math.max(0, Math.min(steps.length - 1, i));
      ol.replaceChildren(...steps.map(([n], j) => el('li', {class: j < cur ? 'done' : j === cur ? 'cur' : '', 'aria-current': j === cur ? 'step' : null},
        el('span', {class: 'dot', text: j < cur ? '✓' : String(j + 1)}), n)));
      text.textContent = `Step ${cur + 1}: ${steps[cur][1]}`;
      back.disabled = cur === 0; next.textContent = cur === steps.length - 1 ? 'Finish' : 'Next';
    }
    b.append(ol, text, el('div', {class: 'ukrow'}, back, next));
    go(1);
  });

  card(L, 'Accordion', 'long help or settings in short, named parts, one open at a time (the browser\'s own <details name>)', b => {
    const items = [['What counts as a defect example', 'One defect type observed in the paper\'s own experiment, with the material, process, causes, detections and fixes.'],
      ['Evidence rules', 'Every fact carries a page number and a word-for-word quote, checked against the paper\'s text.'],
      ['When was it detected', 'In situ (arc on), between layers (arc off, during the build) or after the build.']];
    b.append(el('div', {class: 'ukacc'}, items.map(([s, p], i) => el('details', {name: 'ukacc', open: i === 0}, el('summary', {text: s}), el('p', {text: p})))));
  });

  card(L, 'List and detail', 'going through papers one by one without losing your place in the list (like a mail app)', b => {
    const list = el('div', {class: 'list', role: 'list'}), detail = el('div', {class: 'detail'});
    const show = (p, button) => {
      list.querySelectorAll('button').forEach(x => x.setAttribute('aria-current', String(x === button)));
      detail.replaceChildren(el('b', {text: p.title}), el('dl', {class: 'ukkv', style: 'margin-top:8px'},
        el('dt', {text: 'Year'}), el('dd', {text: p.year || '—'}), el('dt', {text: 'Type'}), el('dd', {text: p.type || '—'}),
        el('dt', {text: 'Examples'}), el('dd', {text: `${p.n} (${p.verified} verified)`}), el('dt', {text: 'Extracted by'}), el('dd', {text: p.by})),
        el('p', {}, el('a', {href: '/paper/' + encodeURIComponent(p.slug), text: 'Open the paper\'s page →'})));
    };
    UK.table.slice(0, 10).forEach(p => {
      const x = el('button', {type: 'button', text: short(p.title, 70)});
      x.addEventListener('click', () => show(p, x));
      list.append(x);
    });
    b.append(el('div', {class: 'ukmd'}, list, detail));
    if (UK.table.length) show(UK.table[0], list.firstChild);
  });

  card(L, 'Command palette', 'getting anywhere or doing anything by typing, without hunting through menus. Try ⌘K / Ctrl+K anywhere on this page', b => {
    const pages = ['Examples', 'Defect × sensor', 'Equipment', 'Cameras', 'Microphones', 'Accuracy', 'Datasets', 'Relevance', 'Cause web',
      'Adjacent fields', 'Authors', 'Papers', 'Second opinion', 'Similar passages', 'Citation graph', 'Add papers', 'Jobs', 'Backup', 'Help'];
    const cmds = [...pages.map(p => ['Go to', p]), ['Do', 'Extract the papers waiting'], ['Do', 'Back up now'], ['Do', 'Run a second opinion'],
      ...UK.table.slice(0, 40).map(p => ['Paper', p.title])];
    const dlg = el('dialog', {class: 'ukpal', 'aria-label': 'Command palette'});
    const input = el('input', {type: 'text', placeholder: 'Type a page, a paper or an action…', 'aria-label': 'Search commands'});
    const ul = el('ul', {role: 'listbox'});
    dlg.append(input, ul);
    root.append(dlg);
    let hits = [], on = 0;
    const render = () => {
      const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      hits = cmds.filter(([, t]) => words.every(w => t.toLowerCase().includes(w))).slice(0, 12);
      on = Math.min(on, Math.max(hits.length - 1, 0));
      ul.replaceChildren(...hits.map(([k, t], i) => el('li', {role: 'option', class: i === on ? 'on' : '', 'aria-selected': String(i === on)},
        el('span', {text: short(t, 70)}), el('span', {class: 'k', text: k}))));
      if (!hits.length) ul.append(el('li', {class: 'note', text: 'Nothing matches'}));
    };
    const pick = i => { if (!hits[i]) return; dlg.close(); toast(`${hits[i][0]}: ${short(hits[i][1], 60)}`); };
    input.addEventListener('input', () => { on = 0; render(); });
    input.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); on = (on + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % Math.max(hits.length, 1); render(); }
      if (e.key === 'Enter') { e.preventDefault(); pick(on); }
    });
    ul.addEventListener('click', e => { const li = e.target.closest('li'); if (li) pick([...ul.children].indexOf(li)); });
    dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });     // a click on the backdrop
    const open = () => { input.value = ''; on = 0; render(); dlg.showModal(); input.focus(); };
    document.addEventListener('keydown', e => { if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); open(); } });
    b.append(el('div', {class: 'ukrow'}, btn('sec', 'Open the palette', open), el('span', {class: 'note'}, el('kbd', {text: '⌘'}), ' ', el('kbd', {text: 'K'}))));
  });

  // ================================================================== 2. showing data
  const D = section('data', 'Showing data', 'Numbers, lists and records from the database, each shown a different way.');

  card(D, 'Stat tiles', 'the few numbers that matter at a glance, at the top of a dashboard or a tab', b => {
    const ring = pct => {
      const r = 16, c = 2 * Math.PI * r, s = svgEl('svg', {width: 40, height: 40, viewBox: '0 0 40 40', 'aria-hidden': 'true'});
      s.append(svgEl('circle', {cx: 20, cy: 20, r, fill: 'none', stroke: 'var(--line)', 'stroke-width': 5}),
        svgEl('circle', {cx: 20, cy: 20, r, fill: 'none', stroke: 'var(--ok)', 'stroke-width': 5, 'stroke-dasharray': `${c * pct} ${c}`, transform: 'rotate(-90 20 20)', 'stroke-linecap': 'round'}));
      return s;
    };
    const pe = T.papers ? T.extracted / T.papers : 0, pv = T.examples ? T.verified / T.examples : 0;
    b.append(el('div', {class: 'uktiles'},
      el('div', {class: 'uktile'}, el('div', {class: 'l', text: 'Papers'}), el('div', {class: 'v', text: fmt(T.papers)}), sparkline(yearCounts)),
      el('div', {class: 'uktile'}, el('div', {class: 'l', text: 'Extracted'}), el('div', {class: 'v', text: fmt(T.extracted)}),
        el('div', {class: 'ukbar', title: Math.round(pe * 100) + '%'}, el('i', {style: `width:${pe * 100}%`}))),
      el('div', {class: 'uktile'}, el('div', {class: 'l', text: 'Defect examples'}), el('div', {class: 'v', text: fmt(T.examples)}),
        el('div', {class: 'l', text: fmt(T.in_situ) + ' in-situ detections'})),
      el('div', {class: 'uktile'}, el('div', {class: 'l', text: 'Verified'}), el('div', {class: 'v', text: Math.round(pv * 100) + '%'}), ring(pv))));
  });

  card(D, 'Data table', 'many records with sorting, a filter, ticking rows for a bulk action, and pages. Click a heading to sort', b => {
    const cols = [['title', 'Title'], ['year', 'Year', 1], ['type', 'Type'], ['n', 'Examples', 1], ['verified', 'Verified', 1], ['by', 'Extracted by']];
    let sortKey = 'year', dir = -1, page = 0, q = '';
    const picked = new Set(), PER = 8;
    const filter = el('input', {class: 'ukin', type: 'search', placeholder: 'Filter by title…', 'aria-label': 'Filter the table'});
    const bulk = el('div', {class: 'ukbulk', hidden: true});
    const table = el('table', {class: 'uktable'}), pager = el('div', {class: 'ukpager'});
    function rows() {
      const r = UK.table.filter(p => !q || p.title.toLowerCase().includes(q));
      return r.sort((a, c) => ((a[sortKey] ?? '') > (c[sortKey] ?? '') ? 1 : (a[sortKey] ?? '') < (c[sortKey] ?? '') ? -1 : 0) * dir);
    }
    function draw() {
      const all = rows(), pages = Math.max(1, Math.ceil(all.length / PER));
      page = Math.min(page, pages - 1);
      const shown = all.slice(page * PER, page * PER + PER);
      const head = el('tr', {}, el('th', {}, el('input', {type: 'checkbox', 'aria-label': 'Tick all on this page',
        onchange: e => { shown.forEach(p => e.target.checked ? picked.add(p.slug) : picked.delete(p.slug)); draw(); }})),
      cols.map(([k, label, num]) => el('th', {class: num ? 'num' : '', 'aria-sort': k === sortKey ? (dir > 0 ? 'ascending' : 'descending') : null},
        el('button', {type: 'button', onclick: () => { dir = k === sortKey ? -dir : (num ? -1 : 1); sortKey = k; draw(); }},
          label + (k === sortKey ? (dir > 0 ? ' ▲' : ' ▼') : '')))));
      head.firstChild.firstChild.checked = shown.length > 0 && shown.every(p => picked.has(p.slug));
      table.replaceChildren(el('thead', {}, head), el('tbody', {}, shown.map(p => el('tr', {class: picked.has(p.slug) ? 'sel' : ''},
        el('td', {}, el('input', {type: 'checkbox', checked: picked.has(p.slug), 'aria-label': 'Tick ' + p.title,
          onchange: e => { e.target.checked ? picked.add(p.slug) : picked.delete(p.slug); draw(); }})),
        cols.map(([k, , num]) => el('td', {class: num ? 'num' : '', title: k === 'title' ? p.title : null, text: k === 'title' ? short(p.title, 60) : (p[k] ?? '—')}))))));
      pager.replaceChildren(el('span', {class: 'note', text: `${all.length} papers`}), btn('quiet', '‹', () => { page--; draw(); }, {disabled: page === 0, 'aria-label': 'Previous page'}),
        el('span', {text: `${page + 1} / ${pages}`}), btn('quiet', '›', () => { page++; draw(); }, {disabled: page >= pages - 1, 'aria-label': 'Next page'}));
      bulk.hidden = !picked.size;
      bulk.replaceChildren(el('b', {text: plural(picked.size, 'paper') + ' ticked'}), btn('link', 'Run a second opinion', () => toast(`Would check ${plural(picked.size, 'paper')}`)),
        btn('link', 'Export as CSV', () => toast('Would download a CSV')), btn('link', 'Clear', () => { picked.clear(); draw(); }));
    }
    filter.addEventListener('input', () => { q = filter.value.trim().toLowerCase(); page = 0; draw(); });
    b.append(el('div', {class: 'ukstack'}, filter, bulk, el('div', {class: 'uktablewrap'}, table)), pager);
    draw();
  }, true);

  card(D, 'Cards', 'browsing papers by eye, with a few facts and a bar each, when there are tens rather than thousands', b => {
    b.append(el('div', {class: 'ukcards'}, UK.table.slice(0, 6).map(p => el('a', {href: '/paper/' + encodeURIComponent(p.slug), class: 'ukpc', style: 'color:inherit;text-decoration:none'},
      el('span', {class: 't', text: p.title}),
      el('div', {class: 'ukbar', title: `${p.verified} of ${p.n} verified`}, el('i', {style: `width:${p.n ? p.verified / p.n * 100 : 0}%;background:var(--ok)`})),
      el('div', {class: 'meta'}, badge('mute', String(p.year || '—')), el('span', {class: 'note', text: plural(p.n, 'example')}))))));
  });

  card(D, 'Badges and status', 'a state at a glance (verified, flagged, when it was detected, a job running), always with words as well as colour', b => {
    b.append(el('div', {class: 'ukstack'},
      el('div', {class: 'ukrow'}, badge('ok', 'verified'), badge('warn', 'flagged'), badge('warn', 'suspect'), badge('bad', 'unsupported'), badge('mute', 'not judged')),
      el('div', {class: 'ukrow'}, badge('info', 'In situ'), badge('mute', 'Between layers'), badge('mute', 'After the build'), badge('info', 'agent')),
      el('div', {class: 'ukrow note'}, el('span', {}, el('i', {class: 'ukdotst run'}), 'running'), el('span', {}, el('i', {class: 'ukdotst done'}), 'done'),
        el('span', {}, el('i', {class: 'ukdotst err'}), 'error'), el('span', {}, el('i', {class: 'ukdotst stop'}), 'stopped'),
        el('span', {}, 'Add papers ', el('span', {class: 'count-pill', text: fmt(T.papers - T.extracted)})))));
  });

  card(D, 'Progress and meters', 'long jobs (how far, what failed) and limits (today\'s spending against the daily budget)', b => {
    const done = T.extracted, total = T.papers;
    const live = el('div', {class: 'ukbar'}, el('i', {style: 'width:0%'})), liveText = el('div', {class: 'note'});
    let pct = 0, timer = null;
    const run = () => {
      clearInterval(timer); pct = 0;
      timer = setInterval(() => { pct = Math.min(100, pct + 4); live.firstChild.style.width = pct + '%'; liveText.textContent = `${Math.round(pct * 1.2)} of 120 papers read`; if (pct >= 100) clearInterval(timer); }, 120);
    };
    const meter = (spent, limit) => {
      const r = spent / limit, col = r >= 1 ? 'var(--bad)' : r > 0.8 ? 'var(--warn)' : 'var(--ok)';
      return el('div', {}, el('div', {class: 'note', text: `Spent today $${spent.toFixed(2)} of $${limit.toFixed(2)}`}),
        el('div', {class: 'ukbar', role: 'meter', 'aria-valuenow': spent, 'aria-valuemax': limit}, el('i', {style: `width:${Math.min(100, r * 100)}%;background:${col}`})));
    };
    b.append(el('div', {class: 'ukstack'},
      el('div', {}, el('div', {class: 'note', text: `${fmt(done)} of ${fmt(total)} papers extracted`}), el('div', {class: 'ukbar', role: 'progressbar', 'aria-valuenow': done, 'aria-valuemax': total}, el('i', {style: `width:${done / total * 100}%`}))),
      el('div', {}, el('div', {class: 'note', text: 'Working, no end known (indeterminate)'}), el('div', {class: 'ukbar ind'}, el('i'))),
      el('div', {}, el('div', {class: 'note', text: '120 papers: 84 done, 6 failed, 30 to go (segmented)'}), el('div', {class: 'ukbar seg'},
        el('i', {style: 'width:70%;background:var(--ok)'}), el('i', {style: 'width:5%;background:var(--bad)'}), el('i', {style: 'width:25%;background:var(--line)'}))),
      meter(0.42, 1), meter(0.91, 1),
      el('div', {}, el('div', {class: 'ukrow'}, btn('sec', 'Start a pretend job', run)), live, liveText)));
  });

  card(D, 'Small charts', 'a trend or a ranking beside other content, without a full chart: papers per year, the commonest defects', b => {
    const max = Math.max(...UK.defects.map(d => d.n), 1);
    const y0 = UK.years.length ? UK.years[0][0] : '', y1 = UK.years.length ? UK.years[UK.years.length - 1][0] : '';
    b.append(el('div', {class: 'ukstack'},
      el('div', {}, el('div', {class: 'note', text: `Papers per year, ${y0}–${y1}`}), sparkline(yearCounts, 320, 50)),
      el('div', {class: 'ukbars'}, UK.defects.slice(0, 7).map(d => el('div', {class: 'r', title: `${d.name}: ${d.n} examples`},
        el('span', {text: d.name}), el('div', {class: 'ukbar', style: 'height:10px'}, el('i', {style: `width:${d.n / max * 100}%`})), el('span', {class: 'note', text: fmt(d.n)}))))));
  });

  card(D, 'Heat map', 'two categories crossed, like defects by the sensors that found them: where the evidence is, and the gaps', b => {
    const M = UK.matrix, val = {};
    M.cells.forEach(([d, s, n]) => { val[d + '|' + s] = n; });
    const max = Math.max(...M.cells.map(c => c[2]), 1);
    b.append(el('div', {style: 'overflow-x:auto'}, el('table', {class: 'ukheat'},
      el('tr', {}, el('th'), M.sensors.map(s => el('th', {class: 'col'}, el('span', {text: short(s, 18), title: s})))),
      M.defects.map(d => el('tr', {}, el('th', {class: 'row', text: d}), M.sensors.map(s => {
        const n = val[d + '|' + s] || 0, a = n ? 12 + 78 * n / max : 0;
        return el('td', {}, el('div', {title: `${d} found by ${s}: ${plural(n, 'example')}`,
          style: `background:${n ? `color-mix(in srgb, var(--accent) ${a}%, transparent)` : 'var(--chip)'};color:${a > 55 ? 'var(--panel)' : 'var(--ink)'}`, text: n || ''}));
      }))))));
  });

  card(D, 'Evidence quotes', 'the heart of this tool: a claim with the paper\'s own words, the page, and whether the quote was found there', b => {
    const E = UK.example;
    if (!E) { b.append(el('p', {class: 'note', text: 'No verified example in the database yet.'})); return; }
    const fact = f => {
      const tags = el('div', {class: 'ukrow'}, badge(f.kind === 'detection' ? 'info' : 'mute', f.kind),
        f.timing ? badge('mute', f.timing.replace('_', ' ')) : null,
        f.support === 'supported' ? badge('ok', 'supported') : f.support === 'unsupported' ? badge('bad', 'unsupported') : null);
      const where = f.found === 'found' ? el('span', {style: 'color:var(--ok)', text: '✓ found on'})
        : el('span', {style: 'color:var(--warn)', text: '⚠ ' + String(f.found).replace('_', ' ')});
      const page = el('a', {href: '/pdfof/' + encodeURIComponent(E.slug) + '#page=' + f.page, target: '_blank', rel: 'noopener', text: 'page ' + f.page});
      return el('div', {class: 'ukfact'}, tags, el('div', {class: 'claim', style: 'margin-top:4px', text: f.text}),
        el('blockquote', {class: 'ukquote'}, '“' + f.quote + '”', el('div', {class: 'src'}, where, page)));
    };
    b.append(el('div', {class: 'ukrow'}, el('b', {text: E.defect}), E.material ? badge('mute', E.material) : null, badge('ok', 'verified')),
      el('div', {class: 'note', style: 'margin:4px 0 6px'}, el('a', {href: '/paper/' + encodeURIComponent(E.slug), text: short(E.title, 80)}), ` (${E.year})`),
      E.facts.map(fact));
  });

  card(D, 'Key–value list', 'the details of one record (a paper, a camera, a dataset), easy to scan down', b => {
    const P = UK.table[0] || {};
    b.append(el('dl', {class: 'ukkv'}, [['Title', P.title], ['Year', P.year], ['Type', P.type], ['Defect examples', P.n],
      ['Verified', P.verified], ['Extracted by', P.by], ['Paper id', P.slug]].map(([k, v]) => [el('dt', {text: k}), el('dd', {text: v ?? '—'})])));
  });

  card(D, 'Activity timeline', 'what happened, newest first: background jobs, changes, who did what', b => {
    const cls = {done: 'done', running: 'run', queued: 'run', error: 'err', stopped: 'stop', interrupted: 'stop'};
    b.append(UK.jobs.length ? el('ul', {class: 'uktl'}, UK.jobs.map(j => el('li', {}, el('i', {class: 'ukdotst ' + (cls[j.status] || 'stop')}),
      el('div', {text: j.label}), el('div', {class: 'note', text: `${j.status} · ${ago(j.finished || j.started)}`}))))
      : el('p', {class: 'note', text: 'No jobs yet.'}));
  });

  card(D, 'Tree', 'things in groups within groups: defects in their groups, sensors by how they sense', b => {
    const ul = el('ul', {class: 'uktree', role: 'tree'});
    UK.tree.forEach((g, i) => {
      const kids = el('ul', {role: 'group', hidden: i > 0});
      g.items.forEach(n => kids.append(el('li', {class: 'leaf', role: 'treeitem', text: n})));
      const tw = el('button', {type: 'button', class: 'tw', 'aria-expanded': String(i === 0)}, el('span', {text: i === 0 ? '▾' : '▸'}), g.group, el('span', {class: 'n', text: g.items.length}));
      tw.addEventListener('click', () => { const open = kids.hidden; kids.hidden = !open; tw.setAttribute('aria-expanded', String(open)); tw.firstChild.textContent = open ? '▾' : '▸'; });
      ul.append(el('li', {role: 'treeitem'}, tw, kids));
    });
    b.append(ul);
  });

  card(D, 'Empty state', 'saying clearly that nothing matched, why, and what to do next, instead of a blank space', b => {
    const glass = svgEl('svg', {width: 34, height: 34, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.6, 'aria-hidden': 'true'});
    glass.append(svgEl('circle', {cx: 11, cy: 11, r: 6.5}), svgEl('path', {d: 'M16 16l4.5 4.5'}));
    b.append(el('div', {class: 'ukempty'}, glass, el('b', {text: 'No examples match these filters'}),
      'Porosity, detected in situ, by a microphone, in titanium alloys.', el('div', {class: 'ukrow', style: 'justify-content:center;margin-top:10px'},
        btn('sec', 'Clear the filters', () => toast('Filters cleared')), btn('link', 'Search the web for papers', () => toast('Would open Add papers')))));
  });

  card(D, 'Loading placeholders', 'showing the shape of what\'s coming while a slow page or search loads, so the page doesn\'t jump', b => {
    const box = el('div');
    const load = () => {
      box.replaceChildren(...[90, 70, 80, 60].map(w => el('div', {class: 'ukskel', style: `width:${w}%`})));
      setTimeout(() => box.replaceChildren(...UK.table.slice(0, 4).map(p => el('div', {class: 'note', style: 'margin:6px 0', text: short(p.title, 80)}))), 1400);
    };
    b.append(box, el('div', {class: 'ukrow'}, btn('sec', 'Load again', load)));
    load();
  });

  // ================================================================== 3. inputs and filters
  const I = section('inputs', 'Inputs and filters', 'Ways to type, choose, filter and change things.');

  card(I, 'Buttons', 'one main action per area (filled), quieter ones beside it, a red one for removing things, and a busy state', b => {
    const busy = btn('pri', 'Extract', () => {
      busy.disabled = true; busy.replaceChildren(el('span', {class: 'ukspin'}), 'Extracting…');
      setTimeout(() => { busy.disabled = false; busy.replaceChildren('Extract'); toast('Done (pretend)'); }, 1500);
    });
    b.append(el('div', {class: 'ukstack'},
      el('div', {class: 'ukrow'}, btn('pri', 'Primary'), btn('sec', 'Secondary'), btn('quiet', 'Quiet'), btn('danger', 'Delete'), btn('link', 'Link')),
      el('div', {class: 'ukrow'}, busy, btn('pri', 'Disabled', null, {disabled: true}), btn('quiet icon', '⟳', () => toast('Refreshed'), {'aria-label': 'Refresh', 'data-tip': 'Refresh'}),
        btn('quiet icon', '⤓', () => toast('Downloaded'), {'aria-label': 'Download', 'data-tip': 'Download'})),
      el('div', {class: 'ukgroup', role: 'group', 'aria-label': 'Zoom'}, btn('quiet', '−', null, {'aria-label': 'Zoom out'}), btn('quiet', '100%'), btn('quiet', '+', null, {'aria-label': 'Zoom in'}))));
  });

  card(I, 'Text fields', 'typing a search, a research direction or a limit, with a label, a hint, an error and a unit', b => {
    const search = el('input', {class: 'ukin', type: 'text', placeholder: 'Search papers…', 'aria-label': 'Search papers'});
    const clear = el('button', {type: 'button', 'aria-label': 'Clear', text: '×', hidden: true, onclick: () => { search.value = ''; clear.hidden = true; search.focus(); }});
    search.addEventListener('input', () => { clear.hidden = !search.value; });
    const budget = el('input', {class: 'ukin', type: 'number', value: '1.00', step: '0.25', min: '0', 'aria-label': 'Daily limit'});
    const msg = el('span', {class: 'note'});
    budget.addEventListener('input', () => { const bad = !(Number(budget.value) >= 0 && Number(budget.value) <= 50); budget.classList.toggle('err', bad); msg.className = 'note' + (bad ? ' err' : ''); msg.textContent = bad ? 'Between $0 and $50' : 'Stops for the day at this amount'; });
    budget.dispatchEvent(new Event('input'));
    const area = el('textarea', {class: 'ukin', rows: 3, maxlength: 400, placeholder: 'What you\'re after right now…', 'aria-label': 'Research direction'});
    const count = el('span', {class: 'note', text: '0 / 400'});
    area.addEventListener('input', () => { count.textContent = `${area.value.length} / 400`; });
    b.append(el('div', {class: 'ukstack'}, el('div', {class: 'uksearch'}, search, clear),
      el('label', {class: 'ukfield'}, el('span', {text: 'Daily limit'}), el('div', {class: 'ukaffix'}, el('span', {class: 'ukpre', text: '$'}), budget), msg),
      el('label', {class: 'ukfield'}, el('span', {text: 'Research direction'}), area, count)));
  });

  card(I, 'Choices', 'yes/no settings (a switch acts at once; a checkbox waits for Save), picking one of a few, or one of many', b => {
    const sw = (label, on) => {
      const s = el('button', {type: 'button', role: 'switch', 'aria-checked': String(on), 'aria-label': label});
      s.addEventListener('click', () => { const v = s.getAttribute('aria-checked') !== 'true'; s.setAttribute('aria-checked', String(v)); toast(`${label}: ${v ? 'on' : 'off'}`); });
      return el('span', {class: 'ukswitch'}, s, label);
    };
    b.append(el('div', {class: 'ukstack'},
      el('div', {class: 'ukrow'}, sw('Research agent', true), sw('Download free copies', false)),
      el('div', {class: 'ukrow'}, el('label', {class: 'note'}, el('input', {type: 'checkbox', checked: true}), ' Verified only'), el('label', {class: 'note'}, el('input', {type: 'checkbox'}), ' Include reviews')),
      el('fieldset', {style: 'border:0;padding:0;margin:0'}, el('legend', {class: 'note', text: 'Model'}), el('div', {class: 'ukrow'},
        ['Claude Haiku', 'Claude Opus', 'Local model'].map((m, i) => el('label', {class: 'note'}, el('input', {type: 'radio', name: 'ukmodel', checked: i === 0}), ' ' + m)))),
      el('select', {class: 'ukin', 'aria-label': 'Defect'}, UK.defects.map(d => el('option', {text: d.name})))));
  });

  card(I, 'Tags with suggestions', 'picking several names from a long list by typing a few letters: defects, sensors, materials', b => {
    const names = [...UK.defects.map(d => d.name), ...UK.sensors.map(s => s.name)];
    const chosen = ['Porosity'].filter(n => names.includes(n));
    const box = el('div', {class: 'uktags'}), input = el('input', {type: 'text', placeholder: 'Add a defect or sensor…', 'aria-label': 'Add a tag', role: 'combobox', 'aria-expanded': 'false'});
    let menu = null, on = 0, hits = [];
    const draw = () => box.replaceChildren(...chosen.map((n, i) => el('span', {class: 'uktag'}, n, el('button', {type: 'button', 'aria-label': 'Remove ' + n, text: '×',
      onclick: () => { chosen.splice(i, 1); draw(); input.focus(); }}))), input);
    const closeMenu = () => { if (menu) menu.remove(); menu = null; input.setAttribute('aria-expanded', 'false'); };
    const add = n => { if (n && !chosen.includes(n)) chosen.push(n); input.value = ''; closeMenu(); draw(); input.focus(); };
    const suggest = () => {
      const q = input.value.trim().toLowerCase();
      hits = q ? names.filter(n => n.toLowerCase().includes(q) && !chosen.includes(n)).slice(0, 8) : [];
      closeMenu();
      if (!hits.length) return;
      on = Math.min(on, hits.length - 1);
      menu = el('div', {class: 'ukmenu', role: 'listbox', style: 'left:0;top:100%'}, hits.map((h, i) => el('button', {type: 'button', role: 'option', class: i === on ? 'on' : '', text: h, onclick: () => add(h)})));
      box.append(menu); input.setAttribute('aria-expanded', 'true');
    };
    input.addEventListener('input', () => { on = 0; suggest(); });
    input.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' && hits.length) { e.preventDefault(); on = (on + 1) % hits.length; suggest(); }
      else if (e.key === 'ArrowUp' && hits.length) { e.preventDefault(); on = (on + hits.length - 1) % hits.length; suggest(); }
      else if (e.key === 'Enter') { e.preventDefault(); add(hits[on]); }
      else if (e.key === 'Backspace' && !input.value && chosen.length) { chosen.pop(); draw(); input.focus(); }
      else if (e.key === 'Escape') closeMenu();
    });
    input.addEventListener('blur', () => setTimeout(closeMenu, 150));
    b.append(box);
    draw();
  });

  card(I, 'Sliders', 'a number in a range (a similarity cut-off) or a range of two (years), with the result shown as you move', b => {
    const cut = el('input', {class: 'ukslider', type: 'range', min: 0.6, max: 0.95, step: 0.01, value: 0.8, 'aria-label': 'Similarity cut-off'});
    const cutOut = el('div', {class: 'note'});
    cut.addEventListener('input', () => { cutOut.textContent = `Show passages at least ${Math.round(cut.value * 100)}% similar`; });
    cut.dispatchEvent(new Event('input'));
    if (!UK.years.length) { b.append(cut, cutOut); return; }
    const y0 = UK.years[0][0], y1 = UK.years[UK.years.length - 1][0];
    const lo = el('input', {type: 'range', min: y0, max: y1, value: Math.max(y0, y1 - 10), 'aria-label': 'From year'});
    const hi = el('input', {type: 'range', min: y0, max: y1, value: y1, 'aria-label': 'To year'});
    const fill = el('div', {class: 'fill'}), out = el('div', {class: 'note'});
    const upd = () => {
      if (+lo.value > +hi.value) [lo.value, hi.value] = [hi.value, lo.value];
      const a = (lo.value - y0) / (y1 - y0) * 100, c = (hi.value - y0) / (y1 - y0) * 100;
      fill.style.left = a + '%'; fill.style.width = (c - a) + '%';
      const n = UK.years.filter(([y]) => y >= +lo.value && y <= +hi.value).reduce((s, [, k]) => s + k, 0);
      out.textContent = `${lo.value}–${hi.value}: ${plural(n, 'paper')}`;
    };
    lo.addEventListener('input', upd); hi.addEventListener('input', upd);
    b.append(el('div', {class: 'ukstack'}, el('div', {}, cut, cutOut), el('div', {}, el('div', {class: 'ukrange'}, el('div', {class: 'track'}), fill, lo, hi), out)));
    upd();
  });

  card(I, 'Filter bar', 'narrowing a long list by several things at once, with what\'s active shown as chips you can remove', b => {
    const facets = {Defect: UK.defects.slice(0, 8).map(d => d.name), Sensor: UK.sensors.slice(0, 8).map(s => s.name), When: ['In situ', 'Between layers', 'After the build']};
    const active = {Defect: new Set(['Porosity']), Sensor: new Set(), When: new Set(['In situ'])};
    const bar = el('div', {class: 'ukrow'}), chips = el('div', {class: 'ukrow'});
    const draw = () => {
      bar.replaceChildren(...Object.keys(facets).map(f => {
        const wrap = el('span', {class: 'ukrel'});
        const n = active[f].size;
        const opener = btn(n ? 'sec' : 'quiet', `${f}${n ? ` · ${n}` : ''} ▾`, () => {
          if (wrap.querySelector('.ukmenu')) return;
          const menu = el('div', {class: 'ukmenu', style: 'left:0;top:100%'}, facets[f].map(v => el('label', {},
            el('input', {type: 'checkbox', checked: active[f].has(v), onchange: e => { e.target.checked ? active[f].add(v) : active[f].delete(v); drawChips(); opener.textContent = `${f}${active[f].size ? ` · ${active[f].size}` : ''} ▾`; }}), v)));
          wrap.append(menu);
          dismissable(menu, opener, draw);
        }, {'aria-haspopup': 'true'});
        wrap.append(opener);
        return wrap;
      }));
      drawChips();
    };
    const drawChips = () => {
      const all = Object.entries(active).flatMap(([f, s]) => [...s].map(v => [f, v]));
      chips.replaceChildren(...all.map(([f, v]) => el('span', {class: 'uktag'}, `${f}: ${v}`, el('button', {type: 'button', 'aria-label': `Remove ${v}`, text: '×', onclick: () => { active[f].delete(v); draw(); }}))),
        all.length ? btn('link', 'Clear all', () => { Object.values(active).forEach(s => s.clear()); draw(); }) : el('span', {class: 'note', text: 'No filters: showing everything'}));
    };
    b.append(bar, chips);
    draw();
  });

  card(I, 'Facets with counts', 'filtering when the counts help decide (how many examples each choice leaves), with "show more"', b => {
    const list = el('div', {class: 'ukstack', style: 'gap:2px'}), out = el('div', {class: 'note ukout'});
    let all = false;
    const picked = new Set();
    const draw = () => {
      const items = all ? UK.defects : UK.defects.slice(0, 5);
      list.replaceChildren(...items.map(d => el('label', {class: 'note', style: 'display:flex;gap:8px;margin:2px 0'},
        el('input', {type: 'checkbox', checked: picked.has(d.name), onchange: e => { e.target.checked ? picked.add(d.name) : picked.delete(d.name); sum(); }}),
        el('span', {text: d.name, style: 'color:var(--ink)'}), el('span', {style: 'margin-left:auto', text: fmt(d.n)}))),
        btn('link', all ? 'Show fewer' : `Show ${UK.defects.length - 5} more`, () => { all = !all; draw(); }));
    };
    const sum = () => { const n = UK.defects.filter(d => picked.has(d.name)).reduce((s, d) => s + d.n, 0); out.textContent = picked.size ? `${plural(n, 'example')} with these defects` : 'Tick defects to filter'; };
    b.append(list, out);
    draw(); sum();
  });

  card(I, 'Edit in place', 'changing one value where it\'s shown (a title, a note, a direction) without a separate form. Click the text', b => {
    let value = 'Ways to sense residual stress in steel walls between layers.';
    const view = el('button', {type: 'button', class: 'ukbtn link', style: 'white-space:normal;text-align:left;color:var(--ink)', title: 'Click to edit'});
    const box = el('div');
    const show = () => { view.textContent = value + ' ✎'; box.replaceChildren(view); };
    view.addEventListener('click', () => {
      const ta = el('textarea', {class: 'ukin', rows: 2, style: 'width:100%;box-sizing:border-box', 'aria-label': 'Research direction'});
      ta.value = value;
      const save = () => { value = ta.value.trim() || value; show(); toast('Saved (pretend)'); };
      ta.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); save(); } if (e.key === 'Escape') show(); });
      box.replaceChildren(ta, el('div', {class: 'ukrow', style: 'margin-top:6px'}, btn('pri', 'Save', save), btn('quiet', 'Cancel', show), el('span', {class: 'note', text: 'Enter saves, Esc cancels'})));
      ta.focus(); ta.select();
    });
    b.append(el('div', {class: 'note', text: 'Research direction'}), box);
    show();
  });

  card(I, 'Quick feedback', 'marking a result useful or not in one click, which steers what comes next (like the adjacent-field items)', b => {
    const rows = UK.table.slice(0, 3).map(p => {
      const st = {v: 0};
      const up = btn('quiet icon', '👍', null, {'aria-label': 'Useful', 'aria-pressed': 'false'}), down = btn('quiet icon', '👎', null, {'aria-label': 'Not useful', 'aria-pressed': 'false'});
      const set = v => { st.v = st.v === v ? 0 : v; up.setAttribute('aria-pressed', String(st.v === 1)); down.setAttribute('aria-pressed', String(st.v === -1));
        up.style.background = st.v === 1 ? 'var(--ok-soft)' : ''; down.style.background = st.v === -1 ? 'var(--bad-soft)' : ''; };
      up.addEventListener('click', () => set(1)); down.addEventListener('click', () => set(-1));
      return el('div', {class: 'ukrow', style: 'flex-wrap:nowrap'}, el('span', {class: 'note', style: 'flex:1;min-width:0', text: short(p.title, 60)}), up, down);
    });
    b.append(el('div', {class: 'ukstack'}, rows));
  });

  // ================================================================== 4. feedback and overlays
  const F = section('feedback', 'Feedback and overlays', 'Telling people what happened, asking before costly steps, and things that open on top of the page.');

  card(F, 'Alerts', 'messages that stay on the page: a key is missing, a run finished, the internet dropped', b => {
    const a = (cls, icon, text, action) => el('div', {class: 'ukalert ' + cls, role: cls === 'bad' ? 'alert' : 'status'}, el('span', {class: 'i', 'aria-hidden': 'true', text: icon}),
      el('div', {}, text, action ? el('div', {}, btn('link', action, () => toast(action))) : null), el('button', {type: 'button', class: 'x', 'aria-label': 'Dismiss', text: '×', onclick: e => e.target.closest('.ukalert').remove()}));
    b.append(a('info', 'i', `${fmt(T.papers - T.extracted)} papers are waiting to be extracted.`, 'Estimate the cost'),
      a('ok', '✓', 'Second opinion finished: 48 papers checked, 3 disagreements.'), a('warn', '!', 'LM Studio has no model loaded; local runs will wait.', 'Load a model'),
      a('bad', '✕', 'The Claude API key was refused. Check ANTHROPIC_API_KEY in .env.'));
  });

  card(F, 'Toasts', 'brief news that doesn\'t need an answer (saved, copied), or a chance to undo what just happened', b => {
    b.append(el('div', {class: 'ukrow'}, btn('sec', 'Saved', () => toast('Settings saved')),
      btn('sec', 'Removed, with undo', () => toast('3 papers removed from the list', 'Undo', () => toast('Put back'))),
      btn('sec', 'Copied', () => toast('Link copied'))));
  });

  card(F, 'Confirm before a cost', 'asking before anything that spends money or takes long, with the estimate in the question (the browser\'s own <dialog>)', b => {
    const n = Math.min(12, T.papers - T.extracted) || 12;
    const dlg = el('dialog', {class: 'ukmodal', 'aria-labelledby': 'ukmodalh'},
      el('h3', {id: 'ukmodalh', text: `Extract ${n} papers with Claude Opus?`}),
      el('p', {class: 'note', text: `About $${(n * 0.12).toFixed(2)} (between $${(n * 0.08).toFixed(2)} and $${(n * 0.3).toFixed(2)}), roughly ${Math.ceil(n / 4)} minutes. Papers already sent finish and are kept if you stop.`}),
      el('form', {method: 'dialog', class: 'ukrow'}, el('button', {class: 'ukbtn quiet', value: 'cancel', text: 'Cancel'}), el('button', {class: 'ukbtn pri', value: 'go', text: `Extract ${n}`})));
    dlg.addEventListener('close', () => toast(dlg.returnValue === 'go' ? 'Started (pretend)' : 'Nothing sent'));
    root.append(dlg);
    b.append(btn('pri', `Extract ${n} papers…`, () => { dlg.returnValue = ''; dlg.showModal(); }));
  });

  card(F, 'Side panel', 'details of one row without leaving the list: open a paper\'s summary from a table and close it again', b => {
    const P = UK.table[1] || UK.table[0] || {};
    const dlg = el('dialog', {class: 'ukdrawer', 'aria-label': 'Paper details'},
      el('div', {class: 'ukrow'}, el('b', {text: 'Paper'}), el('form', {method: 'dialog', style: 'margin-left:auto'}, el('button', {class: 'ukbtn quiet icon', 'aria-label': 'Close', text: '×'}))),
      el('h3', {text: P.title || ''}), el('dl', {class: 'ukkv'}, el('dt', {text: 'Year'}), el('dd', {text: P.year || '—'}), el('dt', {text: 'Examples'}), el('dd', {text: P.n ?? '—'}),
        el('dt', {text: 'Extracted by'}), el('dd', {text: P.by || '—'})), el('p', {}, el('a', {href: '/paper/' + encodeURIComponent(P.slug || ''), text: 'Open the full page →'})));
    dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });
    root.append(dlg);
    b.append(btn('sec', 'Open the side panel', () => dlg.showModal()));
  });

  card(F, 'Tooltips and popovers', 'a word of explanation on hover (tooltip), or a few lines and links on click (popover)', b => {
    const wrap = el('span', {class: 'ukrel'});
    const opener = btn('quiet', 'What does "suspect" mean? ▾', () => {
      if (wrap.querySelector('.ukpop')) return;
      const pop = el('div', {class: 'ukpop', role: 'dialog'}, el('b', {text: 'Suspect'}), el('p', {style: 'margin:4px 0', text: 'A fact whose quote may not back its claim (an automatic check found, say, a number missing from the quote), and that no judge has looked at yet.'}),
        btn('link', 'Read about the checks', () => toast('Would open Help')));
      wrap.append(pop);
      dismissable(pop, opener);
    }, {'aria-haspopup': 'dialog'});
    wrap.append(opener);
    b.append(el('div', {class: 'ukrow'}, el('span', {'data-tip': 'Every quote was found on its page', tabindex: '0'}, badge('ok', 'verified')),
      el('span', {'data-tip': 'Measured with the arc on', tabindex: '0'}, badge('info', 'In situ')), wrap));
  });

  card(F, 'Right-click menu', 'the actions for one row where the pointer already is, in long tables. Right-click a paper', b => {
    const list = el('div', {class: 'ukstack', style: 'gap:4px'});
    UK.table.slice(0, 4).forEach(p => {
      const row = el('div', {class: 'dditem', style: 'cursor:context-menu', tabindex: '0', text: short(p.title, 70)});
      const open = (x, y) => {
        document.querySelectorAll('.ukctx').forEach(m => m.remove());
        const menu = el('div', {class: 'ukmenu ukctx', role: 'menu', style: `position:fixed;left:${x}px;top:${y}px`},
          ['Open', 'Extract again', 'Run a second opinion'].map(a => el('button', {type: 'button', role: 'menuitem', text: a, onclick: () => { close(); toast(`${a}: ${short(p.title, 40)}`); }})),
          el('hr'), el('button', {type: 'button', role: 'menuitem', text: 'Copy the title', onclick: () => { close(); navigator.clipboard && navigator.clipboard.writeText(p.title); toast('Title copied'); }}));
        document.body.append(menu);                  // fixed to the window, outside any card that clips
        const r = menu.getBoundingClientRect();
        if (r.right > innerWidth) menu.style.left = (x - r.width) + 'px';
        if (r.bottom > innerHeight) menu.style.top = (y - r.height) + 'px';
        menu.querySelector('button').focus();
        const close = dismissable(menu, row);
      };
      row.addEventListener('contextmenu', e => { e.preventDefault(); open(e.clientX, e.clientY); });
      row.addEventListener('keydown', e => { if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) { e.preventDefault(); const r = row.getBoundingClientRect(); open(r.left + 20, r.bottom); } });
      list.append(row);
    });
    b.append(list);
  });

  card(F, 'Job tray', 'keeping an eye on background work (extractions, lookups) from any page, with progress and Stop', b => {
    const jobs = [['Extract 24 papers with Claude', 0.3], ['Find references online', 0.65], ['Embed papers for similar passages', 0.1]];
    const body = el('div');
    let timer = null;
    const tray = el('div', {class: 'uktray'}, el('div', {class: 'h'}, el('i', {class: 'ukdotst run'}), el('span', {class: 'cnt'}),
      btn('link', 'Hide', e => { body.hidden = !body.hidden; e.target.textContent = body.hidden ? 'Show' : 'Hide'; })), body);
    const draw = () => {
      tray.querySelector('.cnt').textContent = `${jobs.filter(j => j[1] < 1).length} running`;
      body.replaceChildren(...jobs.map((j, i) => el('div', {class: 'j'}, el('div', {class: 'ukrow', style: 'flex-wrap:nowrap'}, el('span', {style: 'flex:1', text: j[0]}),
        j[1] >= 1 ? badge(j[2] ? 'mute' : 'ok', j[2] ? 'stopped' : 'done') : btn('link', 'Stop', () => { j[2] = true; j[1] = 1; draw(); })),
        el('div', {class: 'ukbar'}, el('i', {style: `width:${j[1] * 100}%;background:${j[2] ? 'var(--muted)' : j[1] >= 1 ? 'var(--ok)' : 'var(--accent)'}`})))));
    };
    timer = setInterval(() => {
      jobs.forEach(j => { if (j[1] < 1) j[1] = Math.min(1, j[1] + Math.random() * 0.03); });
      draw();
      if (jobs.every(j => j[1] >= 1)) clearInterval(timer);
    }, 500);
    b.append(tray);
    draw();
  });

  card(F, 'Two-step delete', 'removing things without a dialog: the button asks once more in place, and gives up after a few seconds', b => {
    const items = el('div', {class: 'ukstack', style: 'gap:4px'});
    UK.defects.slice(0, 3).forEach(d => {
      const row = el('div', {class: 'ukrow', style: 'flex-wrap:nowrap'}, el('span', {style: 'flex:1', text: `Saved search: ${d.name} sensing`}));
      let armed = null;
      const del = btn('quiet', 'Delete', () => {
        if (!armed) { del.className = 'ukbtn danger'; del.textContent = 'Click again to delete'; armed = setTimeout(() => { armed = null; del.className = 'ukbtn quiet'; del.textContent = 'Delete'; }, 3000); return; }
        clearTimeout(armed); row.remove(); toast('Search deleted', 'Undo', () => items.append(row));
        armed = null; del.className = 'ukbtn quiet'; del.textContent = 'Delete';
      });
      row.append(del);
      items.append(row);
    });
    b.append(items);
  });

  // ================================================================== 5. embedded content
  const E = section('embed', 'Embedded content', 'Showing papers and web pages inside the tool, and pointing at single sentences in them: ' +
    'highlights, and links that open a document at that sentence.');

  // --- PDF.js, loaded only when needed. Version 3 is the last with a classic (non-module) build.
  const PDFJS = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/';
  let pdfjsReady = null;
  function loadPdfjs() {
    if (!pdfjsReady) pdfjsReady = new Promise((ok, no) => {
      const s = el('script', {src: PDFJS + 'pdf.min.js'});
      s.onload = () => { window.pdfjsLib.GlobalWorkerOptions.workerSrc = PDFJS + 'pdf.worker.min.js'; ok(window.pdfjsLib); };
      s.onerror = () => { pdfjsReady = null; no(new Error('PDF.js couldn\'t be loaded (is the internet on?)')); };
      document.head.append(s);
    });
    return pdfjsReady;
  }
  // Letters and digits only, like the quote check (verify.compact): PDF text has odd spaces, ligatures and hyphens.
  const compactChars = s => { const out = []; for (const ch of s.normalize('NFKC').toLowerCase()) if (/[\p{L}\p{N}]/u.test(ch)) out.push(ch); return out; };
  const hash = () => Object.fromEntries(new URLSearchParams(location.hash.slice(1)));
  async function copyLink(url) {
    try { await navigator.clipboard.writeText(url); toast('Link copied: paste it anywhere to come back here'); }
    catch (_) { window.prompt('Copy this link:', url); }
  }

  card(E, 'PDF with highlights and links', 'evidence: open a paper at the page of a quote with the quote highlighted, mark your own sentences, ' +
    'and copy a link that reopens the paper at that sentence. Select text in the page, then press Highlight', b => {
    const pick = el('select', {class: 'ukin', 'aria-label': 'Paper'}, UK.pdfs.map((p, i) => el('option', {value: i, text: `${short(p.title, 70)} (${p.year}) · ${p.defect}, p. ${p.page}`})));
    const pageNo = el('span', {class: 'note'});
    const prev = btn('quiet', '‹', () => show(cur - 1), {'aria-label': 'Previous page'}), next = btn('quiet', '›', () => show(cur + 1), {'aria-label': 'Next page'});
    const zoom = el('select', {class: 'ukin', 'aria-label': 'Zoom'}, [['1', 'Fit width'], ['1.5', '150%'], ['2', '200%']].map(([v, t]) => el('option', {value: v, text: t})));
    const mark = btn('pri', 'Highlight the selected text', () => highlightSelection(), {disabled: true});
    const view = el('div', {class: 'ukview', tabindex: '0', 'aria-label': 'PDF page'});
    const pageDiv = el('div', {class: 'ukpage'}), canvas = el('canvas'), text = el('div', {class: 'textLayer'});
    pageDiv.append(canvas, text);
    const list = el('ul', {class: 'ukhls'}), status = el('div', {class: 'note ukout'});
    const start = btn('pri', 'Open the paper', () => open(+pick.value));
    view.append(el('div', {style: 'color:#ddd;text-align:center;padding:40px 10px;font-size:13px'},
      'Renders the PDF here with PDF.js (loaded from cdnjs the first time), so its text can be found, highlighted and linked.'));
    b.append(el('div', {class: 'ukrow'}, pick, start, prev, pageNo, next, zoom, mark),
      el('div', {class: 'ukembed', style: 'margin-top:10px'}, view, el('div', {}, el('b', {style: 'font-size:13px', text: 'Highlights'}), list)), status);
    let doc = null, paper = null, cur = 1, token = 0, hls = [];
    const pdfUrl = slug => '/pdfof/' + encodeURIComponent(slug);
    const linkFor = h => `${location.origin}/ui#pdf=${encodeURIComponent(paper.slug)}&page=${h.page}&q=${encodeURIComponent(h.text.slice(0, 300))}`;

    async function open(i, page, quote) {
      paper = typeof i === 'number' ? UK.pdfs[i] : i;
      if (!paper) return;
      status.textContent = 'Loading…';
      try {
        const lib = await loadPdfjs();
        doc = await lib.getDocument(pdfUrl(paper.slug)).promise;
      } catch (err) { status.textContent = 'Couldn\'t open it: ' + err.message; return; }
      hls = paper.quote ? [{page: paper.page, text: paper.quote, kind: 'evidence', what: `${paper.defect}${paper.sensor ? ', detected by ' + paper.sensor : ''}`}] : [];
      if (quote) hls.push({page: page, text: quote, kind: 'linked', what: 'from a link'});
      view.replaceChildren(pageDiv);
      await show(page || paper.page || 1, quote || (paper.quote ? paper.quote : null));
      drawList();
    }
    async function show(n, focusText) {
      if (!doc) return;
      cur = Math.max(1, Math.min(doc.numPages, n));
      const mine = ++token;                          // a newer request wins over a slower older one
      const page = await doc.getPage(cur);
      if (mine !== token) return;
      const base = page.getViewport({scale: 1});
      const scale = (view.clientWidth - 30) / base.width * Number(zoom.value);
      const vp = page.getViewport({scale}), dpr = window.devicePixelRatio || 1;
      canvas.width = Math.floor(vp.width * dpr); canvas.height = Math.floor(vp.height * dpr);
      canvas.style.width = vp.width + 'px'; canvas.style.height = vp.height + 'px';
      pageDiv.style.width = vp.width + 'px'; pageDiv.style.height = vp.height + 'px';
      await page.render({canvasContext: canvas.getContext('2d'), viewport: vp, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null}).promise;
      if (mine !== token) return;
      // The text layer: invisible text laid exactly over the picture, so it can be selected, searched and marked.
      text.replaceChildren();
      text.style.setProperty('--scale-factor', scale);
      await window.pdfjsLib.renderTextLayer({textContentSource: await page.getTextContent(), container: text, viewport: vp, textDivs: []}).promise;
      if (mine !== token) return;
      pageNo.textContent = `page ${cur} of ${doc.numPages}`;
      prev.disabled = cur <= 1; next.disabled = cur >= doc.numPages;
      paint(focusText);
    }
    // Find each highlight's text on this page: match on letters and digits only, then mark the text pieces it covers.
    function paint(focusText) {
      const spans = [...text.querySelectorAll('span')].filter(s => !s.querySelector('span'));
      spans.forEach(s => s.classList.remove('hlq', 'hlm', 'hlnow'));
      const chars = [], owner = [];
      spans.forEach((s, i) => { for (const c of compactChars(s.textContent)) { chars.push(c); owner.push(i); } });
      const str = chars.join('');
      let first = null, found = 0, missing = 0;
      for (const h of hls.filter(x => x.page === cur)) {
        let q = compactChars(h.text).join(''), at = str.indexOf(q);
        if (at < 0 && q.length > 60) { q = q.slice(0, 60); at = str.indexOf(q); }   // at least its start
        if (at < 0) { missing++; continue; }
        found++;
        for (let k = owner[at]; k <= owner[at + q.length - 1]; k++) {
          spans[k].classList.add(h.kind === 'mine' ? 'hlm' : 'hlq');
          if (focusText === h.text) { spans[k].classList.add('hlnow'); if (!first) first = spans[k]; }
        }
      }
      if (first) view.scrollTop = first.offsetTop + pageDiv.offsetTop - 80;
      status.textContent = `${short(paper.title, 70)}: ${found ? plural(found, 'highlight') + ' on this page' : 'no highlights on this page'}` +
        (missing ? ` (${missing} not found in the PDF's text)` : '');
    }
    function highlightSelection() {
      const sel = getSelection(), t = sel.toString().replace(/\s+/g, ' ').trim();
      if (!t || !sel.rangeCount || !text.contains(sel.getRangeAt(0).commonAncestorContainer)) { toast('Select some text in the page first'); return; }
      const h = {page: cur, text: t, kind: 'mine', what: 'your highlight'};
      hls.push(h);
      sel.removeAllRanges();
      mark.disabled = true;
      paint(t); drawList();
      copyLink(linkFor(h));
    }
    function drawList() {
      list.replaceChildren(...hls.map((h, i) => el('li', {},
        el('div', {class: 'ukrow'}, badge(h.kind === 'mine' ? 'ok' : h.kind === 'linked' ? 'info' : 'warn', h.kind === 'evidence' ? 'evidence' : h.kind === 'mine' ? 'yours' : 'linked'), el('span', {class: 'note', text: 'p. ' + h.page})),
        el('div', {class: 'q', text: '“' + short(h.text, 160) + '”'}), el('div', {class: 'note', text: h.what}),
        el('div', {class: 'ukrow'}, btn('link', 'Go to it', () => show(h.page, h.text)), btn('link', 'Copy link', () => copyLink(linkFor(h))),
          h.kind === 'mine' ? btn('link', 'Remove', () => { hls.splice(i, 1); drawList(); if (doc) paint(); }) : null))));
      if (!hls.length) list.append(el('li', {class: 'note', text: 'None yet.'}));
    }
    document.addEventListener('selectionchange', () => {
      const sel = getSelection();
      mark.disabled = !(doc && sel.rangeCount && !sel.isCollapsed && text.contains(sel.getRangeAt(0).commonAncestorContainer));
    });
    zoom.addEventListener('change', () => show(cur));
    pick.addEventListener('change', () => open(+pick.value));
    drawList();
    // A link like /ui#pdf=<paper>&page=6&q=<sentence> opens the paper here, at that sentence.
    const h0 = hash();
    if (h0.pdf) {
      const i = UK.pdfs.findIndex(p => p.slug === h0.pdf);
      if (i >= 0) pick.value = i;
      setTimeout(() => { b.closest('.ukcard').scrollIntoView(); open(i >= 0 ? i : {slug: h0.pdf, title: h0.pdf, page: +h0.page || 1}, +h0.page || 1, h0.q); }, 50);
    }
  }, true);

  // --- marking text inside another document (a snapshot in a same-origin frame): find it on letters and digits only,
  // then wrap each piece of text it covers in <mark>, across links, bold text and line breaks.
  const SKIP = /^(SCRIPT|STYLE|NOSCRIPT|TEXTAREA|TITLE)$/;
  function wrapText(doc, sn, so, en, eo, cls) {
    const nodes = [], w = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    w.currentNode = sn;
    for (let n = sn; n; n = w.nextNode()) { nodes.push(n); if (n === en) break; }
    const marks = [];
    for (const node of nodes) {
      const s = node === sn ? so : 0, e = node === en ? eo : node.nodeValue.length;
      if (e <= s || !node.nodeValue.slice(s, e).trim()) continue;
      let mid = node;
      if (s > 0) mid = node.splitText(s);
      if (e - s < mid.nodeValue.length) mid.splitText(e - s);
      const m = doc.createElement('mark');
      m.className = cls;
      mid.parentNode.insertBefore(m, mid);
      m.append(mid);
      marks.push(m);
    }
    return marks;
  }
  function findAndMark(doc, text, cls) {
    const w = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT,
      {acceptNode: n => n.parentElement && SKIP.test(n.parentElement.tagName) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
    const chars = [], where = [];
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const t = n.nodeValue;
      for (let i = 0; i < t.length; i++) for (const c of compactChars(t[i])) { chars.push(c); where.push([n, i]); }
    }
    let q = compactChars(text).join(''), at = chars.join('').indexOf(q);
    if (at < 0 && q.length > 80) { q = q.slice(0, 80); at = chars.join('').indexOf(q); }
    if (q.length < 4 || at < 0) return [];
    const [sn, so] = where[at], [en, eo] = where[at + q.length - 1];
    return wrapText(doc, sn, so, en, eo + 1, cls);
  }
  function unmark(doc, cls) {
    doc.querySelectorAll('mark.' + cls).forEach(m => { const p = m.parentNode; m.replaceWith(...m.childNodes); p.normalize(); });
  }
  function scrollFrameTo(doc, node) {             // scroll inside the frame only, never the page around it
    const win = doc.defaultView;
    if (node && win) win.scrollTo({top: node.getBoundingClientRect().top + win.scrollY - 120, behavior: 'smooth'});
  }

  card(E, 'Web page: snapshot, live site and saved text', 'material from other sites (the adjacent fields). A snapshot looks like the page ' +
    'and can be marked: select text in it and press Highlight, or click a sentence in the saved text. The live site shows only if the site ' +
    'allows being framed; the tool asks it first', b => {
    if (!UK.pages.length) { b.append(el('p', {class: 'note', text: 'No adjacent-field web pages with a saved copy yet.'})); return; }
    const pick = el('select', {class: 'ukin', 'aria-label': 'Web page'}, UK.pages.map((p, i) => el('option', {value: i, text: short(p.title, 80)})));
    const seg = segmented(['Snapshot', 'Live site'], 0, v => show(v === 'Snapshot' ? 'snap' : 'live'), 'Left panel');
    const mark = btn('pri', 'Highlight the selection', () => markSelection(), {disabled: true});
    const left = el('div');
    const reader = el('div', {class: 'ukreader', tabindex: '0', 'aria-label': 'Saved text', style: 'position:relative'});
    const actions = el('div', {class: 'ukrow'}), status = el('div', {class: 'note ukout'});
    b.append(el('div', {class: 'ukrow'}, pick, seg, mark), el('div', {class: 'ukembed two', style: 'margin-top:10px'},
      el('div', {}, el('div', {class: 'note', style: 'margin-bottom:4px'}, el('b', {text: 'The page'}), ' · a snapshot fetched once and kept, or the live site'), left),
      el('div', {}, el('div', {class: 'note', style: 'margin-bottom:4px'}, el('b', {text: 'Saved text'}), ' · click a sentence to point at it'), reader)), actions, status);
    let item = null, chosen = null, snapDoc = null, hls = [], target = null;
    const base = () => item.url.split('#')[0];
    // A text fragment (#:~:text=start,end) makes the browser scroll to and highlight that text on the real page.
    const fragment = s => {
      const enc = t => encodeURIComponent(t).replace(/-/g, '%2D');
      const w = s.split(/\s+/);
      return '#:~:text=' + (w.length > 10 ? enc(w.slice(0, 5).join(' ')) + ',' + enc(w.slice(-4).join(' ')) : enc(s));
    };
    const box = (title, ...rest) => el('div', {class: 'ukempty', style: 'height:440px;display:grid;place-content:center;gap:4px'}, el('b', {text: title}), ...rest);
    const setMode = m => { seg.querySelectorAll('button').forEach((x, i) => x.setAttribute('aria-pressed', String((i === 0) === (m === 'snap')))); show(m); };

    function show(m) {
      snapDoc = null; mark.disabled = true;
      if (m === 'snap') left.replaceChildren(box('A snapshot of the page', 'Fetched once by the tool and kept, with its scripts removed, so text in it can be highlighted.',
        el('div', {style: 'margin-top:10px'}, btn('pri', 'Show the snapshot', () => loadSnap()))));
      else left.replaceChildren(box('The live site, from its own server', 'The tool first asks the site whether it may be shown inside another page.',
        el('div', {style: 'margin-top:10px'}, btn('sec', 'Check, then load it', () => loadLive()))));
    }
    async function loadLive(frag) {
      left.replaceChildren(box('Asking the site…'));
      let pol = {allowed: null, why: 'no answer'};
      try { pol = await (await fetch(`/adjacent/${item.id}/frame-check`)).json(); } catch (_) { /* keep the default */ }
      const away = el('a', {class: 'ukbtn pri', href: base() + (frag || ''), target: '_blank', rel: 'noopener', text: 'Open it in a new window ↗'});
      if (pol.allowed === false) {
        left.replaceChildren(box('This site doesn\'t allow being shown inside another page', el('code', {style: 'font-size:12px', text: pol.why}),
          el('div', {class: 'ukrow', style: 'justify-content:center;margin-top:10px'}, away, btn('sec', 'Show the snapshot instead', () => { setMode('snap'); loadSnap(); }))));
        status.textContent = 'Browsers obey that rule (Firefox shows "Can\'t Open This Page", Chrome a blank box), so the tool doesn\'t try.';
        return;
      }
      left.replaceChildren(el('iframe', {class: 'ukframe', title: 'The live site', src: base() + (frag || ''),
        sandbox: 'allow-scripts allow-same-origin allow-popups allow-forms', referrerpolicy: 'no-referrer'}));
      status.textContent = pol.allowed ? `The site allows it (${pol.why}). The live page can't be marked from here: it belongs to another site.`
        : `Couldn't ask the site (${pol.why}); if the frame stays blank, open it in a new window.`;
    }
    function loadSnap(focus) {
      // sandbox without allow-scripts: nothing in the snapshot can run. allow-same-origin lets this page reach in and mark text.
      const frame = el('iframe', {class: 'ukframe', title: 'Snapshot of the page', sandbox: 'allow-same-origin', src: `/adjacent/${item.id}/snapshot`});
      frame.addEventListener('load', () => {
        const doc = frame.contentDocument;
        if (!doc || !doc.body || doc.getElementById('snapfail')) { snapDoc = null; status.textContent = doc && doc.body ? doc.body.textContent : 'The snapshot couldn\'t be shown.'; return; }
        snapDoc = doc;
        doc.head.append(Object.assign(doc.createElement('style'), {textContent:
          'mark.ukm{background:#ffd54a;color:inherit;border-radius:2px;padding:0} mark.ukm.mine{background:#9be3b4} mark.ukm.now{outline:2px solid #ff8c00}'}));
        doc.addEventListener('click', e => {                 // links open in a new window, not inside the snapshot
          const a = e.target.closest && e.target.closest('a[href]');
          if (!a) return;
          e.preventDefault();
          if (!a.getAttribute('href').startsWith('#')) window.open(a.href, '_blank', 'noopener');
        });
        doc.addEventListener('selectionchange', () => { const s = doc.getSelection(); mark.disabled = !s || s.isCollapsed; });
        hls.forEach(h => findAndMark(doc, h, 'ukm mine'));
        const f = focus || (chosen && chosen.textContent);
        if (f) point(f);
        status.textContent = 'Snapshot of ' + base() + ' (scripts removed). Select text in it and press Highlight.';
      });
      left.replaceChildren(frame);
    }
    function point(text) {                                // the one being pointed at: outlined, and scrolled to
      target = text.replace(/\s+/g, ' ').trim();
      if (snapDoc) {
        unmark(snapDoc, 'now');
        const ms = findAndMark(snapDoc, target, 'ukm now');
        scrollFrameTo(snapDoc, ms[0]);
        if (!ms.length) status.textContent = 'That text isn\'t in the snapshot (the page may have changed since the saved text).';
      }
      drawActions();
    }
    function markSelection() {
      const s = snapDoc && snapDoc.getSelection();
      if (!s || s.isCollapsed) return;
      const text = s.toString().replace(/\s+/g, ' ').trim(), r = s.getRangeAt(0);
      if (r.startContainer.nodeType === 3 && r.endContainer.nodeType === 3) wrapText(snapDoc, r.startContainer, r.startOffset, r.endContainer, r.endOffset, 'ukm mine');
      else findAndMark(snapDoc, text, 'ukm mine');
      s.removeAllRanges();
      mark.disabled = true;
      hls.push(text);
      target = text;
      drawActions();
      copyLink(linkFor(text));
    }
    const linkFor = text => `${location.origin}/ui#web=${item.id}&q=${encodeURIComponent(text.slice(0, 300))}`;
    function drawActions() {
      if (!target) { actions.replaceChildren(el('span', {class: 'note', text: 'Select text in the snapshot, or click a sentence in the saved text.'})); return; }
      actions.replaceChildren(el('span', {class: 'note', text: '“' + short(target, 60) + '”'}),
        btn('link', 'Copy a link to it here', () => copyLink(linkFor(target))),
        el('a', {class: 'ukbtn link', href: base() + fragment(target), target: '_blank', rel: 'noopener', text: 'Open the live site at this text ↗'}),
        hls.length ? el('span', {class: 'note', text: `· ${plural(hls.length, 'highlight')} on this page`}) : null);
    }
    async function open(i, focus) {
      item = UK.pages[i]; chosen = null; hls = []; target = null;
      setMode('snap');
      reader.textContent = 'Loading the saved text…';
      let txt = '';
      try { const r = await fetch('/adjacent/file/' + item.id); if (!r.ok) throw new Error('HTTP ' + r.status); txt = (await r.text()).slice(0, 80000); }
      catch (err) { reader.textContent = 'No saved text: ' + err.message; }
      let n = 0;                                          // paragraphs, then sentences, each numbered
      if (txt) reader.replaceChildren(el('h3', {style: 'margin:0 0 10px;font-size:15px', text: item.title}),
        ...txt.split(/\n\s*\n|\n(?=\[page)/).map(p => p.replace(/\s+/g, ' ').trim()).filter(p => p.length > 1).map(p =>
          el('p', {}, (p.match(/[^.!?]+(?:[.!?]+["”’)]?|$)\s*/g) || [p]).map(t => el('span', {class: 'uksent', 'data-n': String(n++), text: t})))));
      status.textContent = `${plural(n, 'sentence')} in the saved text`;
      drawActions();
      if (focus) { loadSnap(focus); target = focus; drawActions(); }
    }
    reader.addEventListener('click', e => {
      const s = e.target.closest('.uksent');
      if (!s) return;
      reader.querySelectorAll('.uksent.on').forEach(x => x.classList.remove('on'));
      chosen = s; s.classList.add('on');
      point(s.textContent);
    });
    pick.addEventListener('change', () => open(+pick.value));
    // A link like /ui#web=<item>&q=<text> opens that page's snapshot at the text.
    const h0 = hash();
    const at = h0.web ? UK.pages.findIndex(p => String(p.id) === h0.web) : -1;
    if (at >= 0) { pick.value = at; open(at, h0.q); setTimeout(() => b.closest('.ukcard').scrollIntoView(), 50); } else open(0);
  }, true);

  card(E, 'The browser\'s own PDF viewer', 'the simplest way to show a paper: one frame, opened at a page (#page=N). But the page can\'t ' +
    'read or mark its text, so no highlights or sentence links', b => {
    if (!UK.pdfs.length) { b.append(el('p', {class: 'note', text: 'No papers with a PDF yet.'})); return; }
    const pick = el('select', {class: 'ukin', 'aria-label': 'Paper'}, UK.pdfs.map((p, i) => el('option', {value: i, text: short(p.title, 60)})));
    const page = el('input', {class: 'ukin', type: 'number', min: 1, value: UK.pdfs[0].page || 1, style: 'width:70px', 'aria-label': 'Page'});
    const box = el('div');
    const load = () => box.replaceChildren(el('iframe', {class: 'ukframe', title: 'PDF', src: `/pdfof/${encodeURIComponent(UK.pdfs[+pick.value].slug)}#page=${page.value}`}));
    pick.addEventListener('change', () => { page.value = UK.pdfs[+pick.value].page || 1; });
    b.append(el('div', {class: 'ukrow'}, pick, el('span', {class: 'note', text: 'page'}), page, btn('sec', 'Show it', load)), el('div', {style: 'margin-top:10px'}, box));
  });

  // jump links, now that every section exists
  sections.forEach(s => jump.append(el('a', {href: '#' + s.id, text: s.querySelector('h2').textContent})));
})();
