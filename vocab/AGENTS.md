# vocab/: the controlled vocabulary and grouping fixes

Hand-edited YAML that decides how things are named and grouped. The code reads these files; nothing here is code.
The user edits them too, so keep their comments and layout, and change only what you were asked to.

| File | Format | Read by | What it decides |
|---|---|---|---|
| `defect_types.yaml` | `Canonical Name: [alias, alias, ...]` | `vocab.py` → `terms` / `term_aliases` | Defect names. Every draft's defect is mapped to one of these. |
| `materials.yaml` | `Family: [alias, ...]` | `vocab.py` | Material **families** (Mild Steel, Aluminium Alloys, ...). The exact grade goes in `examples.material_detail`, not here. The Cause web's material filter uses these families. |
| `processes.yaml` | `Process: [alias, ...]` | `vocab.py` | Deposition processes (GMAW, CMT, PAW, GTAW). Which processes are in scope is decided by `defecttool/scope.py`, not here. |
| `sensors.yaml` | `Name: {category: ..., aliases: [...]}` | `vocab.py` | Sensors and inspection methods, each with a category (`electrical`, `acoustic`, `optical`, `thermal`, `spectral`, `geometry`, `visual`, `ndt`, `destructive`, ...). |
| `groups.yaml` | `defect:` and `sensor:` sections of `Group: [names]`, plus `sensor_categories` | `groups.py` | The Defect × sensor matrix's foldable groups and the Examples filters. Also which papers the camera pass (Vision group) and microphone pass (Acoustic group) read, so moving a sensor between groups changes those passes. |
| `causes.yaml` | `together: [[names]]`, `apart: [[names]]` | `causegraph.py` | Fixes to the Cause web's grouping by meaning: names always in one group, names never in one group. The page's merge / split buttons write it. |
| `adjacent_graph.yaml` (not there until first used) | as `causes.yaml`, per kind | `adjgraph.py` | The same fixes for the Adjacent fields graph. |

## How the vocabulary reaches the database

On every start, `db.init()` loads these files into `terms` and `term_aliases` (aliases stored lower-case, matched
after `vocab.key()`: lower-case, spaces and hyphens collapsed). During ingest, a name not found becomes a
**provisional** term (`terms.provisional = 1`) and flags its example. The matrix page lists names not in any group;
`python -m defecttool summary` lists provisional terms. The usual fix is to add the new wording here as an alias of
an existing term, or as a new term.

## Things to know before editing

- **Adding a term or alias is safe.** It takes effect on the next start, and on examples the next time their paper is
  ingested (`python -m defecttool ingest --all` re-checks every draft without calling an LLM).
- **Renaming or removing a term doesn't delete the old one from the database:** `init` only inserts and updates. The
  old name stays in `terms`, and existing examples keep pointing at it until their papers are ingested again. Turn
  the old name into an alias of the new one rather than dropping it.
- **Aliases must be unique across terms of one kind**, or matching becomes ambiguous.
- `groups.yaml` names must match canonical names exactly (or provisional names, which can be grouped before they're
  made canonical).
- After editing `causes.yaml` or `adjacent_graph.yaml` by hand, press *Rebuild groups* on that page (it runs the
  embedding step again).
- The extraction prompt lists the vocabulary (`drafts.build_prompt`), so new terms also change what the models are
  told to use.
