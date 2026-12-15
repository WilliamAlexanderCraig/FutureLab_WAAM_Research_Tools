# defecttool/static/: the JavaScript of the graph pages and the drag-and-drop playground

Plain browser JavaScript (no build step, no modules): each file is one IIFE loaded by a
`<script src="{{ url_for('static', filename='...') }}">` at the end of its tab's block in `web.py`'s `PAGE`
template. The three graph scripts come right after d3 (`d3@7.9.0` from cdn.jsdelivr.net, the only library; the Citation graph tab loads it too,
with its own inline script). The rest of the explorer's JavaScript is inline in that template, so the graph pages
need an internet connection for d3. Edits here need only a browser reload,
not a server restart (unless the browser caches the old file: reload with the cache cleared).

| File | Tab (`tab ==`) | Data it fetches | It posts to |
|---|---|---|---|
| `causeweb.js` (~600 lines) | Cause web (`causes`) | `/causes/data.json` (`causegraph.web_data`), `/causes/evidence` | `/causes/fix` (merge / split names, writes `vocab/causes.yaml`), `/jobs` (`causegroups`: rebuild groups) |
| `adjweb.js` (~410 lines) | Adjacent fields → Graph (`adjgraph`) | `/adjacent/graph/data.json` (`adjgraph.web_data`) | `/adjacent/graph/fix` (writes `vocab/adjacent_graph.yaml`), `/jobs` (`adjgraph`) |
| `adjexplore.js` (~430 lines) | Adjacent fields → Explore (`adjexplore`) | `/adjacent/explore/status`, `/node`, `/search`, `/researched`, `/maps/<id>`, `/adjacent/estimate` | `/adjacent/explore/expand`, `/connect`, `/maps` (save), `/adjacent/searches`, `/jobs` (`adjacent`, `adjacent_run`) |
| `dragdrop.js` (~690 lines) | Drag and drop (`dragdrop`) | nothing: its data is inlined as `const DD = {...}` (`web.dragdrop_data`) | nothing: a playground that saves nothing |
| `clips.js` (~250 lines) | Clipboard (`clips`) | its data is inlined as `const CL = {...}` (`web._clip_data`); `/clips.json` | `/clips` (save), `/clips/<id>/fetch`, `/tag`, `/update`, `/delete` |
| `charts.js` (~600 lines) | Charts (`charts`) | its data is inlined as `const CG = {...}` (`chartdata.build`); d3 and d3-sankey@0.12.3 from jsdelivr | nothing |
| `uikit.js` (~900 lines) | UI kit (`uikit`) | its data is inlined as `const UK = {...}` (`web.uikit_data`); `/pdfof/<slug>` (a paper's PDF by its id), `/adjacent/file/<id>` (a saved web page); PDF.js 3.11.174 from cdnjs, loaded only when the PDF example is opened | nothing: a gallery that saves nothing |

`dragdrop.js` is different from the other three: no d3, and 13 independent examples, each one `card(title, way,
how, build)` call, written to be read and copied on its own. Seven use the HTML5 drag-and-drop API (reorder with a
drop line, sort into groups, a board, select several, folders, files from Finder, to and from other apps, a bin
with undo) and five use pointer events (draw links, free placement, smooth FLIP reordering, a range on a chart,
resizable panels). Things learnt building it:
- `dragend` fires on the element being dragged. If the drop handler removes that element from the page, listeners
  higher up never hear it, so the drop handler must tidy up itself (see the bin example).
- `e.dataTransfer` contents (files, `webkitGetAsEntry`) can only be read during the `drop` event itself: copy them
  out before the first `await`.
- Browser automation can't start a native HTML5 drag with a mouse; test those with dispatched `DragEvent`s (a
  `new DataTransfer()` works), and the pointer-event ones with a real mouse drag.

## How they work

- **The server sends compact data once; everything else happens in the browser.** For the two graphs that means
  a merge tree (`names`, `merges [[a, b, distance, size]]`) that the slider cuts live into groups, plus links as
  arrays of indexes. The comment at the top of each file lists the exact data shape; keep it in step with the
  Python `web_data()` that produces it.
- **Drawing is SVG through d3:** `d3.select` for the elements, zoom, and `d3.forceSimulation` for layout. Each
  graph pulls its nodes towards fixed columns (cause web: one column per node type; adjacent graph: methods
  left, defects right); the Explore map is freely force-directed.
- **Settings persist per viewer in `localStorage`**, under a prefix per file (`cw.`, `aw.`, `ex.`), always wrapped
  in try/catch so the page works without it.
- **Colours come from the template's CSS tokens** (`var(--pie-1)` ... `var(--ink)`, `var(--line)`), so dark mode
  works. Don't hard-code colours.
- Text is escaped with the local `esc()` before going into HTML. Keep doing that: titles and tags come from papers
  and web pages.

## Checking a change

There are no JavaScript tests. Python tests cover the data endpoints (`tests/test_causegraph.py`,
`tests/test_adjgraph.py`, `tests/test_explore.py`). After editing, open the tab in a browser, use the slider,
filters and click-through, and look at the console for errors.

`uikit.js` is a gallery of about 40 interface elements in five sections (navigation, showing data, inputs and
filters, feedback and overlays, embedded content), each one `card(grid, name, goodFor, build)`. It has its own
light / dark preview: `.uk[data-theme=light|dark]` in the stylesheet redefines the colour tokens on that element only,
so dialogs and toasts are appended inside it to inherit them. The embedded-content examples:
- **PDF with highlights:** PDF.js renders the page to a canvas plus an invisible *text layer* (`renderTextLayer`,
  which needs `--scale-factor` set on its container). Highlights are found by matching letters and digits only
  (like `verify.compact`) across the text layer's spans and marking whole spans, so a highlight covers whole lines
  of PDF text rather than exact words. Links have the form `/ui#pdf=<slug>&page=<n>&q=<text>`.
- **Web pages:** a cross-origin page in an iframe can't be read or marked by this page, and many sites refuse to be
  framed at all (X-Frame-Options or CSP `frame-ancestors`; therness.com sends `SAMEORIGIN`, and Firefox then shows
  "Can't Open This Page"). So the card asks first (`/adjacent/<id>/frame-check`) and offers a new window instead.
  The markable view is a *snapshot* (`snapshot.py`): the page fetched once, scripts stripped, served from the explorer
  and framed with `sandbox="allow-same-origin"` (no scripts can run in it, but this page can reach in). Text is
  found and wrapped in `<mark>` across element boundaries (`findAndMark`, `wrapText`); scrolling uses the frame's
  own window so the outer page doesn't jump. Links: `/ui#web=<item id>&q=<text>`, and a *text fragment*
  (`#:~:text=start,end`) to open the live site at that text in a new tab.

`charts.js` draws 20 charts in seven sections by the question they answer (compare, gaps, distribution, time,
part-to-whole, flow, networks), each `card(grid, {title, q, good, table}, draw)`: `draw(plot, width, state, redraw)`
runs again when the card's width changes, and `table()` gives the rows for its table view. It follows the dataviz
rules: marks in the validated `--pie-*` palette (identical to the reference palette), at most 8 categories (group
lists of 9-10 fold to the top 3-5 plus grey "Other", or use one hue with hover emphasis), text in ink tokens with a
`paint-order` halo where it sits on marks, `shade()` for amounts (fades to the surface at zero) but `mixShare()`
(grey to blue) for shares, where neither end may vanish, and a second shade mixed towards `--ink` (`ALT1`, `ALT8`) so
it shows in dark mode too. d3 details that bit: `paddingOuter()` after `paddingTop()` undoes the top padding in
`d3.treemap`; an axis format like `','` prints `2.5e+2`, so counts use `',d'`.
