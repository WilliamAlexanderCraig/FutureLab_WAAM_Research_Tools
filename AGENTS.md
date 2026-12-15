# Claude Papers Defect Tool: guide for LLMs editing this code

This is the top-level guide. Each folder has its own `AGENTS.md` one level more detailed (`defecttool/`,
`defecttool/static/`, `tests/`, `vocab/`, `prompts/`, `tools/`, `data/`). `CLAUDE.md` files only import these.
`PROJECT_OVERVIEW.md` is a one-document overview of the whole project (capabilities, layout, jobs, version
control, open issues), written for handing the project over. README.md is the user-facing manual (what each tab
does and how to use it). Where it and the code disagree, the code wins.

## What the project is for

A research evidence base on **detecting defects in wire-arc additive manufacturing (WAAM)**: which sensors detect
which defects, when (during the build, between layers, or after it), how well, and where nothing has been tried
yet. It informs which in-situ monitoring to use.

It gets there by reading thousands of research papers with LLMs and turning them into a SQLite database of
**defect examples**: one defect seen in one paper's own experiment, with its material, process, causes, how it
was detected (sensor, timing, result) and how it was mitigated. Every fact must carry a page number and a verbatim
quote, and code checks every quote against the paper's text. The rest of the tool is built around that core:
finding and getting more papers, extra reading passes for detail (equipment, cameras, microphones, accuracy,
datasets, cause and effect), checks on the LLMs' work, and pages to explore the results.

It is an experiment, standalone and local: a Flask web app on this Mac (http://127.0.0.1:5050) plus a command line.
Size at the time of writing: about 2,300 papers (1,790 extracted), 2,600 defect examples, 8,000 facts.

## Rules that always apply

- **Keep it separate from the Obsidian vault.** The user's WAAM vault (`~/Desktop/WAAM-Internship/`) is a
  different project. This tool never reads from or writes to it, and nothing here should start to.
- **Python:** run everything with `/Users/williamcraig/anaconda3/bin/python3` (3.11). The `python3` on the PATH
  may be the system 3.9, which can't run this code. **Never `pip install` into Anaconda.** The embedding model's
  packages (fastembed, onnxruntime, scipy) live only in `.venv-embed/` and run as a separate process.
- **API keys** live in `.env` (Anthropic, Brave, OpenAlex, publisher keys). Never print, echo, log or commit
  them; never put them in a URL, a cache file name or a test. `extract.load_dotenv()` reads them;
  `finders.set_env()` writes one.
- **LM Studio (local LLMs):** only one large model loaded at a time. The Mac has 64 GB, and loading a 29.5 GB model
  next to another once crashed it. `localllm.use_model()` unloads the others first; use it, never load models
  directly.
- **The web is a guest's place:** open-access copies only, never get around paywalls, bot checks or CAPTCHAs, and
  pace every request through `polite.wait(url)`. No personal details (name, email) in requests.
- **Claude API calls cost money.** Every action that calls Claude shows an estimate and asks first; keep it so.
  Through the MCP link this is `estimate_job` then `start_job` with `approved_cost_usd` (checked again).
  Tests never call the API or the network (fakes only).
- **Restarting the explorer kills running jobs** (they are threads in the server process). Check
  `curl -s 127.0.0.1:5050/jobs/active` before restarting.
- **Never silently drop LLM output.** Replies are saved to disk before anything is parsed; failing items are kept
  and marked `flagged` with the reason, not deleted.

## How it is broken down

```
PDF ─► page text ─► LLM draft (JSON) ─► quote check + support check ─► database ─► pages
 │                                                                         ▲
 └─ references ─► suggested pile ─► free copies / by hand ─► more PDFs ────┘
```

| Part | What it does | Main code |
|---|---|---|
| **Core pipeline** | PDF → text with `=== PAGE n ===` markers (OCR for scans) → extraction (Claude, Batch API or local LLM) → quote check → support hints → ingest | `pdftext`, `ocr`, `extract`, `batches`, `localllm`, `localprompt`, `drafts`, `verify`, `support`, `ingest`, `scope` |
| **Vocabulary** | Canonical names (defects, materials, processes, sensors) with aliases; groups for the matrix | `vocab/*.yaml`, `vocab.py`, `groups.py` |
| **Getting papers** | Parse reference lists; find DOIs and open-access PDFs; the suggested pile; web search (OpenAlex); inbox, Downloads and Zotero matching; publisher APIs; priority | `refs`, `pile`, `finders`, `publisher`, `priority`, `parallel`, `polite`, `authors` |
| **Cheap first reads** | Triage (worth extracting?) and relevance (is it a WAAM defect paper?) | `triage`, `relevance` |
| **Extra passes** | Separate reads of a paper for one kind of detail, each with its own table and replies folder | `equipment`, `vision` (cameras), `audio` (microphones), `accuracy`, `datasets`, `issues` |
| **Cause web** | Causes broken into cause → effect links; a full-paper cause reading and its support check; consequences; grouping by meaning | `causes`, `causal`, `causal_support`, `consequences`, `causegraph`, `embed_cluster` |
| **Second opinion** | Another model checks an extraction, or extracts blind and a judge settles disagreements | `crosscheck` |
| **Adjacent fields** | A separate store of web material from neighbouring fields, a research agent, a methods → defects graph, an Explore map | `adjacent`, `adjlocal`, `adjacent_fetch`, `adjgraph`, `explore` |
| **Similar passages** | Every paper chunked and embedded; highlight a sentence to find similar passages in other papers | `similar`, `embed_worker` |
| **Web app** | All pages, the background-job system, the single HTML template | `web.py`, `glossary.py`, `static/*.js` |
| **Command line** | The core pipeline, references, pile, OCR, serve | `__main__.py` |
| **MCP link** | Lets an AI app (the Claude desktop chat) use the explorer through tools: read-only queries on the database, similar passages, Clipboard saves, and jobs started through the running explorer with a cost check | `mcpserver.py` |
| **Housekeeping** | Backups | `backup` |

## Where to find things

| You want to change... | Look in |
|---|---|
| A page, a button, a route | `defecttool/web.py`: routes are in the first ~2,770 lines, then the `PAGE` template, one `{% elif tab == '...' %}` block per tab. Search for the tab name |
| A long-running action (the Jobs tab) | `web.py`: `JOB_ACTIONS`, `JOB_GROUPS`, `_run_job`, `start_job` (see `defecttool/AGENTS.md`, "Adding a background job") |
| A tooltip or Help text | `defecttool/glossary.py` |
| The interactive graphs | `defecttool/static/` (`causeweb.js`, `adjweb.js`, `adjexplore.js`) |
| Drag-and-drop patterns to reuse | the Drag and drop tab: `defecttool/static/dragdrop.js` (13 commented examples) |
| Interface building blocks, embedded PDFs and web pages with sentence highlights and links | the UI kit tab: `defecttool/static/uikit.js` |
| The Clipboard (quick links, auto tags) | `defecttool/clips.py`, `defecttool/static/clips.js` |
| Ways to chart the data (20 kinds, incl. Sankey, gap map, networks) | the Charts tab: `defecttool/chartdata.py` and `defecttool/static/charts.js` |
| What the extraction asks for | `prompts/extract.md` (instructions) and `extract.DRAFT_SCHEMA` (the JSON schema); keep them in step with `drafts.py` |
| Defect, sensor, material, process names | `vocab/*.yaml` |
| Database tables | `defecttool/schema.sql`; new columns go in `db.NEW_COLUMNS` |
| Which processes count as in scope | `defecttool/scope.py` |
| How a quote is matched to a page | `defecttool/verify.py` |
| Where a file on disk comes from | `data/AGENTS.md` |
| What an AI chat can do with the tool (MCP tools) | `defecttool/mcpserver.py` (`@tool` functions; jobs in `PAPER_JOBS` / `_plan`) |

## Running and checking

```bash
cd "/Users/williamcraig/Desktop/Claude Papers Defect Tool"
/Users/williamcraig/anaconda3/bin/python3 -m pytest -q tests          # about 420 tests, 50 s, no network
/Users/williamcraig/anaconda3/bin/python3 -m defecttool serve         # the explorer on port 5050
/Users/williamcraig/anaconda3/bin/python3 -m defecttool --help        # the command line
```

- To restart the explorer after a code change (only when no job is running):
  `lsof -ti tcp:5050 | xargs kill; /Users/williamcraig/anaconda3/bin/python3 -m defecttool serve` (in the
  background). Python changes need a restart; the template is in `web.py`, so it does too.
- Check UI changes in the browser, not only with tests: the template has no tests of its own beyond "the page
  renders".
- `.claude/launch.json` starts the server with a bare `python3`; if that fails, it's the wrong Python.
- Jobs and their full logs: the Jobs tab, `curl -s "127.0.0.1:5050/jobs/<id>?full=1"`, or `data/jobs/<id>.json`.

## Conventions

- **Slug:** a paper's id everywhere: lower-case `a-z`, `0-9` and hyphens, at most 80 characters, made by
  `pdftext.slug_for()`. Its files are `data/text/<slug>.txt`, `data/drafts/<slug>.json`,
  `data/<pass>/<slug>.json`, and so on.
- **Every claim an LLM makes carries `{page, quote}` evidence**, checked by `verify.check_quote()` (ignores case,
  punctuation, spacing and ligatures). Status is `verified` or `flagged`. A new pass that skips this check is
  incomplete.
- **Structured output:** Claude replies are constrained by a JSON schema (`output_config.format`); LM Studio by
  `response_format: json_schema`. Claude's schemas allow only 16 nullable fields, which is why some passes return
  numbers as a list of measurements.
- **Separate stores stay separate:** the adjacent-field tables are never mixed into the paper tables, the
  similar-passage index is its own SQLite file, and a second opinion never changes a draft or the examples.
- **Pages read the database read-only** (`web.db()` opens it with `mode=ro`). Writes happen in background jobs or
  in small POST routes with their own connection (`db.connect()`).
- **Text the user sees** (pages, logs, tooltips, docstrings) is plain, British English ("aluminium", "colour"),
  says what happens and what it costs, and avoids jargon. Comments explain *why*. Follow the style already there.
- **Models:** Claude Opus 5.5 (`claude-opus-5-5`) for full extraction; Claude Haiku 5.5 (`claude-haiku-5-5`) for
  the cheap passes; any model loaded in LM Studio as the free alternative. Embeddings: BAAI/bge-small-en-v1.5
  (384 dimensions), in `.venv-embed`, cached in `data/causes/model/`.

## Known loose ends

- `prompts/extract.md` still says wire-arc only, while `scope.py` and ingest now also keep wire-laser / EB
  processes (tagged `wire-beam`, and left out of analysis pages with the wire-laser / EB switch).
- About 12 newer tabs (Equipment, Cameras, Microphones, Accuracy, Datasets, Relevance, Cause web, Adjacent fields,
  Authors, Second opinion, Similar passages, Backup) have no entry under "Pages" in `glossary.py`, so their tab
  links have no tooltip.
- The git repository has no commits yet; nothing is under version control.
