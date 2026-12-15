# Claude Papers Defect Tool: project overview and handover

A single document describing the whole project, written for moving it to a new agent (Hermes Agent) or a new
person. It covers what the tool is for, everything it can do, how the code and data are organised, how jobs and
"actions" run, the state of version control, and what is unfinished. Written 8 December 2026.

More detail lives in:

- `README.md`: the user manual (every tab and how to use it).
- `AGENTS.md` (top level) and one `AGENTS.md` per folder: guides for anyone editing the code. Each folder also has
  a `CLAUDE.md` that only contains `@AGENTS.md`, so Claude-based tools read the same guide.

---

## 1. What the project is for

A research evidence base on **detecting defects in wire-arc additive manufacturing (WAAM)**. It answers:

- which sensors detect which defects;
- when they detect them: during the build (`in_situ`), between layers (`between_layers`) or after it (`post_print`);
- how well, and with what accuracy;
- where nothing has been tried yet (the gaps).

The aim is to inform which in-situ monitoring to use. It gets there by reading thousands of research papers with
LLMs and turning them into a SQLite database of **defect examples**: one defect seen in one paper's own experiment,
with its material, process, causes, how it was detected and how it was mitigated. **Every fact carries a page
number and a verbatim quote**, and code checks every quote against the paper's text, so each example is either
`verified` or `flagged`.

**Size (8 Dec 2026):** 2,312 papers (1,790 extracted), 2,639 defect examples (587 verified), 8,036 facts
(2,200 detections), 2,262 adjacent-field items, ~250,000 embedded passages, 34 Clipboard links. The `data/`
folder is about 35 GB, mostly PDFs.

It is a **local, standalone experiment**: a Flask web app on the Mac at http://127.0.0.1:5050 (the "explorer"),
a command line, and an MCP server so an AI chat can drive it.

---

## 2. Rules that always apply

These matter more than anything else in this document. An agent taking over must keep them.

1. **Keep it separate from the Obsidian vault.** The user's WAAM vault (`~/Desktop/WAAM-Internship/`) is a
   different project. This tool never reads from or writes to it.
2. **Python:** always `/Users/williamcraig/anaconda3/bin/python3` (3.11). The `python3` on the PATH may be the
   system 3.9, which can't run this code. **Never `pip install` into Anaconda.** The embedding model's packages
   live only in `.venv-embed/` and run as a separate process.
3. **API keys live in `.env`.** Never print, log, commit or put them in a URL, file name or test.
4. **LM Studio: only one large model loaded at a time.** The Mac has 64 GB; loading a 29.5 GB model next to
   another once crashed it. Always go through `localllm.use_model()`, which unloads the others first.
5. **The web is a guest's place.** Open-access copies only; never get around paywalls, bot checks or CAPTCHAs;
   pace every request through `polite.wait(url)`; no personal details in requests.
6. **Claude calls cost money.** Every action that calls Claude shows an estimate and asks the user first. Keep it
   so, including through the MCP link (`estimate_job` → the user says yes → `start_job` with the approved cost).
7. **Restarting the explorer kills running jobs** (they are threads in the server process). Check
   `curl -s 127.0.0.1:5050/jobs/active` first.
8. **Never silently drop LLM output.** Replies are saved to disk before parsing; failures are kept and marked
   `flagged` with the reason. The reply files in `data/` are the record of what each model said: never delete or
   rewrite them in bulk; re-run `ingest` instead of editing tables by hand.
9. **Tests never touch the network, the API, LM Studio or the real `data/` folder.**
10. **Text the user sees** is plain British English ("aluminium", "colour") that says what happens and what it
    costs.

---

## 3. How it works

```
PDF ─► page text ─► LLM draft (JSON) ─► quote check + support check ─► database ─► pages, charts, MCP tools
 │                                                                         ▲
 └─ references ─► suggested pile ─► free copies / by hand ─► more PDFs ────┘
```

1. **Page text:** a PDF is copied to `data/pdfs/` and its text written to `data/text/<slug>.txt` with
   `=== PAGE n ===` markers. Scanned pages are read with OCR (macOS Vision, via `tools/render_pages.swift`).
2. **Extraction:** an LLM reads the text and writes `data/drafts/<slug>.json` following `prompts/extract.md` and a
   JSON schema (`extract.DRAFT_SCHEMA`). Backends: Claude Opus 5.5 (live), the Claude Batch API (half price,
   results within about an hour), or a local model in LM Studio (free).
3. **Quote check (`verify.py`):** every quote is matched against its cited page, ignoring case, punctuation,
   spacing and ligatures. Results: `found`, `wrong_page`, `not_found`.
4. **Support check (`support.py`):** does the quote actually back the claim? Automatic hints plus judge
   verdicts (`supported`, `partial`, `unsupported`). Unsupported facts flag their example and are left out of
   the "detected by" counts.
5. **Ingest (`ingest.py`):** the checked draft is loaded into `data/defects.db`.
6. **Growing the collection:** each paper's reference list is parsed; references are looked up (OpenAlex,
   Crossref, Semantic Scholar), checked for WAAM topics, and put on a **suggested pile**; free copies are
   downloaded; the rest can be got by hand (inbox folder, Downloads, Zotero, publisher APIs).

**Slug:** a paper's id everywhere: lower-case `a-z0-9-`, at most 80 characters (`pdftext.slug_for()`).

---

## 4. Capabilities

### 4.1 The explorer's tabs (http://127.0.0.1:5050)

| Tab | What it shows or does |
|---|---|
| **Examples** | Every defect example with filters (defect, defect group, material, process, sensor, sensor group, category, timing, origin, text, verified only), its facts and their quotes |
| **Defect × sensor** | The matrix: how many examples each sensor (group) detected, per defect (group), by timing and material; empty cells are gaps |
| **Equipment** | Make and model of the equipment each paper used (equipment pass) |
| **Cameras** | Camera set-ups of in-situ vision papers: frame rate, distance, resolution, exposure, filters, mounting, issues (camera pass) |
| **Microphones** | Microphones and acoustic sensors: type, placement, sampling, issues (microphone pass) |
| **Accuracy** | Reported accuracy, precision, recall, F1 and so on of detection methods (accuracy pass) |
| **Datasets** | The training data of machine-learning papers (dataset pass) |
| **Relevance** | Which papers are really WAAM defect papers (relevance pass) |
| **Cause web** | An interactive graph of cause → effect links ending in defects, grouped by meaning; the full-paper cause-and-effect reading, its support check, and consequences (what defects lead to) |
| **Adjacent fields** | A separate store of material from neighbouring fields (other metal AM, inspection, welding, standards, patents, news), with a research agent that searches on a schedule, a methods → defects graph, and an Explore map you build yourself; script-free snapshots of web pages |
| **Authors** | Authors and universities (from OpenAlex) |
| **Papers** | Every paper, who extracted it and when, reference counts; one page per paper with everything known about it |
| **Second opinion** | Another model checks an extraction, or extracts blind and a judge settles the differences |
| **Similar passages** | Highlight or type a sentence; find the passages closest in meaning in other papers (local embeddings) |
| **Citation graph** | Which papers cite which |
| **Drag and drop** | 13 drag-and-drop patterns, as building blocks for a future interface |
| **UI kit** | About 41 interface elements, including an embedded PDF with sentence highlights and links, and embedded web pages |
| **Charts** | 20 ways to chart the data (Sankey, gap map, UpSet, networks, chord, bump chart and more), d3-based |
| **Clipboard** | Paste a link to sort out later; auto tag (vocabulary names for free, plus Claude's tags for about $0.02) |
| **Add papers** | The step-by-step workflow for adding papers: inbox, suggested pile, finding free copies, triage, extraction |
| **Jobs** | Every background job, running or finished, with its full log |
| **Backup** | Back up the database and chosen folders to a dated folder or zip |
| **Help** | Every label explained (also shown as tooltips) |

A switch on the analysis pages leaves wire-laser and electron-beam papers out (`papers.wire_beam = 1`).

### 4.2 Background jobs ("actions")

Long tasks run as **background jobs**, started from the pages (or the MCP link) with `POST /jobs` and an
`action` name. They are threads inside the explorer. Each job's record and full log are saved to
`data/jobs/<id>.json` and shown on the Jobs tab. Jobs in the same **group** take turns (so two extractions don't
fight over LM Studio or the rate limit); jobs in different groups run at the same time. Most can be stopped; what
they finished is kept.

The table is `JOB_ACTIONS` / `JOB_GROUPS` in `defecttool/web.py`; the work itself is in `_run_job()`.

| Action | What it does | Group | Cost |
|---|---|---|---|
| `find` | Look up papers' references online (OpenAlex, Crossref) | references | Free |
| `download` | Download free PDFs of references | references | Free |
| `add` | Add references as papers | references | Free |
| `scan` | Check every reference's title for WAAM topics; matches go on the suggested pile | suggestions | Free |
| `pile_fetch` | Find and download free copies of suggested papers | suggestions | Free |
| `pile_add` | Add downloaded suggestions to the database | suggestions | Free |
| `inbox` | Match PDFs dropped in the inbox to suggested papers | suggestions | Free |
| `tidy` | Merge duplicate suggestions | suggestions | Free |
| `zotero_sync` | Bring the database up to date with Zotero | suggestions | Free |
| `pile_api` | Get PDFs through publisher APIs (Elsevier, Wiley, CORE) | apis | Free (needs keys) |
| `ocr` | Read scanned pages with OCR | extraction | Free (local) |
| `extract` | **The main reading:** defect examples, facts and quotes | extraction | Claude Opus 5.5 (~$0.20/paper), Batch API at half that, or LM Studio free |
| `batch_collect` | Collect finished Batch API results | extraction | Free |
| `crosscheck` | Second opinion by another model | extraction | Claude or LM Studio |
| `triage` | Quick check: is the paper worth extracting | triage | Claude Haiku 5.5 (fractions of a cent) or local |
| `relevance` | Is it a WAAM defect paper | relevance | Haiku/Opus or local |
| `equipment` | Equipment pass | equipment | Haiku (live or batch) or local |
| `vision` | Camera pass | vision | Haiku/Opus or local |
| `audio` | Microphone pass | audio | Haiku/Opus or local |
| `accuracy` | Accuracy pass | accuracy | Haiku/Opus or local |
| `datasets` | Dataset pass | datasets | Haiku/Opus or local |
| `issues` | Group the camera and microphone issues into categories | vision | Haiku, a fraction of a cent |
| `causelinks` | Break causes into cause → effect links | causes | Claude or local |
| `causegroups` | Group cause names by meaning (local embeddings; Haiku names the groups) | causes | About free |
| `causalpass` | Read papers for the cause-and-effect relations they state | causes | Haiku/Opus or local |
| `causalcheck` | Check those relations against the papers' text | causes | Haiku |
| `consequences` | Read papers for what their defects result in | causes | Haiku/Opus or local |
| `adjacent` | Look up a topic in an adjacent field on the web | adjacent | Claude Haiku/Sonnet with web search (~$0.09), or local with Brave Search |
| `adjacent_run` | Run saved adjacent-field searches, or let the research agent explore new topics | adjacent | Within a daily budget |
| `adjacent_fetch` | Download free copies of adjacent items | adjacent | Free |
| `adjgraph` | Group the adjacent methods and defects by meaning | adjgraph | About free |
| `authors` | Look up authors and universities | authors | Free |
| `similar_embed` | Embed papers' passages for Similar passages | similar | Free (local, ~1.5 h for all) |
| `backup` | Back up the database and papers | backup | Free |

**Research agent:** while the explorer runs, a scheduler checks every half hour (`start_adjacent_scheduler`). If
automatic searching is on (Adjacent fields tab, off by default, with a big on/off switch), it runs due saved
searches, or explores new topics in the chosen direction, within a daily spending limit.

### 4.3 Command line

```bash
cd "/Users/williamcraig/Desktop/Claude Papers Defect Tool"
PY=/Users/williamcraig/anaconda3/bin/python3
$PY -m defecttool serve                        # the explorer on http://127.0.0.1:5050
$PY -m defecttool mcp                          # the MCP link (an AI app starts this itself)
$PY -m defecttool add path/to/paper.pdf        # copy a PDF in and extract its text
$PY -m defecttool extract <slug> --estimate    # cost estimate; --backend claude | claude-batch | lmstudio
$PY -m defecttool check <slug>                 # check a draft's quotes without saving
$PY -m defecttool ingest <slug>                # check, then load into the database (or --all)
$PY -m defecttool search --defect porosity --sensor microphone --timing in_situ
$PY -m defecttool summary                      # counts by defect, material and sensor
$PY -m defecttool refs resolve --all           # reference lists: extract | resolve | download | status
$PY -m defecttool pile scan                    # the suggested pile: scan | list | fetch | add | dismiss | inbox | tidy
$PY -m defecttool websearch "WAAM acoustic monitoring" --from-year 2018 --add
$PY -m defecttool ocr --scanned                # OCR every paper without readable text
$PY -m pytest -q tests                         # the test suite
```

The extra passes, cause web, second opinions, adjacent fields and similar passages have no commands; they run
from the explorer as jobs.

### 4.4 The MCP link (AI access)

`defecttool/mcpserver.py` (`python -m defecttool mcp`) is an MCP server over stdin/stdout, written without an MCP
library. Any MCP client (Claude desktop chat, Claude Code, Hermes Agent, LM Studio) can start it and use 19 tools:

| Kind | Tools |
|---|---|
| Read (free, read-only, works with the explorer off) | `overview`, `search_papers`, `get_paper`, `find_examples`, `defect_sensor_matrix`, `read_paper_text`, `vocabulary`, `describe_database`, `run_sql` (SELECT only, `query_only`), `adjacent_items`, `clipboard`, `jobs`, `job_log` |
| Needs the explorer running | `similar_passages` |
| Act (through the explorer, shown on the Jobs tab) | `estimate_job`, `start_job`, `stop_job`, `save_link`, `start_explorer` |

- Filter names are matched in any case or by alias ("pores" finds Porosity), with suggestions when nothing matches.
- **Cost check:** `start_job` refuses a Claude job unless `approved_cost_usd` is at least the estimate, which it
  works out again itself. Estimates for paid jobs are rounded up and never shown as less than $0.01.
- Tools that change something are marked `readOnlyHint: false`, so clients ask before running them.
- Nothing may print to stdout (it carries the protocol); `serve()` sends stray prints to stderr.

### 4.5 Models and costs

| Use | Model |
|---|---|
| Full extraction | Claude Opus 5.5 (`claude-opus-5-5`) |
| Cheap passes, triage, group names, support checks | Claude Haiku 5.5 (`claude-haiku-5-5`) |
| Adjacent lookups | Haiku 5.5 or Sonnet 5.5, with Claude's web search tool |
| Free alternative for most passes | Any model loaded in LM Studio (e.g. Gemma), via `localllm` |
| Embeddings | BAAI/bge-small-en-v1.5 (384 dimensions), in `.venv-embed/`, cached in `data/causes/model/` |

Claude replies are constrained by a JSON schema (`output_config.format`); LM Studio by `response_format`.

---

## 5. How it is organised

### 5.1 Folders

```
Claude Papers Defect Tool/
├── AGENTS.md, CLAUDE.md     guides for agents editing the code (CLAUDE.md just imports AGENTS.md)
├── README.md                the user manual
├── PROJECT_OVERVIEW.md      this document
├── requirements.txt         pypdf, PyYAML, anthropic, Flask
├── setup_key.sh             helper to store the Anthropic key in .env
├── .env                     API keys (never commit or print)
├── .claude/launch.json      Claude's preview config for the explorer (uses a bare python3)
├── .venv-embed/             separate Python environment for the embedding model (fastembed, onnxruntime)
├── defecttool/              the code: ~55 modules, ~21,500 lines of Python
│   ├── web.py               every page, route and background job, and the single HTML template (PAGE)
│   ├── static/              JavaScript: causeweb, adjweb, adjexplore, dragdrop, uikit, charts, clips
│   └── schema.sql           the database schema
├── prompts/                 extract.md (extraction instructions), local_examples.md (examples for local models)
├── vocab/                   defect_types, materials, processes, sensors, causes, groups (YAML)
├── tests/                   46 test files, 421 tests, ~50 s, offline
├── tools/                   render_pages.swift (draws scanned pages for OCR)
└── data/                    everything stored: the database, PDFs, text, every model reply (~35 GB)
```

### 5.2 Code modules by part

| Part | Modules |
|---|---|
| Core pipeline | `pdftext`, `ocr`, `extract`, `batches`, `localllm`, `localprompt`, `drafts`, `verify`, `support`, `ingest`, `scope`, `db` |
| Vocabulary | `vocab`, `groups` (+ `vocab/*.yaml`) |
| Getting papers | `refs`, `pile`, `finders`, `publisher`, `priority`, `parallel`, `polite`, `authors` |
| Cheap first reads | `triage`, `relevance` |
| Extra passes | `equipment`, `vision` (cameras), `audio`, `accuracy`, `datasets`, `issues` |
| Cause web | `causes`, `causal`, `causal_support`, `consequences`, `causegraph`, `embed_cluster` |
| Second opinion | `crosscheck` |
| Adjacent fields | `adjacent`, `adjlocal`, `adjacent_fetch`, `adjgraph`, `explore`, `snapshot` |
| Similar passages | `similar`, `embed_worker` |
| Web app | `web`, `glossary`, `chartdata`, `clips`, `static/*.js` |
| AI access | `mcpserver` |
| Command line | `__main__` |
| Housekeeping | `backup` |

**Every extra pass follows the same pattern:** a prompt and JSON schema, a reply saved to `data/<pass>/<slug>.json`
before parsing, quotes checked with `verify.check_quote()`, rows in its own table, a `<pass>_on` column on
`papers` recording what's done, an estimate function, and a job action.

### 5.3 The database (`data/defects.db`)

```
papers ─► examples (one defect in one paper) ─► facts (defect / cause / detection / mitigation) ─► evidence (page, quote, result)
```

- `terms` and `term_aliases`: the vocabulary (defect, material, process, sensor with category).
- Views `example_overview` and `detection_overview` join these up for searching.
- Detection facts carry `sensor_id`, `timing`, `purpose` (`detection` or `characterisation`), `result`
  (`detected`, `missed`, `partial`), and `support`.
- Separate tables per pass: `equipment`, `vision_cameras`, `audio_sensors`, `accuracy_results`, `dataset_entries`,
  `relevance`, `issue_categories`, `cause_decomp`, `cause_links`, `causal_relations`, `relation_links`,
  `consequence_items`, `crosschecks`.
- Kept apart from the paper tables: `adjacent_*` (adjacent fields), `clips` (Clipboard), and the similar-passage
  index, which is its own file (`data/similar/index.db`).
- `refs` (each paper's reference list) and `pile` (suggested papers).
- New columns go in `db.NEW_COLUMNS`; the database runs in WAL mode; pages open it read-only.

### 5.4 The data folder

| Folder | Holds | Size | Rebuildable? |
|---|---|---|---|
| `defects.db` | The database | 80 MB | From the reply files, by `ingest` |
| `pdfs/` | Each paper's PDF | 15 GB | **No** (the originals) |
| `pile/` | PDFs of suggested papers | 15 GB | Partly |
| `adjacent/` | Adjacent-field settings, downloaded copies, graph, snapshots | 3.5 GB | Mostly (settings no) |
| `cache/` | Answers from OpenAlex, Crossref and others | 660 MB | Yes |
| `inbox/` | PDFs dropped in by the user | 450 MB | **No** |
| `refs/` | Open-access PDFs of references | 420 MB | Yes |
| `similar/` | Passage embeddings index | 415 MB | Yes (~1.5 h, free) |
| `text/` | Page-marked text of each paper | 150 MB | From the PDFs (but quotes were checked against this text) |
| `causes/` | Cause web replies, trees, embeddings, the embedding model | 80 MB | Replies cost money to remake |
| `drafts/`, `support/`, `reports/`, `equipment/`, `vision/`, `audio/`, `accuracy/`, `datasets/`, `relevance/`, `causal/`, `consequences/`, `crosscheck/` | **Model replies, one file per paper** | ~70 MB in all | **No: they cost money to remake** |
| `batches/` | Records of Batch API submissions | small | No |
| `jobs/` | Every job's record and log | 10 MB | History only |

`data/AGENTS.md` lists every folder and which module writes it.

### 5.5 Settings (`.env`)

Names only; the values are secret. `ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`), `BRAVE_API_KEY`,
`OPENALEX_API_KEY`, `CORE_API_KEY`, `ELSEVIER_API_KEY`, `ELSEVIER_INSTTOKEN`, `WILEY_TDM_TOKEN`, `LIBRARY_PROXY`,
`LMSTUDIO_URL`, `LMSTUDIO_MODEL`, `LMSTUDIO_CONTEXT`, `LMSTUDIO_MAX_TOKENS`, `LMSTUDIO_GUIDE`, `EXTRACT_WORKERS`,
`PILE_WORKERS`, `RESOLVE_WORKERS`, `PILE_ARXIV`, `VISION_MODEL`, `EQUIPMENT_MODEL`, `TRIAGE_MODEL`, `INBOX_DIR`,
`ZOTERO_DIR`, `BACKUP_DIR`. `DEFECTS_EXPLORER` (environment only) points the MCP link at another explorer address.

---

## 6. Version control and GitHub Actions

**There are no GitHub Actions.** The project has no `.github/workflows` folder, and nothing runs automatically on
GitHub. The git repository exists (`.git`, branch `master`) but has **no commits and no remote**: nothing is
under version control or on GitHub yet.

What runs automatically is all local:

- the **background jobs** described in 4.2 (the explorer's "actions"), started by hand from the pages or the MCP link;
- the **research agent's scheduler** inside the explorer (every 30 minutes, only if switched on);
- the **test suite**, run by hand.

### Before the first commit

`.gitignore` already leaves out `.env`, `data/defects.db`, `data/text/`, `data/reports/`, `data/pdfs/`,
`data/refs/`, `data/cache/`, `data/pile/`, `data/inbox/`, `data/batches/`, `data/jobs/`, `.venv-embed/`,
`data/causes/model/` and Python caches. It does **not** yet leave out:

- **`.env.bak-2026-12-06`**, a backup of the keys file. Add `.env*` to `.gitignore` before any commit.
- `data/similar/` (415 MB) and `data/adjacent/files/` (3.5 GB): large and rebuildable.
- `data/defects.db-wal` and `data/defects.db-shm` (the live database's side files).
- `.claude/worktrees/`.

The model replies (`data/drafts/`, the pass folders, `data/causes/replies.jsonl`) are small and are the most
valuable thing to keep under version control or back up, because they cost money to remake. The PDFs belong in a
backup (the Backup tab), not in git.

### If you add GitHub Actions later

A workflow that runs the tests would work without changes. The suite is offline, needs no keys, and skips the
page tests that need the real database. It needs Python 3.11, the packages in `requirements.txt`, and `pytest`.
The embedding model's tests use fakes, so `.venv-embed` isn't needed. Never give a workflow the real `.env`.

---

## 7. Running and checking

```bash
cd "/Users/williamcraig/Desktop/Claude Papers Defect Tool"
/Users/williamcraig/anaconda3/bin/python3 -m pytest -q tests          # 421 tests, ~50 s, no network
curl -s 127.0.0.1:5050/jobs/active                                    # anything running? (before a restart)
lsof -ti tcp:5050 | xargs kill                                        # stop the explorer (only when nothing runs)
/Users/williamcraig/anaconda3/bin/python3 -m defecttool serve         # start it (run in the background)
```

- Python changes and template changes (the template is inside `web.py`) need a restart; static JavaScript doesn't
  (each script's address carries its modification time).
- Check interface changes in a browser as well as with tests.
- Job logs: the Jobs tab, `curl -s "127.0.0.1:5050/jobs/<id>?full=1"`, or `data/jobs/<id>.json`.

---

## 8. Moving to Hermes Agent

**What carries over unchanged:** all the code, data, the explorer, the command line, the tests, and the tool's own
LLM calls (it calls the Anthropic API and LM Studio itself, whatever agent is driving it).

**Context files:** Hermes Agent reads `AGENTS.md` (and `CLAUDE.md`) as project context, so the existing guides
should work as they are. Start a Hermes session in the project folder so it picks up the top-level `AGENTS.md`;
the folder guides are one level more detailed.

**The MCP link:** add the server to Hermes (its `hermes mcp` commands or the MCP section of
`~/.hermes/config.yaml`; check `hermes mcp --help` for the exact form) with:

- command: `/Users/williamcraig/anaconda3/bin/python3`
- arguments: `-m defecttool mcp`
- environment: `PYTHONPATH=/Users/williamcraig/Desktop/Claude Papers Defect Tool`

The server tells the client how to use the tools (including the cost rule) in its `instructions`.

**Claude-specific pieces to know about (keep or remove):**

| Piece | Where |
|---|---|
| MCP entry for the Claude desktop chat | `~/Library/Application Support/Claude/claude_desktop_config.json` (`mcpServers.defects-explorer`; the original is backed up beside it as `.before-defects-mcp.bak`) |
| MCP entry for Claude Code | `~/.claude.json`, user scope (`claude mcp remove "defects-explorer" -s user` to remove) |
| Claude's preview config | `.claude/launch.json` (uses a bare `python3`, which may be the wrong Python) |
| `CLAUDE.md` files | One per folder, each just `@AGENTS.md` |

**Working preferences to carry over** (these were kept in Claude's memory, not in the project):

- Use Anaconda's Python; never `pip install` into Anaconda; never load a large LM Studio model next to another.
- This tool is separate from the WAAM Obsidian vault and never edits it.
- In the vault, the user writes their own analysis and summaries (it's for learning); an agent scaffolds and
  checks but doesn't write them, and adds no AI disclaimers or tags to notes.
- Before anything that calls Claude: show the estimate and ask.
- Ask questions when something is unclear rather than guessing.

---

## 9. Known issues and unfinished work

1. **Detection timing mislabels (found 8 Dec 2026, not fixed yet).** At least 41 detection facts are labelled
   `in_situ` or `between_layers` but happened during later mechanical tests (fatigue, tensile, fracture), heat
   treatment, or inspection of finished parts, or come from papers that aren't wire-arc at all. Effect: examples
   with an in-situ detection 450 → 415; crack examples really detected in-situ 32 → 13. Cause: the extraction prompt
   (`prompts/extract.md`, timing rules) has no option for "during a later test", and treats defects created by
   testing (about 56 fatigue-crack examples) as observed defects. Also, "no defect found" was sometimes recorded as
   `detected`. The proposed fix:
   - correct the prompt (`prompts/extract.md` and `localprompt.py`);
   - add a corrections file applied at ingest, so the saved replies stay untouched;
   - check the other ~550 in-process detections with the local model (free) or Haiku (~$1, ask first).
2. `prompts/extract.md` still says wire-arc only, while `scope.py` and ingest also keep wire-laser and EB papers.
3. About 12 newer tabs have no entry under "Pages" in `glossary.py`, so their menu links have no tooltip.
4. `.gitignore` gaps and no commits (section 6).
5. Only 587 of 2,639 examples are `verified`; many flags are wrong-page quotes or support hints, so read flagged
   evidence before relying on it.
6. Some papers in the database are welding studies rather than WAAM; they're useful for mechanisms but should be
   read as such.
7. A test of the MCP link's cost check on 8 Dec 2026 accidentally started one real Claude Haiku camera pass
   ($0.004, one paper, one verified camera added). The gap that allowed it (a cost rounding to $0.00) is fixed.
