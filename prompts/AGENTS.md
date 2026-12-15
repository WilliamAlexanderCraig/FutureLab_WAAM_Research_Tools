# prompts/: instructions given to the extraction models

| File | Used by | What it is |
|---|---|---|
| `extract.md` | `drafts.build_prompt()` → `extract.py`, `batches.py`, `crosscheck.py` (blind runs), and `python -m defecttool prompt <slug>` | The defect-extraction instructions: scope, what counts as a defect example, evidence rules, field rules, canonical names, output format. `{VOCAB}` is replaced with every canonical name from `vocab/*.yaml`, `{PDF_FILE}` with the paper's file. Sent as the cached system prompt. |
| `local_examples.md` | `localprompt.py` (local models only, unless `LMSTUDIO_GUIDE=0`) | Worked examples: excerpts of papers already in the database with their verified answers (an in-situ detection, a post-print detection with a cause and a tested fix, and a review whose right answer is no examples). **Generated** from the database the first time it's needed, or with `python -m defecttool local-examples`; it can be edited by hand, or deleted to have it rebuilt. |

The other passes (triage, equipment, cameras, microphones, accuracy, datasets, relevance, cause web, second
opinion, adjacent fields) keep their instructions in Python, in each module's `build_prompt()` or a `*_SYSTEM`
constant, next to their JSON schemas.

## Editing extract.md

- **It must agree with the schema and the checks.** The JSON the model writes is constrained by
  `extract.DRAFT_SCHEMA` and checked by `drafts.structure_errors()`, `verify.py` and `support.py`. A new field or a
  new allowed value means changing all four (and `ingest.py` and `schema.sql` to store it).
- **The evidence rules are enforced by code**: page numbers are the PDF's page order from the `=== PAGE n ===`
  markers; quotes must be verbatim (the checker forgives case, punctuation, spacing and ligatures, nothing else).
  Don't loosen them in the text without changing `verify.py`.
- **Changing it changes every later extraction**, and the prompt cache starts again. Earlier drafts aren't redone;
  a paper is re-extracted only when asked, and its old draft is archived (`data/drafts/archive/`).
- Its scope section says wire-arc only, while `scope.py` now also keeps wire-laser / EB processes (tagged). Align
  the two only if the user asks.
