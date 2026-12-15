# tests/: the test suite

About 420 tests in 46 files, one file per module or feature (`test_<module>.py`). They run in about 30 seconds,
offline, and cost nothing:

```bash
cd "/Users/williamcraig/Desktop/Claude Papers Defect Tool"
/Users/williamcraig/anaconda3/bin/python3 -m pytest -q tests                    # all
/Users/williamcraig/anaconda3/bin/python3 -m pytest -q tests/test_similar.py    # one file
/Users/williamcraig/anaconda3/bin/python3 -m unittest discover -s tests -t .    # without pytest
```

Run the whole suite after any change; everything should pass. The tests are written with `unittest`, with pytest
only as the runner.

## Rules the tests keep (keep them in new tests)

- **No network, no API, no LM Studio, no embedding model.** `tests/__init__.py` makes `parallel.online()` always
  say yes. Anything that would reach out is replaced: `mock.patch.object(module, "function", ...)` on the
  module-level call (e.g. `refs.openalex_lookup`, `finders._get_text`, `vision._claude_reply`,
  `crosscheck.ask`, `adjacent.lookup`), or a fake class:
  - `FakeLLM` (`test_adjlocal.py`): a local model's replies;
  - `FakeBatches` (`test_extract_parallel.py`): the Batches API;
  - `FakeWorker` (`test_similar.py`), `FakeEmbedder` (`test_explore.py`): the embedding model, as bags of words;
  - `FakeZotero` (`test_zotero.py`): a Zotero library;
  - a fake LM Studio in `test_crosscheck.py` that tracks the loaded model and its context.
- **Never write to the real `data/` or `.env`.** Point module-level paths at a temporary folder first:
  `mock.patch.object(adj, "SETTINGS_FILE", tmp / "settings.json")`, likewise `TEXT_DIR`, `PILE_DIR`,
  `EXAMPLES_FILE`, `finders.DOTENV`, `finders.TEXT_CACHE`, and so on. Check what a function writes before testing
  it.
- **A database for a test** is usually `sqlite3.connect(":memory:")` with `row_factory = sqlite3.Row` and
  `db.init(con, Vocab.load())` (the full schema plus the real vocabulary). Use `check_same_thread=False` when the
  code runs threads. Some tests build only the tables they need.
- **Starting a job through the web routes:** use `web.app.test_client()` and patch `web.threading.Thread` (so no
  job really runs), `web._save_job` (so nothing lands in `data/jobs/`) and, where it matters, `web.JOBS`. Remove
  any job you created from `web.JOBS` afterwards.
- **Page tests that need the real database** are marked
  `@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")` and only read it (pages open it read-only).
  They check that pages render and show key text.

## What's covered where

| Area | Files |
|---|---|
| Quote check, support hints, drafts | `test_verify.py`, `test_support.py` |
| Extraction (parallel, batches, local limits, local prompt) | `test_extract_parallel.py`, `test_local_limit.py`, `test_localprompt.py` |
| OCR, scope, groups | `test_ocr.py`, `test_scope.py`, `test_groups.py` |
| References, pile, finding PDFs | `test_refs.py`, `test_pile.py`, `test_fetch.py`, `test_finders.py`, `test_browser_batch.py`, `test_inbox_dupes.py`, `test_zotero.py`, `test_publisher.py`, `test_priority.py`, `test_parallel.py` |
| Triage, relevance, authors, backup | `test_triage.py`, `test_relevance.py`, `test_authors.py`, `test_backup.py` |
| Extra passes | `test_equipment.py`, `test_vision.py`, `test_audio.py`, `test_accuracy.py`, `test_datasets.py`, `test_issues.py` |
| Cause web | `test_causes.py`, `test_causal.py`, `test_causal_support.py`, `test_consequences.py`, `test_causegraph.py` |
| Second opinion | `test_crosscheck.py` (comparing answers, scoring, parallel runs, context budget, model reloads) |
| Adjacent fields | `test_adjacent.py` (incl. the scheduler and the on/off switch), `test_adjlocal.py`, `test_adjacent_fetch.py`, `test_adjgraph.py`, `test_explore.py` |
| Similar passages | `test_similar.py` |
| Drag and drop tab (its data and page) | `test_dragdrop.py` |
| UI kit tab (its data, page and `/pdfof`) | `test_uikit.py` |
| Web pages inside the explorer: framing rules, script-free snapshots | `test_snapshot.py` |
| Charts tab (its data shapes and page) | `test_chartdata.py` |
| Clipboard (saving, reading pages, auto tagging with Claude faked) | `test_clips.py` |
| The MCP link: protocol, read-only tools, the cost check on jobs (explorer and costs faked) | `test_mcpserver.py` |

There are no tests for the JavaScript in `defecttool/static/` or for the template's own scripts; check those in a
browser.
