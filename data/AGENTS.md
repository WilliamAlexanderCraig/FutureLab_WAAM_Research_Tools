# data/: everything the tool stores

All state lives here: the SQLite database, the papers, and one folder per kind of LLM reply. About 35 GB, mostly
PDFs. Paths are built from `defecttool.DATA` and the `*_DIR` constants in each module; search for a folder's name
to find its writer.

## Before you touch anything here

- **LLM replies cost money to make again.** The JSON files in the reply folders are the source the database tables
  are loaded from (`ingest`), so they are the record of what each model said. Never delete or rewrite them in bulk;
  re-run `ingest` instead of editing tables by hand.
- **`defects.db` is the live database**, open in WAL mode while the explorer runs (`defects.db-wal`, `-shm` beside
  it). Don't copy it with `cp` while jobs write; use the Backup page (SQLite's own backup). Never delete the WAL
  files while it's open.
- **What counts as done is recorded in the database** (`papers.<pass>_on`, `papers.extracted`, the pile's status),
  while the replies here are what `ingest()` loads. Deleting a reply leaves the table rows but loses the source;
  clearing a `*_on` column makes the pass read that paper again (and pay again).
- **Tests must never write here** (see `tests/AGENTS.md`).

## The database

| File | What it is |
|---|---|
| `defects.db` (the `clips` table) | The Clipboard's saved links and their tags live in the main database but in a table of their own, never counted elsewhere. |
| `defects.db` | The paper database (`defecttool/schema.sql`): papers, examples, facts, evidence, terms, references, the pile, every pass's table, the cause web, adjacent fields, second opinions. About 80 MB. |
| `similar/index.db` | A separate SQLite file: every paper's passages and their float16 vectors for Similar passages (~245,000 passages, ~420 MB). Rebuilt from `text/` by the *Embed* job; deleting it only means embedding again (about 1.5 h, free). |
| `defects.sqlite` | Empty and unused (nothing in the code opens it). |

## Papers and their text

| Folder | Holds | Written by | Can it be rebuilt? |
|---|---|---|---|
| `pdfs/` | Each paper's PDF (~15 GB) | `refs.add_pdf` (every route that adds a paper), `python -m defecttool add` | No: the originals |
| `text/` | `<slug>.txt` page-marked text (the evidence every quote is checked against); `<slug>.ocr.json` lists pages read by OCR | `pdftext.extract`, `ocr` | From the PDFs, but quotes are checked against the current text, so don't regenerate casually |
| `refs/<paper slug>/` | Open-access PDFs of a paper's references | `refs.download` | Yes, by downloading again |
| `pile/` | PDFs downloaded for suggested papers, before they're added (~15 GB) | `pile.fetch`, `finders.attach`, `publisher` | Partly (free copies only) |
| `inbox/` | PDFs dropped in by the user; `inbox/done/` the originals once copied in | the user, `finders.match_inbox` | No |

## LLM output, one file per paper

Each folder has `<slug>.json` (the reply, with `_meta`: model, date, cost), loaded into its table by that module's
`ingest()`; a reply that wasn't valid JSON is kept as `<slug>.reply.txt`.

| Folder | Module | Table(s) |
|---|---|---|
| `drafts/` | `extract`, `batches` (or by hand) | `examples`, `facts`, `evidence` (via `ingest.py`) |
| `drafts/archive/` | `extract._archive_previous` | earlier drafts of re-extracted papers, timestamped |
| `support/` | judge verdicts `<slug>.json`, review sheets `<slug>.sheet.md` | `facts.support` |
| `reports/` | `<slug>.md` quote-check report per paper; raw replies `<slug>.claude-reply.json` / `.lmstudio-reply.json`; `.lmstudio-cutoff.txt` marks a paper whose local reply ran out of room | none |
| `equipment/` | `equipment` | `equipment` |
| `vision/` | `vision` | `vision_cameras` |
| `vision-before-issues-2026-12-01/` | none (a copy kept before the issues field was added) | none |
| `audio/` | `audio` | `audio_sensors` |
| `accuracy/` | `accuracy` | `accuracy_results` |
| `datasets/` | `datasets` | `dataset_entries` |
| `relevance/` | `relevance` | `relevance` |
| `causal/` | `causal`; `support.jsonl` holds `causal_support`'s verdicts | `causal_relations`, `relation_links` |
| `consequences/` | `consequences` | `consequence_items` |
| `crosscheck/` | `crosscheck` (second opinions) | `crosschecks` |

## Other folders

| Folder / file | What it is | Rebuildable? |
|---|---|---|
| `causes/` | Cause web: `replies.jsonl` (every cause-splitting reply, reused for free), `nodes.json` / `tree.json` and `nodes-defects.json` / `tree-defects.json` (the merge trees), `group_names.json`, `embeddings.npz` (vectors by label), `model/` (the bge-small-en-v1.5 model files, shared by every embedding feature) | Trees and embeddings yes (*Rebuild groups*); `replies.jsonl` and `group_names.json` cost money |
| `adjacent/` | `settings.json` (research agent: on/off, budget, model, direction), `brave_usage.json` (Brave queries a month), `files/` (downloaded copies of adjacent items, ~3.5 GB), `graph/` (the methods and defects trees and group names), `explore/vectors.npz`, `snapshots/<item id>.html` (script-free copies of web pages for the UI kit's web page example, `snapshot.py`) | `files/`, trees and vectors yes; settings no |
| `batches/` | `<batch id>.json` record of each Batch API submission | No (needed to collect results) |
| `jobs/` | `<job id>.json` record and log of every background job (the Jobs tab) | No, but only history |
| `cache/` | Answers from OpenAlex, Crossref, Semantic Scholar and others, by a hash of the URL (~36,000 files); `inbox_text.json`; the compiled OCR renderer | Yes: delete a file to refetch it |
| `backups.json` | The list of backups made from the Backup page | |
| `serve.log` | The explorer's output when the MCP link's `start_explorer` starts it (appended to) | |

## Backups

`defecttool/backup.py` copies the database (SQLite snapshot) plus every folder in `CORE_DIRS`, minus
`CORE_EXCLUDE` (`causes/model/`, `adjacent/files/`). Optional sections add `pdfs/`, pending `pile/` PDFs, `refs/`,
`adjacent/files/` and `similar/index.db` (also a snapshot). Never copied: `cache/`, `inbox/done/`, `.env`. **A new
folder of replies here must be added to `CORE_DIRS`**, or backups will miss it.

## Known gaps

- **`.gitignore` covers only some large folders.** `similar/` (~420 MB) and `adjacent/files/` (~3.5 GB) aren't
  ignored.
