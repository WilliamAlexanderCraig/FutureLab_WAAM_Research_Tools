# defecttool/: the code

One Python package (about 19,000 lines in 50 modules) plus `schema.sql` and three JavaScript files in `static/`.
Read the top-level `AGENTS.md` first for the goal and the rules (Python path, `.env`, LM Studio, the vault).

Every module starts with a docstring that explains what it does and why; read it before editing. Paths come from
`__init__.py`: `ROOT`, `DATA` (`data/`), `PDF_DIR`, `TEXT_DIR`, `DRAFT_DIR`, `REPORT_DIR`, `DB_PATH`
(`data/defects.db`), `VOCAB_DIR`. Import them; don't build paths by hand.

## Module map

### Core pipeline: paper → defect examples
| Module | What it does |
|---|---|
| `__init__.py` | The shared paths above. |
| `__main__.py` | Command line (`python -m defecttool ...`): `init`, `add`, `prompt`, `check`, `support-sheet`, `ingest`, `search`, `summary`, `refs`, `extract`, `pile`, `websearch`, `ocr`, `local-examples`, `serve`. `serve` also starts `ocr.warm` and the adjacent-field scheduler. Most newer features (passes, cause web, second opinion, adjacent fields, similar passages) have no command; they run as web jobs. |
| `schema.sql` | Every table and view. Run with `CREATE ... IF NOT EXISTS` on each start (`db.init`). |
| `db.py` | `connect()` (read-write, foreign keys on), `init()` (schema, vocabulary sync, `migrate()`), `NEW_COLUMNS` (columns added after a table was first made), `own_connection()` for worker threads, `get_or_add_term()` (an unknown name becomes a *provisional* term), extractor labels. |
| `vocab.py` | `Vocab.load()` reads `vocab/*.yaml`; `canonical(kind, text)` maps any wording to the canonical name; `key()` normalises. |
| `groups.py` | Defect and sensor groups from `vocab/groups.yaml` (matrix folding, Examples filters, which papers the camera / microphone passes read). |
| `pdftext.py` | PDF → `data/text/<slug>.txt` with `=== PAGE n ===` markers (pypdf); `slug_for()`; `read_pages()`. Calls `ocr` for pages with no text. |
| `ocr.py` | Scanned pages: drawn by `tools/render_pages.swift` (compiled once to `data/cache/render_pages`), read by Tesseract. `text_chars()` and `warm()` cache text lengths and word counts that pages need. |
| `drafts.py` | `build_prompt()` (fills `prompts/extract.md` with the vocabulary), the allowed values (`TIMINGS`, `PURPOSES`, `RESULTS`, `PAPER_TYPES`), `structure_errors()`. |
| `extract.py` | Extraction with Claude (Opus 5.5, streamed, `DRAFT_SCHEMA`) or LM Studio; `load_dotenv()`, `client()` (asks for gzip: the installed brotli is too old), `prepare()`, `extract_paper()`, `extract_many()` (parallel threads, first paper alone to warm the prompt cache), `save_reply()`, cost estimates. A cut-off local reply marks the paper so local runs skip it. Re-extracting archives the old draft. |
| `batches.py` | The same through the Message Batches API (half price, asynchronous): `submit`, `status`, `collect`, `cancel`; records in `data/batches/`. Equipment batches are collected here too. |
| `localllm.py` | LM Studio's OpenAI-style server: `status()`, `fits()`, `complete()` (schema-constrained), `use_model()` (make one model the only one loaded, at a given context), `restore()`, `models_on_disk()`. |
| `localprompt.py` | Extra help for local models: a category guide and worked examples (`prompts/local_examples.md`, built from verified examples). |
| `verify.py` | The quote check: `compact()`, `check_quote()` (found / wrong_page / not_found), `check_draft()`, report text. |
| `support.py` | Does each quote back its claim? Rule-based `hints()`, judge verdicts from `data/support/<slug>.json`, `assess()`, `fact_key()` (`ex2.detections.1`), the judge's review sheet. |
| `ingest.py` | `check()` (quote + support) and `ingest()`: replaces a paper's examples, facts and evidence; skips out-of-scope processes; writes `data/reports/<slug>.md`. |
| `scope.py` | Which processes count: wire-arc in, wire-laser / EB in but tagged (`papers.wire_beam`, `examples.family`), powder / friction stir / laser-only out. Regexes used on titles, references and examples. |

### Getting more papers
| Module | What it does |
|---|---|
| `refs.py` | Reference lists: parse them (`split_references`, `find_doi`), look each up (Crossref, OpenAlex, file cache in `data/cache/`), download open-access PDFs, topic checks (`relevance`, `screen`, `CORE`, `TOPICS`), and `add_pdf()` / `add_as_paper()`, the one way a PDF becomes a paper. |
| `pile.py` | The suggested pile (`pile` table): `scan_references` (offline title check), `search_web` (OpenAlex), `fetch` (free copies), `add_papers`, `tidy` (merge duplicates), title matching by word runs. |
| `finders.py` | More routes to a PDF: Semantic Scholar, arXiv, `attach`, the inbox and Downloads (`match_inbox`), Zotero (read-only copy of its database), opening free copies or publisher pages in the user's browser, `set_env()` for `.env`. |
| `publisher.py` | Elsevier, Wiley and CORE APIs (keys in `.env`), each tried once per paper (the pile table's `api_tried` column). |
| `priority.py` | Scores papers worth getting by hand first (cited by, sensors the database lacks, defect words, institutions). |
| `parallel.py` | `run(items, work, on_result)`: network work in threads, one database writer, Stop within a second, hung items abandoned, pauses when the internet drops (so failures aren't saved as "no copy"). |
| `polite.py` | `wait(url)`: a per-host pace shared by all threads. Every web request goes through it. |
| `authors.py` | Authors and institutions from OpenAlex; rankings for the Authors tab. |

### Cheap first reads
| Module | What it does |
|---|---|
| `triage.py` | Haiku (or local) answers: did the authors observe defects in their own wire-arc builds? yes / unsure go on to full extraction. `call_with_retry()` waits out rate limits (used by other passes too). |
| `relevance.py` | Haiku reads the start and conclusions: process, how central defects are, kind of paper. `level()` turns that into WAAM defect paper / related / not relevant. Its "WAAM defect paper" set picks the papers for the cause passes. |

### Extra passes (one read of a paper for one kind of detail)
| Module | Table | Reads which papers |
|---|---|---|
| `equipment.py` | `equipment` | any paper not read yet; ~50 standard types; brand and model matching (`brand_key`, `model_key`) |
| `vision.py` | `vision_cameras` | papers with an in-situ Vision-group detection; checks every number against the paper. Also holds the shared `_claude_reply` / `_lmstudio_reply` / `MODELS` the later passes reuse |
| `audio.py` | `audio_sensors` | papers with an Acoustic-group detection, plus papers that mention microphones often |
| `accuracy.py` | `accuracy_results` | papers with detection examples and accuracy words; results tied to detections D1, D2, ... |
| `datasets.py` | `dataset_entries` | machine-learning papers and data papers; checks links are printed, then opens each once |
| `issues.py` | `issue_categories` | groups the problems cameras and microphones report into fixed categories (Haiku, 120 a request) |

### Cause web
| Module | What it does |
|---|---|
| `causes.py` | Phase 1: each extracted cause → typed links (`process parameter`, `condition or material`, `mechanism`, `defect`) with a state (`high` / `low` / `present`) on the link. Tables `cause_decomp`, `cause_links`; replies kept in `data/causes/replies.jsonl` and reused. |
| `causal.py` | Phase 5: a full-paper read for every cause → defect relation it states, with basis (own results / cited). Tables `causal_relations`, `relation_links`. |
| `causal_support.py` | Haiku checks each relation against the text around its quotes: supported / partly / unsupported. |
| `consequences.py` | What defects result in (fatigue, strength, ...): `consequence_items`. |
| `causegraph.py` | Phase 2: embeds node names, builds a merge tree (via `embed_cluster.py`), names groups with Haiku, `web_data()` for the page, the defect → defect view, evidence. Fixes in `vocab/causes.yaml`. |
| `embed_cluster.py` | Runs in `.venv-embed`: embeds names and builds the average-linkage tree with must-link / cannot-link fixes. |

### Second opinion
| Module | What it does |
|---|---|
| `crosscheck.py` | `check` (another model confirms or disputes each fact, quoting the paper) or `blind` (extract again, `compare()` lines the two up, a judge reads only the disagreements, blind to who wrote what). Runs several papers at once on a local model, scheduled to fit LM Studio's shared context (`_run_phase`, `tokens_needed`, `ContextFull`). Never changes drafts; results in `data/crosscheck/` and `crosschecks`. |

### Adjacent fields (kept apart from the paper database)
| Module | What it does |
|---|---|
| `adjacent.py` | Web lookups by topic and field (Claude's web search tool, then a structuring call), saved searches, settings (`data/adjacent/settings.json`), the research agent (`explore`, `suggest_topics`, `run_searches`, daily budget). Tables `adjacent_*`. |
| `adjlocal.py` | The same with a local model: the tool searches (OpenAlex, Brave or DuckDuckGo), the model picks from a numbered list (so every link is real). `holding()` loads the model once for a run. |
| `adjacent_fetch.py` | Free copies of adjacent items (PDFs or page text) into `data/adjacent/files/`. |
| `adjgraph.py` | Methods → defects graph from the items' tags, grouped by meaning like the cause web, each link marked gap / after build / in WAAM against the paper database. Fixes in `vocab/adjacent_graph.yaml` (created when first used). |
| `snapshot.py` | Web pages shown inside the explorer: `frame_policy()` reads a site's X-Frame-Options / CSP `frame-ancestors` (may it be framed?), and `snapshot()` fetches a page once, strips everything that could run (`clean()`), and keeps it in `data/adjacent/snapshots/`. Served by `/adjacent/<id>/snapshot` with a no-scripts CSP, framed with `sandbox="allow-same-origin"` so the page can mark text in it. |
| `explore.py` | The Explore map: embeds topics and references (`Embedder` talks to `embed_worker.py`), `expand`, `connect`, maps saved in `adjacent_maps`. |

### Similar passages
| Module | What it does |
|---|---|
| `similar.py` | Splits each paper into passages (`chunk`, never across a page), embeds them (`Worker` → `embed_worker.py`), stores float16 vectors in its own SQLite file `data/similar/index.db`, and searches in memory (`Index`, `find`). |
| `embed_worker.py` | Runs in `.venv-embed`: one JSON request per line on stdin, vectors back on stdout. Shared by Explore and Similar. |

### Web app and the rest
| Module | What it does |
|---|---|
| `web.py` | The Flask app: every route, the job system, and the whole HTML/CSS/JS template (`PAGE`). See below. |
| `clips.py` | The Clipboard: links saved quickly (`clips` table, deduplicated by `adjacent.norm_url`), each page read once (`fetch_page`: HTML meta and text, or a PDF's first pages; polite, honest user agent), and `auto_tag`: vocabulary names found in the text (free) plus Claude's topic tags, kind, relevance and a "why it matters" line (structured output; Claude Opus 5.5 at low effort with the server-side fallback, or Claude Haiku 5.5). Tags carry their source (`vocab`, `claude`, `you`); re-tagging replaces only the automatic ones. |
| `chartdata.py` | The database shaped for the Charts tab (`build(con)`): rankings, the defect × sensor evidence-and-gap map, UpSet combinations, accuracy values, yearly series, the defect hierarchy, flows (sensor group → timing → result; parameter → defect → consequence) and the defect co-occurrence network. Read only. |
| `glossary.py` | Every label's explanation: feeds the Help page and every tooltip (matched by text). |
| `backup.py` | Copies the database (SQLite backup) and chosen folders to a dated folder or zip. |
| `mcpserver.py` | The MCP link (`python -m defecttool mcp`): a stdio JSON-RPC server, written without an MCP library, that the Claude desktop app starts to give a chat ~19 tools. Reading tools open the database read-only (`query_only`) and reuse `web.find_examples` / `web.matrix`, so their numbers match the pages; names are matched in any case or by alias (`canon`). Acting tools POST to the running explorer (`/jobs`, `/clips`, `/jobs/<id>/stop`), so jobs show on the Jobs tab. Paid jobs: `estimate_job` → the user says yes in the chat → `start_job(approved_cost_usd=...)`, which re-estimates and refuses a higher cost (shown rounded up, never under $0.01). Nothing may print to stdout (it carries the protocol): `serve()` points `sys.stdout` at stderr. A new tool is a function with `@tool(...)` and a JSON schema; mark anything that changes data `read_only=False`. |
| `static/` | The three graph pages' JavaScript, the Drag and drop tab's examples (`dragdrop.js`), the UI kit gallery (`uikit.js`) and the Charts tab (`charts.js`). See `static/AGENTS.md`. |

## The pattern every pass follows

`equipment`, `vision`, `audio`, `accuracy`, `datasets`, `relevance`, `causal`, `consequences` (and, close to it,
`triage` and `extract`) share one shape. Copy an existing one, e.g. `consequences.py`, for a new pass:

1. Constants: `<PASS>_DIR = DATA / "<pass>"`, `MODELS` (usually `vision.MODELS`), `SCHEMA` (JSON schema) and
   `local_schema()` (adds quote-length limits for constrained decoding).
2. `build_prompt()`; `candidates(con)` (which papers it is for), `done(con)`, `to_do(con)`.
3. `prepare(con, slug, vocab, log)` → `(paper row, system prompt, user message)` or `None` after logging why
   (e.g. no readable text).
4. Replies through `vision._claude_reply` / `vision._lmstudio_reply` (streamed, prompt cached, cost in `meta`).
5. `save_reply()` writes `data/<pass>/<slug>.json` (with `_meta`: model, date, cost) **before** loading it, then
   calls `ingest()`. A reply that isn't JSON is kept as `<slug>.reply.txt`.
6. `check(slug, items)` checks every quote with `verify.check_quote` and any numbers or names against the paper;
   a failing item gets `status = "flagged"` and `problems`, and is kept.
7. `ingest(con, slug)` deletes the paper's rows in its table and inserts the checked ones in one transaction, then
   sets `papers.<pass>_by` / `<pass>_on`. Re-running ingest from the saved JSON is free.
8. `extract_many(con, slugs, vocab, log, backend, model_id, progress, should_stop)` prepares every paper, then
   `parallel.run(...)` (several at once with Claude, one at a time locally) and returns stats.

Then wire it into the web app (a job action, an estimate route, a tab) as below.

## web.py

One file, in this order:
1. **Setup and helpers:** template filters, `db()` (read-only connection), filters for Examples, `matrix()`,
   `pie()`.
2. **Routes for the pages**, roughly in tab order: Examples `/`, `/matrix`, `/papers`, `/paper/<slug>`,
   `/similar...`, `/dragdrop` (with `dragdrop_data()`), `/ui` (with `uikit_data()`), `/charts` (with `chartdata.build()`), `/clips...` (the Clipboard), `/pdfof/<slug>` (a paper's PDF by its
   id, so `#page=N` links work), `/adjacent/<id>/frame-check` and `/adjacent/<id>/snapshot` (snapshot.py), `/crosscheck...`, the pile and Add papers pages (`/pile`, `/search`, `/add`, `/byhand`,
   inbox and Zotero), `/graph`.
3. **The job system** (from `JOBS = {}`): see below. Then the adjacent-field scheduler (`_adjacent_tick`,
   `start_adjacent_scheduler`: every 30 minutes when the agent is switched on).
4. **More page routes and estimates:** extract, equipment, vision / accuracy, cameras, microphones, datasets,
   cause web (`/causes...`), adjacent fields (`/adjacent...`, graph, explore, settings, the agent's on/off
   switch), relevance, accuracy, triage, equipment, authors, backup, the job status routes, `/pdf/<name>`.
5. **`PAGE`:** one Jinja template string for every page: CSS (colour tokens on `:root`, dark mode), the header
   and nav, macros, then one `{% if tab == '...' %}` / `{% elif tab == '...' %}` block per tab, then the shared
   JavaScript (`runJob`, the job bar, `poll`). It is compiled once through a `DictLoader` named `page.html`; routes
   call `render_template("page.html", tab="<tab>", ...)`.

To change a page, find its route (search `def <name>_view` or the URL), then its `tab == '<tab>'` block in `PAGE`.
Tab-specific JavaScript sits inside that block, except the three graphs in `static/`.

### The job system

Long work runs as a background job: a thread inside the server, shown on the Jobs tab, with a log, progress
(`job["current"]`) and Stop (`job["stop"]`, which the work checks through `should_stop`). Records go to
`data/jobs/<id>.json`. Jobs in the same `JOB_GROUPS` group take turns (one lock per group); others run side by
side. Jobs that switch the model loaded in LM Studio (second opinions, the research agent on a local model) wait
for other local-model jobs to finish (`_wait_for_local`).

Adding a background job means touching all of these in `web.py`:
1. `JOB_ACTIONS`: its label.
2. `JOB_GROUPS`: which kind of work it takes turns with (optional).
3. `start_job()`: the `needs` dict (what it requires: slugs, ids, or `[True]` for nothing), its label branch and
   any parameters it stores on the job.
4. `_run_job()`: the branch that does the work, passing `log`, `should_stop=lambda: job.get("stop")` and a
   `progress` that sets `job["current"]`.
5. The "stoppable" action lists in `jobs_active()` and `job_status()` (two places), if it checks Stop.
6. The page's button: `runJob(action, slugs)` or a `fetch` to `/jobs`, usually after an estimate route.
7. `glossary.py`: an entry for the new button's text.

Internal jobs (started by the explorer, not a page) use `start_internal_job()`.

## Database changes

- A new table: add it to `schema.sql` with `CREATE TABLE IF NOT EXISTS` (and its indexes). It appears on the next
  start.
- A new column on an existing table: add it to `db.NEW_COLUMNS` (`migrate()` runs `ALTER TABLE`). Also add it to the
  `CREATE TABLE` in `schema.sql` only if you want fresh databases to have it in place; `NEW_COLUMNS` is what
  existing databases get.
- Writes from threads: each thread needs its own connection (`db.own_connection(con)`, opened on the main thread);
  save one item per transaction so a stopped job keeps its work.

## Things that bite

- **The embedding model never loads into the explorer's Python.** `embed_worker.py` and `embed_cluster.py` run under
  `.venv-embed/bin/python` as subprocesses (`similar.Worker`, `explore.Embedder`, `causegraph._build_tree`).
- **LM Studio shares one context among parallel requests.** `crosscheck` budgets for it; anything else that sends
  local requests in parallel must too, or requests fail with "Context size has been exceeded".
- **A local model loaded on demand (JIT) gets LM Studio's default 8,192-token context** and unloads after an
  hour. `localllm.use_model(model, log, context=...)` loads it properly.
- **`TEXT_DIR` files are the evidence.** Quotes are checked against them, so changing a paper's text (e.g. reading
  it again with OCR, `ocr.reread_paper`) can turn verified quotes into not-found ones. `reread_paper` marks a paper
  for extraction again when its earlier extraction found nothing.
- **Page numbers are 1-based PDF page order**, not the journal's printed numbers.
- **Facts are matched to judge verdicts by position** (`ex2.detections.1`), so old verdicts are archived, never
  reused, when a paper is re-extracted.
- **Network results are cached forever** in `data/cache/` (except web searches, one day). Delete a cache file to
  refetch one answer.
