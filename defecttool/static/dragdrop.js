// The Drag and drop tab: a playground of small, separate drag-and-drop examples on real names and papers (DD, from
// web.dragdrop_data: defects, sensors with their groups, papers, papers per year, the defect groups). Nothing is
// saved. Each example is one card() call, written to be read and copied on its own; they share only the helpers at
// the top. Two techniques, as the page explains:
//   HTML5 drag and drop  draggable + dragstart / dragover / drop: files, other apps, other windows; no touch
//   pointer events       pointerdown / pointermove / pointerup, moving things yourself: any device, page only
(function () {
  'use strict';
  const grid = document.getElementById('ddgrid');
  if (!grid || typeof DD === 'undefined') return;

  // ------------------------------------------------------------------ helpers
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const plural = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  const short = (s, n) => (s || '').length > n ? s.slice(0, n - 1) + '…' : (s || '');
  const closest = (e, sel) => (e.target && e.target.closest) ? e.target.closest(sel) : null;

  function el(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
    }
    for (const k of kids.flat()) if (k != null) e.append(k);
    return e;
  }

  function svgEl(tag, attrs = {}) {
    const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    return e;
  }

  // The item a dragged element should go before: the first one whose middle is below the pointer (null = the end).
  function itemAfter(container, y, sel) {
    for (const c of container.querySelectorAll(':scope > ' + sel)) {
      if (c.classList.contains('dddragging')) continue;
      const r = c.getBoundingClientRect();
      if (y < r.top + r.height / 2) return c;
    }
    return null;
  }

  const paperItem = p => el('div', {class: 'dditem', draggable: 'true', 'data-id': p.slug, title: p.title},
    el('span', {class: 'ddtitle', text: p.title}), el('span', {class: 'n', text: p.year || ''}));

  // One example: a card with a title, its technique, a line on how to use it, the example and a status line.
  // build(body, say) draws it; Reset simply builds it again.
  function card(title, way, how, build) {
    const body = el('div');
    const out = el('div', {class: 'ddout note', 'aria-live': 'polite'});
    const reset = el('button', {type: 'button', class: 'linkbtn ddreset', text: 'Reset'});
    const label = {html5: ['info', 'HTML5 drag and drop'], pointer: ['ok', 'Pointer events']}[way];
    grid.append(el('div', {class: 'card'},
      el('div', {class: 'ddhead'}, el('h2', {text: title}), el('span', {class: 'b ' + label[0], text: label[1]}), reset),
      el('p', {class: 'note ddhow', text: how}), body, out));
    const run = () => { body.replaceChildren(); out.textContent = ''; build(body, msg => { out.textContent = msg; }); };
    reset.addEventListener('click', run);
    run();
  }

  // Files dropped outside a drop box would make the browser open them and leave the page.
  const isFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  window.addEventListener('dragover', e => {
    if (isFiles(e) && !closest(e, '.dddrop')) { e.preventDefault(); e.dataTransfer.dropEffect = 'none'; }
  });
  window.addEventListener('drop', e => { if (isFiles(e) && !closest(e, '.dddrop')) e.preventDefault(); });

  // ------------------------------------------------------------------ 1. reorder a list, with a drop line
  card('Reorder a list', 'html5',
    'Rank the defects: drag one up or down, and a line shows where it will land. From the keyboard: focus an item ' +
    '(Tab) and press Alt + ↑ or ↓.',
    (body, say) => {
      const list = el('div', {role: 'list'});
      DD.defects.slice(0, 8).forEach(d => list.append(el('div', {class: 'dditem', draggable: 'true', tabindex: '0',
        role: 'listitem', 'data-id': d.name}, el('span', {class: 'ddrank'}), d.name,
        el('span', {class: 'n', text: plural(d.n, 'example')}))));
      body.append(list);
      const marker = el('div', {class: 'ddmarker'});
      let dragged = null;
      const report = () => {
        const items = [...list.querySelectorAll('.dditem')];
        items.forEach((c, i) => { c.querySelector('.ddrank').textContent = (i + 1) + '.'; });
        say('Order: ' + items.map(c => c.dataset.id).join(' › '));
      };
      list.addEventListener('dragstart', e => {
        dragged = closest(e, '.dditem');
        if (!dragged) return;
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', dragged.dataset.id);
        requestAnimationFrame(() => dragged && dragged.classList.add('dddragging'));   // after the drag image is taken
      });
      list.addEventListener('dragover', e => {
        if (!dragged) return;                  // something from elsewhere: not a drop target for it
        e.preventDefault();                    // "a drop is allowed here"
        list.insertBefore(marker, itemAfter(list, e.clientY, '.dditem'));
      });
      list.addEventListener('dragleave', e => { if (!list.contains(e.relatedTarget)) marker.remove(); });
      list.addEventListener('drop', e => {
        if (!dragged) return;
        e.preventDefault();
        if (marker.parentNode) list.insertBefore(dragged, marker);
        marker.remove();
        report();
      });
      list.addEventListener('dragend', () => {           // fires on the source, dropped or cancelled (Esc)
        if (dragged) dragged.classList.remove('dddragging');
        dragged = null;
        marker.remove();
      });
      list.addEventListener('keydown', e => {
        const it = closest(e, '.dditem');
        if (!it || !e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
        e.preventDefault();
        if (e.key === 'ArrowUp' && it.previousElementSibling) list.insertBefore(it, it.previousElementSibling);
        if (e.key === 'ArrowDown' && it.nextElementSibling) list.insertBefore(it.nextElementSibling, it);
        it.focus();
        report();
      });
      report();
    });

  // ------------------------------------------------------------------ 2. sort into groups (and check)
  card('Sort into groups', 'html5',
    'Drag each sensor into the group it belongs to, then press Check to compare with vocab/groups.yaml. ' +
    'Chips can be dragged back to the pool.',
    (body, say) => {
      const pool = el('div', {class: 'ddpool'});
      [...DD.sensors].sort(() => Math.random() - 0.5).forEach(s => pool.append(el('span', {class: 'ddchip',
        draggable: 'true', 'data-id': s.name, 'data-group': s.group, title: plural(s.n, 'detection')}, s.name)));
      const bins = el('div', {class: 'ddbins'});
      DD.sensor_groups.forEach(g => bins.append(el('div', {class: 'ddbin', 'data-group': g}, el('h3', {text: g}))));
      const check = el('button', {type: 'button', class: 'ghost', text: 'Check'});
      body.append(pool, bins, el('div', {class: 'ddrow'}, check));
      let dragged = null;
      body.addEventListener('dragstart', e => {
        dragged = closest(e, '.ddchip');
        if (!dragged) return;
        dragged.classList.remove('ok', 'bad');
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', dragged.dataset.id);
      });
      body.addEventListener('dragend', () => { dragged = null; body.querySelectorAll('.ddover').forEach(z => z.classList.remove('ddover')); });
      for (const zone of [pool, ...bins.children]) {
        zone.addEventListener('dragover', e => { if (dragged) { e.preventDefault(); zone.classList.add('ddover'); } });
        zone.addEventListener('dragleave', e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove('ddover'); });
        zone.addEventListener('drop', e => {
          if (!dragged) return;
          e.preventDefault();
          zone.classList.remove('ddover');
          zone.append(dragged);
          say(plural(pool.querySelectorAll('.ddchip').length, 'sensor') + ' left to sort');
        });
      }
      check.addEventListener('click', () => {
        let right = 0, placed = 0;
        for (const bin of bins.children) for (const c of bin.querySelectorAll('.ddchip')) {
          const ok = c.dataset.group === bin.dataset.group;
          c.classList.toggle('ok', ok); c.classList.toggle('bad', !ok);
          placed += 1; right += ok;
        }
        const left = DD.sensors.length - placed;
        say(`${right} of ${placed} placed right` + (left ? `, ${left} not placed yet` : ''));
      });
      say(plural(DD.sensors.length, 'sensor') + ' to sort');
    });

  // ------------------------------------------------------------------ 3. a board: move cards between columns
  card('Board: move cards between columns', 'html5',
    'A reading board of papers: drag a card within a column to reorder it, or across to another column. The cards ' +
    'make room as you go (the dragged card itself moves, rather than a drop line).',
    (body, say) => {
      const cols = ['To read', 'Reading', 'Done'].map(n => el('div', {class: 'ddcol', 'data-col': n},
        el('h3', {}, n, ' ', el('span', {class: 'ddcount'}))));
      DD.papers.slice(0, 7).forEach((p, i) => cols[i < 4 ? 0 : i < 6 ? 1 : 2].append(paperItem(p)));
      body.append(el('div', {class: 'ddcols'}, cols));
      let dragged = null;
      const counts = () => {
        cols.forEach(c => { c.querySelector('.ddcount').textContent = '(' + c.querySelectorAll('.dditem').length + ')'; });
        say(cols.map(c => c.dataset.col + ': ' + c.querySelectorAll('.dditem').length).join(' · '));
      };
      body.addEventListener('dragstart', e => {
        dragged = closest(e, '.dditem');
        if (!dragged) return;
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', dragged.title);
        requestAnimationFrame(() => dragged && dragged.classList.add('dddragging'));
      });
      body.addEventListener('dragend', () => { if (dragged) dragged.classList.remove('dddragging'); dragged = null; counts(); });
      for (const col of cols) {
        col.addEventListener('dragover', e => {
          if (!dragged) return;
          e.preventDefault();
          const after = itemAfter(col, e.clientY, '.dditem');
          if (after !== dragged.nextElementSibling || dragged.parentNode !== col) col.insertBefore(dragged, after);
        });
        col.addEventListener('drop', e => e.preventDefault());
      }
      counts();
    });

  // ------------------------------------------------------------------ 4. draw links between two lists
  card('Pair them up: draw links', 'pointer',
    'Drag from a sensor\'s dot to a defect to link them ("this sensor finds this defect"). Click a line to remove it.',
    (body, say) => {
      const left = el('div'), right = el('div'), svg = svgEl('svg');
      const wrap = el('div', {class: 'ddconnect'}, left, right, svg);
      DD.sensors.slice(0, 7).forEach(s => left.append(el('div', {class: 'dditem', 'data-id': s.name},
        el('span', {class: 'ddtitle', text: s.name}), el('span', {class: 'dddot', title: 'Drag from here'}))));
      DD.defects.slice(0, 7).forEach(d => right.append(el('div', {class: 'dditem ddtarget', 'data-id': d.name},
        el('span', {class: 'dddot'}), el('span', {class: 'ddtitle', text: d.name}))));
      body.append(wrap);
      const links = [];
      const centre = dot => {
        const r = dot.getBoundingClientRect(), w = wrap.getBoundingClientRect();
        return [r.left + r.width / 2 - w.left, r.top + r.height / 2 - w.top];
      };
      const curve = ([x1, y1], [x2, y2]) => {
        const dx = Math.max(30, Math.abs(x2 - x1) / 2);
        return `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
      };
      const dotOf = (side, id) => side.querySelector(`[data-id="${CSS.escape(id)}"] .dddot`);
      const report = () => say(links.length ? links.map(l => l[0] + ' → ' + l[1]).join('; ') : 'No links yet');
      function draw() {
        svg.replaceChildren();
        links.forEach(([a, b], i) => {
          const d = curve(centre(dotOf(left, a)), centre(dotOf(right, b)));
          const hit = svgEl('path', {d, class: 'hit', stroke: 'transparent', 'stroke-width': 14, fill: 'none'});
          const t = svgEl('title'); t.textContent = `${a} → ${b} (click to remove)`; hit.append(t);
          hit.addEventListener('click', () => { links.splice(i, 1); draw(); report(); });
          svg.append(hit, svgEl('path', {d, class: 'vis', stroke: 'var(--accent)', 'stroke-width': 2.5, fill: 'none'}));
        });
      }
      left.addEventListener('pointerdown', e => {
        const dot = closest(e, '.dddot');
        if (!dot) return;
        e.preventDefault();
        dot.setPointerCapture(e.pointerId);        // every later move and the release come to this dot
        const from = dot.closest('.dditem').dataset.id, start = centre(dot);
        const temp = svgEl('path', {stroke: 'var(--accent)', 'stroke-width': 2, 'stroke-dasharray': '5 4', fill: 'none'});
        svg.append(temp);
        let over = null;
        const move = ev => {
          const w = wrap.getBoundingClientRect();
          temp.setAttribute('d', curve(start, [ev.clientX - w.left, ev.clientY - w.top]));
          const under = document.elementFromPoint(ev.clientX, ev.clientY);   // what's under the pointer now
          const t = under && under.closest('.ddtarget');
          if (t !== over) {
            if (over) over.classList.remove('ddover');
            over = t && right.contains(t) ? t : null;
            if (over) over.classList.add('ddover');
          }
        };
        const up = () => {
          dot.removeEventListener('pointermove', move); dot.removeEventListener('pointerup', up);
          dot.removeEventListener('pointercancel', up);
          temp.remove();
          if (over) {
            over.classList.remove('ddover');
            if (!links.some(l => l[0] === from && l[1] === over.dataset.id)) links.push([from, over.dataset.id]);
          }
          draw(); report();
        };
        dot.addEventListener('pointermove', move); dot.addEventListener('pointerup', up);
        dot.addEventListener('pointercancel', up);
      });
      new ResizeObserver(draw).observe(wrap);          // lines follow when the page is resized
      report();
    });

  // ------------------------------------------------------------------ 5. free placement on a board
  card('Place freely on a board', 'pointer',
    'Sticky notes you can put anywhere: the one you pick up comes to the front. Tick "Snap to grid" to line them up.',
    (body, say) => {
      const snap = el('input', {type: 'checkbox'});
      const board = el('div', {class: 'ddcanvas'});
      body.append(el('label', {class: 'note'}, snap, ' Snap to grid'), board);
      snap.addEventListener('change', () => board.classList.toggle('grid', snap.checked));
      const COLOURS = ['#fde68a', '#bfdbfe', '#bbf7d0', '#fecdd3', '#ddd6fe', '#fed7aa'];
      DD.defects.slice(0, 6).forEach((d, i) => board.append(el('div', {class: 'ddnote', 'data-id': d.name,
        style: `left:${4 + (i % 3) * 32}%;top:${20 + Math.floor(i / 3) * 100 + (i % 2) * 20}px;background:${COLOURS[i]}`}, d.name)));
      let z = 1;
      board.addEventListener('pointerdown', e => {
        const n = closest(e, '.ddnote');
        if (!n) return;
        e.preventDefault();
        n.setPointerCapture(e.pointerId);
        n.style.zIndex = ++z;
        n.classList.add('lift');
        const b = board.getBoundingClientRect();
        const dx = e.clientX - b.left - n.offsetLeft, dy = e.clientY - b.top - n.offsetTop;   // where it was grabbed
        const move = ev => {
          let x = ev.clientX - b.left - dx, y = ev.clientY - b.top - dy;
          if (snap.checked) { x = Math.round(x / 20) * 20; y = Math.round(y / 20) * 20; }
          n.style.left = Math.max(0, Math.min(x, board.clientWidth - n.offsetWidth)) + 'px';
          n.style.top = Math.max(0, Math.min(y, board.clientHeight - n.offsetHeight)) + 'px';
        };
        const up = () => {
          n.classList.remove('lift');
          n.removeEventListener('pointermove', move); n.removeEventListener('pointerup', up);
          n.removeEventListener('pointercancel', up);
          say(`${n.dataset.id} at ${n.offsetLeft}, ${n.offsetTop}`);
        };
        n.addEventListener('pointermove', move); n.addEventListener('pointerup', up); n.addEventListener('pointercancel', up);
      });
      say('Pick up a note');
    });

  // ------------------------------------------------------------------ 6. smooth reordering (FLIP animation)
  card('Reorder smoothly (works with touch)', 'pointer',
    'The same reordering done by hand: the card lifts and follows the pointer, and the others slide out of its way. ' +
    'Works with a finger or a pen too.',
    (body, say) => {
      const list = el('div', {class: 'ddsmooth'});
      DD.defects.slice(0, 7).forEach(d => list.append(el('div', {class: 'dditem', 'data-id': d.name},
        el('span', {class: 'ddgrip', text: '⋮⋮'}), d.name, el('span', {class: 'n', text: d.n}))));
      body.append(list);
      const report = () => say('Order: ' + [...list.querySelectorAll('.dditem')].map(c => c.dataset.id).join(' › '));
      list.addEventListener('pointerdown', e => {
        const it = closest(e, '.dditem');
        if (!it || e.button > 0) return;
        e.preventDefault();
        it.setPointerCapture(e.pointerId);
        const sx = e.clientX, sy = e.clientY;
        let lifted = false, ph = null, offY = 0;
        // FLIP: note where the other cards are (First), change the DOM (Last), shift them back (Invert), then let
        // them slide to their new places (Play). offsetTop isn't affected by the running transforms.
        const slide = change => {
          const others = [...list.children].filter(c => c !== it);
          const before = new Map(others.map(c => [c, c.offsetTop]));
          change();
          for (const c of others) {
            const d = before.get(c) - c.offsetTop;
            if (!d) continue;
            c.style.transition = 'none';
            c.style.transform = `translateY(${d}px)`;
            requestAnimationFrame(() => { c.style.transition = 'transform .18s ease'; c.style.transform = ''; });
          }
        };
        const move = ev => {
          if (!lifted) {
            if (Math.hypot(ev.clientX - sx, ev.clientY - sy) < 4) return;   // a click, not a drag (yet)
            lifted = true;
            const r = it.getBoundingClientRect();
            offY = sy - r.top;
            ph = el('div', {class: 'ddph', style: `height:${r.height}px`});
            list.insertBefore(ph, it);                                     // keeps its place in the list
            Object.assign(it.style, {width: r.width + 'px', left: r.left + 'px', top: r.top + 'px'});
            it.classList.add('ddlifted');
          }
          it.style.top = (ev.clientY - offY) + 'px';
          const top = list.getBoundingClientRect().top;
          const next = [...list.querySelectorAll('.dditem')].find(c => c !== it &&
            ev.clientY < top + c.offsetTop + c.offsetHeight / 2) || null;
          let now = ph.nextElementSibling;
          if (now === it) now = it.nextElementSibling;
          if (now !== next) slide(() => list.insertBefore(ph, next));
        };
        const up = () => {
          it.removeEventListener('pointermove', move); it.removeEventListener('pointerup', up);
          it.removeEventListener('pointercancel', up);
          if (!lifted) return;
          const r = ph.getBoundingClientRect();                       // glide into the gap, then settle
          it.style.transition = 'top .15s ease, left .15s ease';
          it.style.top = r.top + 'px'; it.style.left = r.left + 'px';
          setTimeout(() => { ph.replaceWith(it); it.classList.remove('ddlifted'); it.removeAttribute('style'); report(); }, 160);
        };
        it.addEventListener('pointermove', move); it.addEventListener('pointerup', up); it.addEventListener('pointercancel', up);
      });
      report();
    });

  // ------------------------------------------------------------------ 7. select several, drag them together
  card('Pick several, drag them together', 'html5',
    'Click a paper to select it; ⌘ or Ctrl-click adds one, Shift-click a range. Drag any selected paper and all of ' +
    'them move, under a drag image that says how many. Drag them back to take them off the reading list.',
    (body, say) => {
      const src = el('div', {class: 'ddcol'}, el('h3', {text: 'Papers'}));
      const dst = el('div', {class: 'ddcol'}, el('h3', {text: 'Reading list'}));
      DD.papers.slice(0, 8).forEach(p => src.append(paperItem(p)));
      body.append(el('div', {class: 'ddcols two'}, src, dst));
      let anchor = null, moving = [];
      const clear = () => body.querySelectorAll('.ddsel').forEach(c => c.classList.remove('ddsel'));
      body.addEventListener('click', e => {
        const it = closest(e, '.dditem');
        if (!it) return;
        const box = it.parentNode, all = [...box.querySelectorAll('.dditem')];
        body.querySelectorAll('.ddsel').forEach(c => { if (c.parentNode !== box) c.classList.remove('ddsel'); });
        if (e.shiftKey && anchor && anchor.parentNode === box) {
          const [a, b] = [all.indexOf(anchor), all.indexOf(it)].sort((x, y) => x - y);
          all.forEach((c, i) => c.classList.toggle('ddsel', i >= a && i <= b));
        } else if (e.metaKey || e.ctrlKey) {
          it.classList.toggle('ddsel'); anchor = it;
        } else {
          clear(); it.classList.add('ddsel'); anchor = it;
        }
        say(plural(body.querySelectorAll('.ddsel').length, 'paper') + ' selected');
      });
      body.addEventListener('dragstart', e => {
        const it = closest(e, '.dditem');
        if (!it) return;
        if (!it.classList.contains('ddsel')) { clear(); it.classList.add('ddsel'); }
        moving = [...it.parentNode.querySelectorAll('.ddsel')];
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', moving.map(c => c.title).join('\n'));
        // A custom drag image: any element that's in the page when setDragImage runs (here off-screen, then removed).
        const ghost = el('div', {class: 'ddghost', text: moving.length === 1 ? short(it.title, 40) : plural(moving.length, 'paper')});
        document.body.append(ghost);
        e.dataTransfer.setDragImage(ghost, 12, 12);
        setTimeout(() => ghost.remove(), 0);
        requestAnimationFrame(() => moving.forEach(c => c.classList.add('dddragging')));
      });
      body.addEventListener('dragend', () => {
        moving.forEach(c => c.classList.remove('dddragging'));
        moving = [];
        [src, dst].forEach(z => z.classList.remove('ddover'));
      });
      for (const zone of [src, dst]) {
        zone.addEventListener('dragover', e => {
          if (!moving.length || moving[0].parentNode === zone) return;   // only the other box takes them
          e.preventDefault();
          zone.classList.add('ddover');
        });
        zone.addEventListener('dragleave', e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove('ddover'); });
        zone.addEventListener('drop', e => {
          e.preventDefault();
          zone.classList.remove('ddover');
          moving.forEach(c => zone.append(c));
          say(plural(dst.querySelectorAll('.dditem').length, 'paper') + ' on the reading list');
        });
      }
      say('Nothing on the reading list yet');
    });

  // ------------------------------------------------------------------ 8. folders (a tree)
  card('Folders: move items between groups', 'html5',
    'The defects in their groups from vocab/groups.yaml. Drag a defect to reorder it, into another group, or onto a ' +
    'group\'s name. Hover over a closed group while dragging and it opens. Click a group\'s name to open or close it.',
    (body, say) => {
      const tree = el('div', {class: 'ddtree'});
      for (const g of DD.tree) {
        const ul = el('ul');
        g.items.forEach(n => ul.append(el('li', {class: 'dditem', draggable: 'true', 'data-id': n}, n)));
        tree.append(el('div', {class: 'ddfolder', 'data-group': g.group},
          el('div', {class: 'ddfh'}, el('span', {class: 'ddtw'}), g.group, el('span', {class: 'n'})), ul));
      }
      body.append(tree);
      const refresh = () => tree.querySelectorAll('.ddfolder').forEach(f => {
        f.querySelector('.n').textContent = f.querySelectorAll('li').length;
        f.querySelector('.ddtw').textContent = f.classList.contains('collapsed') ? '▸' : '▾';
      });
      let dragged = null, opening = null, openTimer = null;
      const stopOpening = () => { clearTimeout(openTimer); openTimer = null; opening = null; };
      tree.addEventListener('click', e => {
        const h = closest(e, '.ddfh');
        if (h) { h.parentNode.classList.toggle('collapsed'); refresh(); }
      });
      tree.addEventListener('dragstart', e => {
        dragged = closest(e, 'li');
        if (!dragged) return;
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', dragged.dataset.id);
        requestAnimationFrame(() => dragged && dragged.classList.add('dddragging'));
      });
      tree.addEventListener('dragend', () => {
        if (dragged) dragged.classList.remove('dddragging');
        dragged = null;
        stopOpening();
        tree.querySelectorAll('.ddover').forEach(x => x.classList.remove('ddover'));
        refresh();
      });
      tree.addEventListener('dragover', e => {
        if (!dragged) return;
        const h = closest(e, '.ddfh'), ul = closest(e, 'ul');
        tree.querySelectorAll('.ddover').forEach(x => { if (x !== h) x.classList.remove('ddover'); });
        if (h) {
          e.preventDefault();
          h.classList.add('ddover');
          const f = h.parentNode;
          if (f.classList.contains('collapsed') && opening !== f) {          // "spring-loaded": opens after a moment
            stopOpening();
            opening = f;
            openTimer = setTimeout(() => { f.classList.remove('collapsed'); refresh(); }, 700);
          }
          return;
        }
        stopOpening();
        if (ul) {
          e.preventDefault();
          const after = itemAfter(ul, e.clientY, 'li');
          if (after !== dragged.nextElementSibling || dragged.parentNode !== ul) ul.insertBefore(dragged, after);
        }
      });
      tree.addEventListener('drop', e => {
        if (!dragged) return;
        e.preventDefault();
        const h = closest(e, '.ddfh');
        if (h) h.parentNode.querySelector('ul').append(dragged);
        say(`${dragged.dataset.id} is in ${dragged.closest('.ddfolder').dataset.group}`);
      });
      refresh();
      say(plural(DD.tree.length, 'group'));
    });

  // ------------------------------------------------------------------ 9. files from the computer
  card('Drop files from your computer', 'html5',
    'Drag files, or a folder, from Finder or the desktop onto the box. They are read here in the browser (name, ' +
    'size and type, a PDF\'s version and pages, a picture\'s thumbnail); nothing is uploaded.',
    (body, say) => {
      const input = el('input', {type: 'file', multiple: true, hidden: true});
      const zone = el('div', {class: 'dddrop'}, el('b', {text: 'Drop files here'}),
        el('div', {class: 'note'}, 'or ', el('button', {type: 'button', class: 'linkbtn', text: 'choose files', onclick: () => input.click()})));
      const table = el('table', {class: 'ddfiles'});
      body.append(zone, input, table);
      const size = b => b >= 1e6 ? (b / 1e6).toFixed(1) + ' MB' : b >= 1e3 ? Math.round(b / 1e3) + ' KB' : plural(b, 'byte');
      async function describe(f) {
        if (/pdf/.test(f.type) || /\.pdf$/i.test(f.name)) {
          const v = (await f.slice(0, 1024).text()).match(/%PDF-(\d\.\d)/);
          if (!v) return 'called a PDF, but it has no PDF header';
          let pages = '';
          if (f.size < 60e6) {                                     // a rough count of the page objects
            const n = (new TextDecoder('latin1').decode(await f.arrayBuffer()).match(/\/Type\s*\/Page(?![a-z])/g) || []).length;
            if (n) pages = ', about ' + plural(n, 'page');
          }
          return `PDF version ${v[1]}${pages}`;
        }
        if (f.type.startsWith('image/')) {
          const img = el('img', {src: URL.createObjectURL(f), alt: '', style: 'max-height:40px;max-width:90px;border-radius:4px'});
          img.onload = () => URL.revokeObjectURL(img.src);
          return img;
        }
        if (f.type.startsWith('text/') || /\.(txt|md|csv|json|py|js|ya?ml)$/i.test(f.name))
          return '“' + short((await f.slice(0, 400).text()).split('\n')[0], 80) + '”';
        return f.type ? 'a ' + f.type + ' file' : 'unknown type';
      }
      async function show(files, how) {
        table.replaceChildren(el('tr', {}, ['Name', 'Size', 'What it is'].map(h => el('th', {text: h}))));
        say(`${plural(files.length, 'file')} ${how}`);
        for (const f of files) {
          const what = el('td');
          table.append(el('tr', {}, el('td', {text: f.name}), el('td', {text: size(f.size)}), what));
          try { what.append(await describe(f)); } catch (_) { what.textContent = 'couldn\'t be read'; }
        }
      }
      const fileOf = entry => new Promise((ok, no) => entry.file(ok, no));
      zone.addEventListener('dragover', e => {
        if (!isFiles(e)) return;                       // only files (not text or links) are welcome here
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
        zone.classList.add('ddover');
      });
      zone.addEventListener('dragleave', e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove('ddover'); });
      zone.addEventListener('drop', async e => {
        e.preventDefault();
        zone.classList.remove('ddover');
        // The drop's contents are only readable right now, so take them before any await.
        const plain = [...e.dataTransfer.files];
        const entries = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
        const files = [];
        for (const en of entries) {
          if (en.isFile) files.push(await fileOf(en));
          else if (en.isDirectory) {                   // a folder: the files directly inside it
            const kids = await new Promise((ok, no) => en.createReader().readEntries(ok, no));
            for (const k of kids) if (k.isFile && !k.name.startsWith('.')) files.push(await fileOf(k));
          }
        }
        show(files.length ? files : plain, 'dropped');
      });
      input.addEventListener('change', () => show([...input.files], 'chosen'));
      say('Waiting for files');
    });

  // ------------------------------------------------------------------ 10. to and from other apps
  card('To and from other apps', 'html5',
    'Drag a paper card out of the page: into Notes, a text editor, an email or the address bar it arrives as a link ' +
    'to the paper. Then drag anything into the box (selected text, a link, an image from another tab, a file) to see ' +
    'every format the browser hands over with it.',
    (body, say) => {
      const cards = el('div');
      DD.papers.slice(0, 3).forEach(p => {
        const url = location.origin + '/paper/' + encodeURIComponent(p.slug);
        const it = paperItem(p);
        it.addEventListener('dragstart', e => {
          // One drag can carry several formats; the app it lands in takes the one it understands best.
          e.dataTransfer.effectAllowed = 'copyLink';
          e.dataTransfer.setData('text/uri-list', url);
          e.dataTransfer.setData('text/plain', `${p.title} (${p.year || 'no year'}) ${url}`);
          e.dataTransfer.setData('text/html', `<a href="${url}">${esc(p.title)}</a>`);
        });
        cards.append(it);
      });
      const zone = el('div', {class: 'dddrop', style: 'margin-top:8px'}, el('b', {text: 'Drop anything here'}),
        el('div', {class: 'note', text: 'to see each format (MIME type) that came with it'}));
      const out = el('div', {class: 'ddinspect'});
      body.append(cards, zone, out);
      zone.addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; zone.classList.add('ddover'); });
      zone.addEventListener('dragleave', e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove('ddover'); });
      zone.addEventListener('drop', e => {
        e.preventDefault();
        zone.classList.remove('ddover');
        const dt = e.dataTransfer;
        const rows = [...dt.types].map(t => [t, t === 'Files'
          ? plural(dt.files.length, 'file') + ': ' + [...dt.files].map(f => f.name).join(', ') : dt.getData(t)]);
        out.replaceChildren(el('table', {class: 'ddfiles'}, el('tr', {}, el('th', {text: 'Format'}), el('th', {text: 'What came with it'})),
          rows.map(([t, v]) => el('tr', {}, el('td', {}, el('code', {text: t})),
            el('td', {text: v ? short(v, 300) : '(empty: some formats can only be read by the page they came from)'})))));
        say(plural(rows.length, 'format') + ' received');
      });
      say('Drag a card out, or something in');
    });

  // ------------------------------------------------------------------ 11. a bin, with undo
  card('Drag to the bin, with undo', 'html5',
    'Drag a defect onto the bin to remove it. Every removal can be undone, most recent first.',
    (body, say) => {
      const pool = el('div', {class: 'ddpool'});
      DD.defects.slice(0, 10).forEach(d => pool.append(el('span', {class: 'ddchip', draggable: 'true', 'data-id': d.name}, d.name)));
      const bin = el('div', {class: 'ddtrash'}, el('span', {class: 'icon', 'aria-hidden': 'true', text: '🗑'}),
        el('span', {class: 'note', text: 'Drop here to remove'}));
      const undo = el('button', {type: 'button', class: 'ghost', text: 'Undo', disabled: true});
      body.append(pool, el('div', {class: 'ddrow'}, bin, undo));
      const removed = [];
      let dragged = null;
      pool.addEventListener('dragstart', e => {
        dragged = closest(e, '.ddchip');
        if (!dragged) return;
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', dragged.dataset.id);
      });
      pool.addEventListener('dragend', () => { dragged = null; bin.classList.remove('ddover'); });
      bin.addEventListener('dragover', e => { if (dragged) { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; bin.classList.add('ddover'); } });
      bin.addEventListener('dragleave', e => { if (!bin.contains(e.relatedTarget)) bin.classList.remove('ddover'); });
      bin.addEventListener('drop', e => {
        if (!dragged) return;
        e.preventDefault();
        const chip = dragged;
        removed.push([chip, chip.nextElementSibling]);             // remember where it was, to put it back
        chip.remove();
        // dragend goes to the chip, which is no longer in the page, so the pool never hears it: tidy up here.
        dragged = null;
        bin.classList.remove('ddover');
        undo.disabled = false;
        bin.animate([{transform: 'scale(1.06)'}, {transform: 'scale(1)'}], {duration: 200});
        say(`Removed ${chip.dataset.id}; ${plural(removed.length, 'removal')} to undo`);
      });
      undo.addEventListener('click', () => {
        const last = removed.pop();
        if (!last) return;
        const [chip, next] = last;
        pool.insertBefore(chip, next && next.parentNode === pool ? next : null);
        chip.animate([{opacity: 0, transform: 'translateY(-6px)'}, {opacity: 1, transform: 'none'}], {duration: 250});
        undo.disabled = !removed.length;
        say(`Put back ${chip.dataset.id}`);
      });
      say('Nothing removed');
    });

  // ------------------------------------------------------------------ 12. drag out a range on a chart
  card('Select a range by dragging', 'pointer',
    'Papers in the database by year. Drag across the chart to select years, drag the selection to move it, or drag ' +
    'its edges to resize it. Double-click to clear.',
    (body, say) => {
      const Y = DD.years;
      if (!Y.length) { say('No paper years in the database'); return; }
      const y0 = Y[0][0], n = Y[Y.length - 1][0] - y0 + 1, counts = new Array(n).fill(0);
      Y.forEach(([y, c]) => { counts[y - y0] = c; });
      const W = 600, H = 140, bw = W / n, max = Math.max(...counts);
      const svg = svgEl('svg', {viewBox: `0 0 ${W} ${H + 18}`, role: 'img', 'aria-label': 'Papers by year'});
      counts.forEach((c, i) => {
        const h = c / max * (H - 8);
        const bar = svgEl('rect', {x: i * bw + 0.5, y: H - h, width: Math.max(1, bw - 1), height: h, rx: 1.5, class: 'ddbar'});
        const t = svgEl('title'); t.textContent = `${y0 + i}: ${plural(c, 'paper')}`; bar.append(t);
        svg.append(bar);
      });
      for (let y = Math.ceil(y0 / 5) * 5; y < y0 + n; y += 5) {
        const t = svgEl('text', {x: (y - y0 + 0.5) * bw, y: H + 14, 'text-anchor': 'middle', class: 'ddaxis'});
        t.textContent = y;
        svg.append(t);
      }
      const sel = svgEl('rect', {y: 0, height: H, class: 'ddselrect', visibility: 'hidden'});
      const hl = svgEl('rect', {y: 0, height: H, width: 8, rx: 2, class: 'ddhandle', visibility: 'hidden'});
      const hr = svgEl('rect', {y: 0, height: H, width: 8, rx: 2, class: 'ddhandle', visibility: 'hidden'});
      svg.append(sel, hl, hr);
      body.append(el('div', {class: 'ddbrush'}, svg));
      let range = null;                                            // [first, last] year index, inclusive
      const indexAt = x => {
        const r = svg.getBoundingClientRect();
        return Math.max(0, Math.min(n - 1, Math.floor((x - r.left) / r.width * n)));
      };
      function draw() {
        [sel, hl, hr].forEach(x => x.setAttribute('visibility', range ? 'visible' : 'hidden'));
        svg.querySelectorAll('.ddbar').forEach((b, i) => b.classList.toggle('on', !range || (i >= range[0] && i <= range[1])));
        if (!range) { say(`${y0}–${y0 + n - 1}: drag across the chart to pick years`); return; }
        const x = range[0] * bw, w = (range[1] - range[0] + 1) * bw;
        sel.setAttribute('x', x); sel.setAttribute('width', w);
        hl.setAttribute('x', x - 4); hr.setAttribute('x', x + w - 4);
        let total = 0;
        for (let i = range[0]; i <= range[1]; i++) total += counts[i];
        say(`${y0 + range[0]}–${y0 + range[1]}: ${plural(total, 'paper').replace(/^\d+/, total.toLocaleString())}`);
      }
      svg.addEventListener('pointerdown', e => {
        e.preventDefault();
        svg.setPointerCapture(e.pointerId);
        const start = indexAt(e.clientX), orig = range && [...range];
        const mode = !range ? 'new' : e.target === hl ? 'left' : e.target === hr ? 'right' : e.target === sel ? 'move' : 'new';
        if (mode === 'new') { range = [start, start]; draw(); }
        const move = ev => {
          const j = indexAt(ev.clientX);
          if (mode === 'new') range = [Math.min(start, j), Math.max(start, j)];
          else if (mode === 'left') range = [Math.min(j, range[1]), range[1]];
          else if (mode === 'right') range = [range[0], Math.max(j, range[0])];
          else { const d = Math.max(-orig[0], Math.min(n - 1 - orig[1], j - start)); range = [orig[0] + d, orig[1] + d]; }
          draw();
        };
        const up = () => {
          svg.removeEventListener('pointermove', move); svg.removeEventListener('pointerup', up);
          svg.removeEventListener('pointercancel', up);
        };
        svg.addEventListener('pointermove', move); svg.addEventListener('pointerup', up); svg.addEventListener('pointercancel', up);
      });
      svg.addEventListener('dblclick', () => { range = null; draw(); });
      draw();
    });

  // ------------------------------------------------------------------ 13. resize panels
  card('Resize panels', 'pointer',
    'Drag the bar between the two panels to resize them; double-click it to even them out. From the keyboard: ' +
    'focus the bar (Tab) and press ← or →.',
    (body, say) => {
      const a = el('div', {class: 'ddpane'}, el('b', {text: 'Defects'}), el('ul', {class: 'note'}, DD.defects.slice(0, 8).map(d => el('li', {text: d.name}))));
      const b = el('div', {class: 'ddpane'}, el('b', {text: 'Sensors'}), el('ul', {class: 'note'}, DD.sensors.slice(0, 8).map(s => el('li', {text: s.name}))));
      const bar = el('div', {class: 'dddiv', role: 'separator', tabindex: '0', 'aria-orientation': 'vertical',
        'aria-valuemin': '15', 'aria-valuemax': '85', 'aria-label': 'Resize the panels'});
      const wrap = el('div', {class: 'ddsplit'}, a, bar, b);
      body.append(wrap);
      const set = pct => {
        pct = Math.max(15, Math.min(85, pct));
        a.style.flex = `0 0 ${pct}%`; b.style.flex = '1 1 0';
        bar.setAttribute('aria-valuenow', Math.round(pct));
        say(`Left ${Math.round(pct)}%, right ${100 - Math.round(pct)}%`);
        return pct;
      };
      let pct = set(50);
      bar.addEventListener('pointerdown', e => {
        e.preventDefault();
        bar.setPointerCapture(e.pointerId);
        const r = wrap.getBoundingClientRect();
        const move = ev => { pct = set((ev.clientX - r.left) / r.width * 100); };
        const up = () => {
          bar.removeEventListener('pointermove', move); bar.removeEventListener('pointerup', up);
          bar.removeEventListener('pointercancel', up);
        };
        bar.addEventListener('pointermove', move); bar.addEventListener('pointerup', up); bar.addEventListener('pointercancel', up);
      });
      bar.addEventListener('dblclick', () => { pct = set(50); });
      bar.addEventListener('keydown', e => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        pct = set(pct + (e.key === 'ArrowLeft' ? -5 : 5));
      });
    });
})();
