# Claude Papers Defect Tool

An experiment in automatically turning WAAM research papers into a searchable database of defect examples:
which defect, in which material, caused by what, and **which sensor detected it, and when**. The aim is an
evidence base for choosing in-situ monitoring: which sensors detect which defects, how well, and where nothing
has been tried yet.

This project is standalone. It keeps its own copies of the PDFs and never reads from or writes to any other folder.

Deploying it for a team? See [`DEPLOY.md`](DEPLOY.md) for the Docker + Cloudflare Tunnel setup.

Editing the code? Start with `AGENTS.md` (also read through `CLAUDE.md`), and each folder's own `AGENTS.md`.

## How it works

```
PDF ──► page text ──► draft JSON (Claude) ──► claim checker ──► database ──► search
```

1. **Page text:** `add` copies a PDF into `data/pdfs/` and writes its text, with `=== PAGE n ===` markers, to `data/text/`.
2. **Draft:** Claude reads the text and writes `data/drafts/<slug>.json`, following `prompts/extract.md`.
   Every fact must carry a page number and a verbatim quote of 6–30 words.
3. **Claim checker:** each quote is matched against its cited page, ignoring case, punctuation, spacing and
   ligatures. Every example ends up **verified** (all quotes found on the cited page, all names in the
   vocabulary) or **flagged**, with the reasons in `data/reports/<slug>.md`.
4. **Support check:** does each quote actually *back up* its claim? Two layers:
   - **Hints** (automatic): a number in the claim that's missing from the quote; a "detected" claim whose
     quote mentions neither the defect nor a result; a "missed" claim with no failure wording.
   - **Judge verdicts** in `data/support/<slug>.json`: `supported`, `partial` or `unsupported`, with a reason.
     `support-sheet` writes a review sheet (claim, quote, surrounding text, hints) for the judge.
   An `unsupported` fact flags its example and is left out of the "detected by" columns. Facts with
   hints but no verdict count as `suspect` and also flag. `partial` is recorded but doesn't flag.
5. **Database:** `data/defects.db` (SQLite). Flagged examples are stored too, so you can filter them in or out.
6. **Search:** `search` filters by defect, material, process, sensor, sensor category, detection timing and origin.

## Scanned PDFs (OCR)

Some PDFs are scans: pictures of pages with no text layer, so there's nothing to read or quote. When a PDF's text is
extracted, any page with almost no text is drawn by macOS's own PDF engine (`tools/render_pages.swift`, compiled
once into `data/cache/render_pages`) and read with Tesseract (`brew install tesseract`). Both run on this Mac, free,
and independent of Claude, so the quote check still checks Claude against the paper. The paper page then says which
pages were read by OCR ("expect the odd misread word").

A paper whose text is still too thin (under 1,500 characters) is marked **no readable text**; extraction won't send
it (an empty paper would only get an empty "no defects" answer, at a cost). Re-read an existing paper with
*Read scanned pages (OCR)* on its page, or `python -m defecttool ocr SLUG` / `ocr --scanned` for all of them.
OCR'd reference lists often lose their superscript numbers; they're then split on blank lines instead.

## The explorer's layout

The menu, left to right:
- **What's in the database:** *Examples*, *Defect × sensor*, then the extra passes (*Equipment*, *Cameras*,
  *Microphones*, *Accuracy*, *Datasets*), *Relevance*, the *Cause web*, *Authors*, *Papers* and the *Citation graph*.
- **Checking and exploring:** *Second opinion* (another model checks the extractions), *Similar passages*
  (highlight a sentence, find the same idea in other papers) and *Adjacent fields* (material from neighbouring
  fields, kept apart from the database).
- **Experiments:** *Drag and drop*, a playground of 13 drag-and-drop examples (reorder, sort into groups, a
  board, draw links, free placement, files from Finder, to and from other apps, a bin with undo, a range on a
  chart, resizable panels) on real names and papers. Nothing there is saved. *UI kit*: a gallery of about 40
  interface building blocks (navigation, tables, charts, inputs, filters, dialogs, toasts), plus embedded content:
  a paper's PDF with its evidence quote highlighted, your own highlights and links that reopen the PDF at a
  sentence, and web pages shown live and as a saved copy whose sentences can be highlighted and linked. *Charts*:
  20 ways to show the database's numbers, by the question they answer (ranked bars, dumbbell, evidence-and-gap
  map, UpSet, beeswarm, stream and small multiples, bump chart, treemap and sunburst, waffle, three Sankey and
  alluvial flows, a force-directed web, adjacency matrix, arc diagram, chord and bundled edges), each with a
  table view, and links to the sources the ideas came from.
- **Work:** *Clipboard* (paste a link you'll sort out later; *Auto tag* adds vocabulary names the page mentions, free,
  and a few topic tags from Claude with a line on why it might matter), *Add papers* and *Jobs* (every background job, running or finished, with its full log). *Backup* and
  *Help* sit top right.

**Add papers** grows the database, as five numbered steps on one page, each showing what's waiting and one button:
1. *Find* papers you don't have (your papers' reference lists, or web search);
2. get *free copies* (legal open-access PDFs);
3. get the rest *by hand* (library, Google Scholar) and drop the PDFs in;
4. *add* them to the database;
5. *extract* their defect details.

The number on the Add papers tab counts what's waiting (unchecked suggestions + PDFs ready to add + papers to
extract). The detailed pages (the list of suggestions, the drop box, web search) open from the steps and show a step bar.

## Authors and universities

The *Authors* tab shows where the papers come from: each paper's authors and their institutions, from OpenAlex
(free, by DOI; `defecttool/authors.py`, tables `authors`, `institutions`, `paper_authors`,
`paper_author_institutions`).

- **Rankings:** universities (or research institutes, companies, government bodies, or all institutions) by number of
  papers, and the top authors by number of papers, with each author's usual institution and how often they're first
  author. Filter by country, by year, or to papers that have defect examples; *Show everyone* lifts the top-40 limit.
- **Counting:** a paper counts once per institution however many of its authors are there; an author listed at two
  institutions counts for both. OpenAlex's author ids merge name variants (S. Williams = Stewart Williams).
- **Detail pages:** click a university for its papers and authors, or an author for their papers and affiliations
  (with ORCID and OpenAlex links).
- New papers get their authors when they're added; *Look up authors for N papers* fills in any missing. The 6 papers
  without a DOI can't be looked up.

## Backups

*Backup* (top right) copies the database and papers to a folder you choose: type a path or press *Choose
folder…* for the Mac's folder picker (remembered as `BACKUP_DIR` in `.env`). Each backup is a new folder
`WAAM-defects-backup-<date-time>` (or one .zip) inside it, so older backups are never overwritten.

- Always included: the database (copied with SQLite's backup, so it's consistent even while jobs run), drafts,
  quote checks, every pass's replies (equipment, cameras, microphones, accuracy, datasets, relevance), the cause
  web's replies and groups, second opinions, adjacent-field settings and graphs, paper text (including OCR),
  reports, batch and job records, `vocab/`, `prompts/` (about 340 MB with the database).
- Tick to include: paper PDFs (~15 GB), downloaded PDFs not added yet, reference PDFs, adjacent-field copies
  (~3.5 GB), the similar-passage index (~420 MB, copied with SQLite's backup; it can also be rebuilt, free).
- Never included: `data/cache` (rebuilt when needed), `data/inbox/done` (originals already copied in),
  `data/causes/model` (the embedding model, downloaded again when needed) and `.env` (your API keys).
- It checks the free space first; while running, the copy is named `.partial`, so a stopped backup can't be
  mistaken for a whole one. Recent backups are listed on the page (`data/backups.json`).
- To restore: copy the backup's `data/`, `vocab/` and `prompts/` into the tool folder, then restart the explorer.

## Quick check before extraction (triage)

Full defect extraction with Opus is the expensive step, and about a third of papers turn out to have nothing to
extract (reviews, simulations, laser or powder processes, experiments with no defects). The quick check
(`defecttool/triage.py`) has a cheap model read each paper first and answer yes / unsure / no: did the authors
observe defects in parts they made themselves with a wire-arc process? Only yes and unsure go on to the full
extraction (Add papers, step 5: *Quick-check* then *Extract the N worth extracting*). The no's are listed with the
reason, and each can still be extracted by hand. The instructions lean towards unsure, because a paper wrongly
skipped loses its examples while one wrongly sent costs a few cents.

- **Model:** Claude Haiku 5.5 (`TRIAGE_MODEL` in `.env` to change), about 0.2 cents a paper; or the local LLM, free.
- **Tested** against the 109 papers already extracted by Opus or by hand: it passed on all 69 papers that had defect
  examples (none lost) and skipped 29 of the 40 that had none, i.e. 27% fewer full extractions, for $0.24.
- **Stored** in `papers.triage` / `triage_by` / `triage_on` / `triage_note` (reason, defects seen, process, quote);
  shown on the Papers list ("check: …") and on each paper's page. Nothing else is changed.
- Rate limits: a busy account's per-minute token limit is waited out and the call retried (the equipment pass too).

## Equipment pass

A separate read of each paper (`defecttool/equipment.py`) lists the equipment the authors used, with the make and
model where the paper gives them: power sources, torches and feeders, robots, process sensors and cameras, data
acquisition, scanners, NDT, microscopes, test machines, machining and software. It doesn't touch the defect
extraction: replies go to `data/equipment/<slug>.json`, results to the `equipment` table, and `papers.equipment_by`
/ `equipment_on` record which papers have been read.

- **Model:** Claude Haiku 5.5 by default (`EQUIPMENT_MODEL` in `.env` to change), about $0.003 a paper live, half
  that as a batch; or the local LLM. On the trial papers it found e.g. Cavitar C300, Phantom VEO 410L, Shure SM57,
  LEM HTA 600S, Fronius TPS CMT 4000 Advanced.
- **Checks:** every item needs a quote found on its page, and its make and model must be printed in the paper (a
  model number is exactly what a model could invent); failing items are kept but flagged, with the reason.
- **Types:** the model files each item under one of ~50 standard types (`equipment.TYPES`: welding power source,
  welding camera, high-speed camera, microphone, laser line scanner, X-ray CT scanner, tensile testing machine,
  ...), which also decides its kind, so differently worded descriptions of the same thing meet; its own
  description is kept as "described as".
- **Views:** *By kind* (kinds, then make and model), *By type* (each standard type with every make and model under
  it), and *List* (one table, sorted by clicking Kind, Type, Make, Model or Papers; click again to reverse).
- **Where:** the *Equipment* tab groups everything by kind, then make and model, with the papers and quotes behind
  each; filter by kind, search, model number only, checked only. Each paper's page lists its equipment and has a
  *read it now* / *read again* link. Equipment batches are collected with *Collect batch results* like defect ones.

## Camera pass (in-situ vision)

A separate read (`defecttool/vision.py`) of the papers that detect defects in situ with a camera (at least one
in-situ detection by a sensor in the Vision group; thermal cameras are left out) describes each camera so set-ups
can be compared: make and model, camera type, CCD or CMOS, mono or colour, resolution, frame rate, mounting (on the
tool head, fixed, other), distance and what it's measured to, position and viewing angle, lens and focal length,
filters, lighting (passive arc light or active laser / LED), exposure and triggering, field of view and mm per
pixel, what the images show, how they were analysed (image processing or machine learning, the method, closed-loop
control or monitoring), the dataset (images and classes) and the defects detected. Replies go to
`data/vision/<slug>.json`, results to the `vision_cameras` table, and `papers.vision_by` / `vision_on` record which
papers have been read.

- **Model:** Claude Haiku 5.5 by default (`VISION_MODEL` in `.env`), about half a cent a paper; Opus 5.5 (about
  8 cents a paper) or the local LLM can be picked on the page.
- **Checks:** every camera needs quotes found in the paper, its make and model must be printed there, and every
  number "as printed" (resolution, frame rate, distance, angle, exposure, focal length, dataset size) must be printed
  in the paper, with the number given for comparison matching it or being a unit conversion of it (0.25 in ->
  6.35 mm, 150 µs -> 0.15 ms). Failing cameras are kept but flagged, with the reasons.
- **Numbers as a list:** the API allows only 16 nullable fields in a structured reply, so the model gives every
  number in one `measurements` list (quantity, value as printed, number) and leaves out what the paper doesn't say.
- **Where:** the *Cameras* tab: a summary (median and range of resolution, frame rate, distance, angle and exposure;
  counts of mounting, position, camera type, lighting, analysis and use), filters, a table sortable by year,
  resolution, frame rate, distance, angle and exposure, with the quotes behind each camera, and *Download as CSV*.
  Each paper's page has a *read it now* / *read again* link.

## Microphone pass (acoustic sensing)

A separate read (`defecttool/audio.py`) of the papers with a detection by a sensor in the Acoustic group (in situ
or after the build) describes each microphone, contact acoustic emission (AE) sensor and accelerometer: make and
model, sensor type (condenser, dynamic, electret/MEMS, optical, contact AE, accelerometer), polar pattern, in situ
or post-process, frequency range, sample rate, bit depth, sensitivity, placement (on the tool head, fixed in the
cell, on the part, on the table or fixture), position and angle, distance and what it's measured to, coupling,
the acquisition chain (DAQ, amplifier and gain, filtering, synchronisation), noise handling, other signals analysed
with it, how the signal was analysed (time, FFT, spectrogram, wavelet, MFCC, AE hits; the method; monitoring or
control), the dataset, the frequency bands found useful, the defects, and the issues the authors report.
Replies go to `data/audio/<slug>.json`, results to the `audio_sensors` table, and `papers.audio_by` / `audio_on`
record which papers have been read.

- **Model:** the same as the camera pass (Haiku 5.5 by default, Opus 5.5 or the local LLM on the page).
- **Checks:** as the camera pass. Quotes, make and model must be in the paper; every number "as printed"
  (frequency range, sample rate, distance, angle, sensitivity, gain, dataset size) and every useful band must be
  printed in the paper, and the number given for comparison must equal a printed one after a unit change (kHz or
  MHz -> Hz, cm or m or inches -> mm, V/Pa -> mV/Pa).
- **More papers:** the page also lists non-review papers that mention microphones or acoustic emission at least
  five times but have no acoustic detection in the database yet (often not extracted yet), to read on request.
- **Where:** the *Microphones* tab: a summary (median and range of the frequency range, sample rate, distance,
  angle and sensitivity; counts of sensor type, placement, in situ or after, position, analysis and use; every
  issue reported), filters, a sortable table with the quotes behind each sensor, and *Download as CSV*. Each
  paper's page has a *read it now* / *read again* link.

### Reported issues (cameras and microphones)

Both passes also list the problems the authors report with their sensor (`issues`). `defecttool/issues.py` puts
each issue in one of eight categories per kind (cameras: arc light and glare; spatter, fumes and smoke; lighting
and reflections; viewing angle, occlusion and placement; camera hardware limits; only the surface is visible; data,
labelling and generalisation; processing speed and calibration. Microphones: ambient and machine noise; process
noise masking the signal; distance, placement and mounting; sensor and acquisition limits; weak or ambiguous
defect signatures; variation between parts, materials and set-ups; data, labelling and analysis methods;
synchronisation and data handling), or Other. Claude Haiku does the sorting, 120 issues a request; the result is
kept in `issue_categories`, keyed by the issue's text, so each issue is sorted once. New issues are sorted when a
camera or microphone run finishes, or with *Group them now* on the tab. Each tab shows the categories as a table
(issues, papers, share, and the issues themselves) and a pie, with a fixed colour per category.

## Dataset pass (training data of machine-learning papers)

`defecttool/datasets.py` reads the papers (not reviews) that use machine-learning words (neural network, deep
learning, CNN, YOLO, SVM, ...) at least five times, and data papers with "dataset", "database" or "benchmark" in
the title. For each dataset trained or tested on, or published by the paper: name, origin (own data or others'
public data), kind, size, availability (public link / on request / not shared / not stated), host, the links to the
data and to the authors' code, and the data availability statement. The whole text goes to the model, reference
list included, because a data statement often only cites a reference number and the DOI is in the reference.
Checks: quotes found, every link printed in the paper (compared with spaces removed and characters normalised, as
PDFs break links over lines and print ligatures), size numbers printed, "public link" needs a link; then each link
is opened once (polite GET): works / broken / unknown. Replies go to `data/datasets/`, results to
`dataset_entries`. The *Datasets* tab shows how papers share their data (pie), hosts, kinds and link checks, a table
with public datasets first, filters and *Download as CSV*.

## Accuracy pass (reported performance of detection methods)

A separate read (`defecttool/accuracy.py`) of the papers with a detection example (purpose detection) whose text
uses accuracy-type words (accuracy, precision, recall, F1, AUC, mAP, IoU, sensitivity, specificity, detection
rate) at least three times. The model is given the paper's detection examples as a numbered list (D1, D2, ...) and
lists each figure the authors report for their own methods: the method and model, proposed / only method /
baseline, the task and the class the figure is for, what it was evaluated on (held-out test set,
cross-validation, validation set, new builds, training set), the dataset, every metric (name, value as printed,
value as a percentage) and the caveats the authors state. Each result is tied to its detection example
(`fact_key`), so it shows the defect, sensor and timing. Figures quoted from other work and public benchmark
results are left out. Replies go to `data/accuracy/<slug>.json`, results to the `accuracy_results` table, and
`papers.accuracy_by` / `accuracy_on` record which papers have been read.

- **Model:** as the camera pass (Haiku 5.5 by default, Opus 5.5 or the local LLM on the page).
- **Checks:** quotes must be found in the paper; every figure's number must be printed there, and its value must
  equal it (0.79 and 79% are the same); percentages must be between 0 and 100.
- **Where:** the *Accuracy* tab: a summary of the proposed methods (median and range of accuracy and median F1
  by sensor group, accuracy by when the detection happens, counts of evaluation type, figures given and role,
  and every caveat), filters (sensor group, when, role, evaluation, no baselines, checked only), a table sortable
  by year, accuracy, precision, recall and F1, with the quotes behind each result, and *Download as CSV*. Each
  paper's page has a *read it now* / *read again* link.

## Relevance pass (which papers are WAAM defect papers)

`defecttool/relevance.py` has a cheap model (Claude Haiku 5.5 by default, or the local LLM) read the start of each
paper (title, abstract, introduction) and its conclusions, and answer: which process it is about (WAAM, arc welding,
wire-laser / EB AM, other metal AM, other), how central defects are (the main subject, only mentioned, none), and
what kind of paper it is (own experiments, review, modelling only, other), with a reason and quotes checked against
the paper. The level is worked out from those answers, so the rule can change without reading the papers again:
**WAAM defect paper** (WAAM, defects the main subject), **related**, or **not relevant**. Replies go to
`data/relevance/`, results to the `relevance` table. The *Relevance* tab shows the split at a glance and as papers
were added, with filters and *Download as CSV*. The cause-and-effect passes read only the WAAM defect papers.

## Cause web (what causes defects, and what defects cause)

The *Cause web* tab draws cause → defect → consequence as a network, built in steps:
1. **Splitting causes** (`causes.py`): every cause the extraction found is broken by Claude Haiku into short,
   typed links ending at the defect, e.g. *welding current (high) → arc pressure (high) → Keyhole*. The direction
   (high / low / present) sits on the link, so "high heat input" and "low heat input" stay one node. Each node is
   marked *grounded* when its words are in the cause or its quotes. Replies are kept in `data/causes/replies.jsonl`
   and reused for free.
2. **Reading whole papers** (`causal.py`): the WAAM defect papers are read for every cause-and-effect relation they
   state, each with its basis (own results, or cited / general) and quotes. `causal_support.py` then has Claude
   Haiku check each relation against the text around its quotes (supported / partly / unsupported); unsupported
   links are left out unless you ask for them.
3. **Consequences** (`consequences.py`): what the defects result in (fatigue, strength, ductility, ...), with the
   size of the effect when given, including "no clear effect" results.
4. **Grouping by meaning** (`causegraph.py`): node names are embedded with a small local model
   (BAAI/bge-small-en-v1.5, in `.venv-embed`) and put in a merge tree; the slider on the page cuts it into groups,
   which Claude Haiku names. Merge and split buttons record fixes in `vocab/causes.yaml`.

Two views: *Causes → defects* and *Defect → defect* (one defect leading to another, directly or through a
mechanism), with filters for material, relevance and evidence. Click a link for the papers and quotes behind it.

## Second opinion (another model checks the extractions)

`defecttool/crosscheck.py` has a second model look again at papers already extracted, in one of two ways:
- **Check:** it reads the paper with the first model's examples, and for every fact says confirmed, partly right,
  wrong or not found, quoting the paper; it also says whether each defect was really observed, and lists defects
  the first model missed.
- **Blind:** it extracts the paper again without seeing the first answer; a script lines the two up, and an
  optional judge (another model) reads the paper for only the points they disagree on, without knowing which reader
  wrote what.

Pick the papers (one, ticked ones, or N extracted by a given model), the way, the second model (Claude or a local
model) and, for local models, how many papers to read at once and the context to load the model with (LM Studio
shares one context among the papers it reads at once). Nothing changes the drafts or the examples: results go to
`data/crosscheck/` and the `crosschecks` table, and each paper's second-opinion page shows the verdicts next to the
first answer.

## Similar passages

`defecttool/similar.py` splits every paper's text into passages of a few sentences (about 60–150 words, never
across a page), embeds them with the same small local model as the cause web, and keeps them in their own index,
`data/similar/index.db` (not the paper database; it can always be rebuilt). Embedding all papers takes about an
hour and a half on this Mac, free. On the *Similar passages* tab, type or paste a sentence; or open a paper in the
reader, highlight a sentence and press *Find similar*, or press ≈ beside a passage. Results are the closest passages
in other papers, with a similarity score, the paper and page, and a link that opens the passage highlighted.

## Asking an AI (the MCP link)

The Claude desktop app can use the explorer the way you would: you ask a question in an ordinary Claude chat
("which sensors have caught lack of fusion between layers, and how well?", "where are the gaps for aluminium?") and
Claude looks things up with the explorer's own tools, reads the papers' pages to check quotes, and can start jobs.
It is set up in the Claude app's MCP settings (`~/Library/Application Support/Claude/claude_desktop_config.json`,
entry `defects-explorer`), which runs `python -m defecttool mcp`; quit and reopen the Claude app after changing it.
In a chat, the tools menu lists *defects-explorer*; the app asks before each tool the first time (you can allow
the read-only ones always).

What Claude can do through it:

- **Read (free, read-only, works with the explorer off):** an overview, paper search, a paper in full, defect
  examples by defect / sensor / material / timing (names in any case or by alias), the defect × sensor matrix and
  its gaps, a paper's page text or every passage with some words, the vocabulary and groups, adjacent-field items,
  the Clipboard, past jobs and their logs, and any read-only SQL query.
- **Similar passages** (needs the explorer running).
- **Act (through the running explorer, so it all shows on the Jobs tab):** save links to the Clipboard; estimate,
  start and stop jobs (extraction, triage, relevance, the extra passes, the cause-and-effect and consequence
  readings, OCR, reference lookups and downloads, embedding, an adjacent-field lookup); start the explorer.

**Cost:** a job that calls Claude needs two steps. Claude asks for an estimate, tells you the cost (never less than
$0.01), and only starts it when you say yes, passing that figure as the approved cost; the link works the estimate
out again and refuses if it's higher. Local-LLM, OCR, download and embedding jobs are free and start straight away.
Every tool call is logged by the Claude app (`~/Library/Logs/Claude/mcp-server-defects-explorer.log`).

Other apps that speak MCP (Claude Code, LM Studio) can use the same command: `/Users/williamcraig/anaconda3/bin/python3
-m defecttool mcp`, with `PYTHONPATH` set to this folder.

## Adjacent fields (outside the paper database)

A separate store of material from fields next to WAAM defect detection: other metal AM, inspection of conventional
parts, welding, standards, patents, news. It lives only in the `adjacent_*` tables and the *Adjacent fields* tab,
so it never changes the counts on the other pages.
- **Lookups:** a topic and a field. Claude (Haiku or Sonnet) searches the web and writes up what it finds, and every
  link is checked against the links the search really returned. With a local model the tool does the searching
  (OpenAlex for papers, and Brave Search with `BRAVE_API_KEY` in `.env`, else DuckDuckGo) and the model picks from
  that list, free. Items can be marked useful or not useful, and free copies downloaded to `data/adjacent/files/`.
- **Research agent:** lookups can be saved as searches that are due again every few days. With the agent on, it
  wakes every 30 minutes while the explorer runs, runs the due searches and, when exploring is on, asks for new
  topics that follow your research direction, staying under the daily limit. The big button at the top of the tab
  turns it on or off (off also stops any agent run in progress).
- **Graph:** detection methods → the defects they find, grouped by meaning like the cause web, with each link
  marked against the WAAM papers: a *gap* (no WAAM paper does it), *after build* only, or already done *in WAAM*.
- **Explore:** a map you build: add a topic, then expand it to the closest topics and references, or find
  connections between what's on the map.

## Defect and sensor groups

`vocab/groups.yaml` sorts defects into groups (internal voids, cracks and separation, bead geometry, surface,
penetration and heat input, arc and wire instability, distortion, microstructure, ...) and sensors by how they sense
(electrical, acoustic, vision, thermal, spectral, geometry, visual inspection, NDT, destructive, microscopy). The
Defect × sensor matrix opens folded, group by group; click a group to unfold it into its members (the group's
total stays shown), or use *Unfold all* / *Fold all*; what's unfolded is remembered. A group's number counts each
example once (an example two vision sensors found is one example under Vision). On the Examples page you can
filter by *Defect group* and *Sensor group*, and the defect and sensor lists are grouped the same way.

Edit the file to move, rename or reorder groups. Names not listed (often new ones the extractor added) count under
Other; the matrix page lists them under *Not in a group yet*. Sensors not listed fall back to their category in
`sensors.yaml`.

## Help and tooltips

Buttons, tabs, badges, column headings and filters get a tooltip (hover over it), and the **Help** page lists them
all, grouped and searchable, with a short "how the pieces fit together". Both come from one list,
`defecttool/glossary.py`: to explain a new label, add it there. The newer tabs (Equipment, Cameras, Microphones,
Accuracy, Datasets, Relevance, Cause web, Adjacent fields, Authors, Second opinion, Similar passages, Backup) aren't
in that list yet, so their menu links have no tooltip. Vocabulary terms (defect and sensor names,
e.g. the Defect × sensor headings) get their tooltips from the database: other names they match, a sensor's type,
and a note when a term is new and not in `vocab/*.yaml` yet.

## Commands

Run from this folder with Python 3.10+ (`pip install -r requirements.txt`):

```bash
python -m defecttool init                         # create the database, load vocab/*.yaml
python -m defecttool add path/to/paper.pdf        # copy the PDF in and extract its text
python -m defecttool prompt <slug>                # print the extraction instructions for that paper
python -m defecttool check <slug>                 # check a draft's quotes and support without saving
python -m defecttool support-sheet <slug>         # write data/support/<slug>.sheet.md for a judge (or: --all)
python -m defecttool ingest <slug>                # check, then load into the database (or: --all)
python -m defecttool search --defect porosity --material aluminium
python -m defecttool search --sensor "thermal camera" --timing in_situ
python -m defecttool search --category acoustic --verified-only
python -m defecttool summary                      # counts by defect, material and sensor
python -m defecttool pile scan                    # check every reference's title; WAAM ones go on the suggested pile
python -m defecttool pile list --focus            # the pile, defect/sensing topics only (--status downloaded, all, ...)
python -m defecttool pile fetch --ids 17,33       # find DOI + free PDF, download (or --all --limit 20)
python -m defecttool pile add --ids 17            # downloaded pile items -> papers waiting for extraction
python -m defecttool websearch "WAAM acoustic monitoring" --from-year 2018 --add
python -m defecttool serve                        # web explorer at http://127.0.0.1:5050
python -m defecttool mcp                          # the MCP link for an AI app (it starts this itself; see above)
python -m unittest discover -s tests -t .         # the test suite (about 420 tests, offline; or: python -m pytest -q tests)
```

Use Anaconda's Python (`/Users/williamcraig/anaconda3/bin/python3`): the system `python3` may be too old. The
passes, the cause web, second opinions, adjacent fields and similar passages have no commands; they run from the
explorer's pages as background jobs.

Search terms go through the vocabulary, so `--material aluminum` and `--defect "oxidation anomaly"` both work.

## Reference lists and reference PDFs

```bash
python -m defecttool refs extract --all           # parse each paper's reference list into the database
python -m defecttool refs resolve --all           # find DOIs (printed, or via Crossref) and open-access copies (OpenAlex)
python -m defecttool refs download --all --dry-run   # show what would be downloaded
python -m defecttool refs download --all          # download open-access PDFs into data/refs/<paper>/
python -m defecttool refs status --all            # counts per paper
```

- **Parsing** handles `[1]`, `1.` and author–year lists, including Springer PDFs where the numbers are split
  across lines. DOIs printed with spaces in them ("1 0 . 1 0 8 8 / …") are recognised.
- **Lookup:** references without a printed DOI are matched with Crossref, and only accepted if Crossref's title
  is in the reference (at least 80% of its words). OpenAlex then lists any legal open-access copies.
- **Downloads are open-access only**, at one request a second, and anything that isn't actually a PDF
  (landing pages, bot checks) is rejected. Paywalled references are marked `closed` and skipped.
  API answers are cached in `data/cache/`, so re-runs don't query the services again.
- In the web explorer, click a paper (Papers tab) to see its references with status, DOI and PDF links.
  The **Find references online** and **Download free PDFs** buttons run these steps for one paper (on its
  page) or for the ticked papers (Papers tab), as a background job with a progress panel.
- Results on 17 papers: 562 references, 482 with a DOI (185 printed, 297 via Crossref), 168 with a free copy.
  Full download run: 71 PDFs (290 MB) from MDPI, Strathclyde's repository, arXiv, IOP, HAL and others.
  97 failed, mostly ScienceDirect (48, HTTP 403), Springer (13, bot page) and Taylor & Francis (11, 403).
  Their "free copy" links still open in a normal browser. Re-running `download` retries failures.
  A work cited by several papers is saved once per citing paper.

## Growing the database from references

```bash
python -m defecttool refs candidates --all        # downloaded references that aren't papers yet, with relevance
python -m defecttool refs add --ids 46,253        # add chosen ones as papers (or: --suggested)
```

Adding a reference copies its PDF into `data/pdfs/`, extracts its text, fills in title, authors, year and type
from OpenAlex, and parses its own reference list, so **Find references online** can go one level further.
New papers are marked `added_via = reference` and `extracted = 0` ("needs extraction"); their defect examples
come from the normal draft → check → ingest step. Ingesting a draft updates the paper in place and keeps its
references.

**Relevance:** a candidate is *suggested* if its title, reference text or OpenAlex abstract mentions WAAM / arc
DED plus one topic (defects, sensing/NDT, process, materials), or general welding / AM plus two topics. That
keeps out the machine-learning and other off-topic references. In the GUI, the **Add papers** tab lists the
candidates with the suggested ones ticked; each paper's reference list can also add ticked references. In the
citation graph, papers added from references are drawn as hollow circles.

**Claude vs local model, same paper** ("Integrated Voltage–Current Monitoring and Control of GMAW…", 27 Nov):

| | qwen3.8-27b (LM Studio) | Claude Opus 5.5 |
|---|---|---|
| Time / cost | 74 s / $0 | about 1 min / $0.10 |
| Defects found | spatter, lack of fusion | the same two |
| Facts / quotes (all found on cited page) | 6 / 6 | 8 / 11 |
| Extra detail | none | 2nd spatter cause (unfocused first-layer arcs), visual observation during welding, substrate grade, "gas type not stated" |
| Key judgement | lack of fusion marked natural | lack of fusion marked **induced**: the paper says the first weld is purposely poor so the part releases (p9, p10) |
| Detection strength | current/voltage "detected" spatter | "partial" (shorts only lower the average) |

Both drafts are kept: Claude's is live, qwen's is in `data/drafts/archive/`.

**Batch run, 27 Nov:** the 34 papers added from references were extracted with Claude for **$3.52** (estimate was
$7.19). 20 of them yielded defect examples, 14 none (reviews, cost studies, software, off-topic). The database now
has 51 examples from 31 of 53 papers; all 308 quotes were found on their cited pages. 23 examples are flagged:
17 new vocabulary terms (e.g. Burn-through, X-ray Diffraction, CMM; some, like "Incomplete Penetration" or
"Corner Material Detachment", should become aliases) and 33 facts with support hints that still need a judge.
Two papers outside WAAM got in through the relevance filter (additive friction stir deposition, powder-bed SLM).

## The suggested pile and web search

The **Suggested** tab collects papers that look like WAAM work and aren't in the database yet, from two places:

- **Every paper's reference list.** *Check all references again* reads all ~2,500 references in about a second, with no
  network. Most references were never looked up online, so the check reads the reference as printed, with journal and
  conference names taken out first (a paper in *Additive Manufacturing* or *Welding in the World* isn't about WAAM
  just because of where it was published). The same reference printed in different styles by different papers becomes
  one item, "cited by N of your papers", and those come first. Papers you dismiss stay dismissed on later scans.
- **Web search** (the *Web search* tab, or `websearch`) searches [OpenAlex](https://openalex.org), an open index of
  ~250M papers, over titles and abstracts. Results get the same check on title + abstract and the relevant ones come
  pre-ticked; *Put ticked on the suggested pile* adds them. A search result that matches a reference already on the
  pile (printed without a DOI) fills in that item instead of adding a duplicate.

The check: a title is suggested if it's about WAAM / arc additive manufacturing with any topic (defects, sensing, process,
materials), or about arc welding or an arc process (GMAW, TIG, CMT, plasma) with defects or sensing, or general welding/AM
with two topics. It must involve a wire-arc process; laser, powder, friction-stir and other non-arc work is never
suggested. *Defect or sensing topics only* narrows the list further.

Checking for free copies runs 6 lookups in parallel (`PILE_WORKERS=10` in `.env` to change; `pile fetch --workers N`),
with a shared per-site pace so each service still sees a polite rate: OpenAlex ~8/s, Crossref 4/s, Semantic Scholar
1/s (but all of a run's DOIs go in one batch request first), publishers and repositories 1/s each. Results are saved
one at a time as they arrive, so the GUI shows progress ("120 of 375 checked") and *Stop* keeps everything done so
far; the rest stay under *To check*. About half a second per paper, against 2-4 seconds one by one. arXiv is off by
default (OpenAlex already lists arXiv copies, and arXiv allows one request every 3 seconds): `PILE_ARXIV=1` turns it on.

From the pile, *Find and download free PDFs* looks up a DOI (Crossref, if the reference didn't print one), then legal
open-access copies (OpenAlex), and downloads them to `data/pile/`; *Add to the database* turns them into papers that wait
for the extraction step, like papers added from references. Paywalled papers go to *No free copy*, with a DOI link.

### Papers without a free copy

Most WAAM papers are paywalled (of the top 25 defect/sensing suggestions, 16 have no legal free copy anywhere).
*Find and download free PDFs* tries OpenAlex's open-access links first, then Semantic Scholar (sometimes a
repository copy of the accepted manuscript) and arXiv (a preprint with the same title). Links a site refuses to
scripts (some university repositories answer 403) are kept as "free copy" links: they open fine in your browser.

For the rest, get the PDF yourself, then give it to the tool. The **Add by hand** tab lists every suggested paper
with no free copy (most-cited first), with Library / Google Scholar / publisher links and a copy-title button, and
a drop box: drop PDFs on the box to have each matched to its paper (by DOI or title), or onto a row to attach it to
that paper. From there you can also add the papers that are ready to the database.

- **Links on each paper:** *Google Scholar* (finds author copies on university pages and ResearchGate) and, if you
  set `LIBRARY_PROXY` in `.env`, *Library*, which opens the paper through your university's access, e.g.
  `LIBRARY_PROXY=https://login.ezproxy.your-university.ac.uk/login?url=` (ask your library for the prefix; the tool
  adds `https://doi.org/<doi>` after it). Otherwise: ask Tim or the library, interlibrary loan, or email the author.
- **Upload…** on a paper attaches your copy to it.
- **The inbox:** put PDFs in `data/inbox/` (or use *Add PDFs you have…*), then *Check the inbox*. Each PDF is matched
  to its pile item by the DOI on its first pages, or failing that its title; it then waits under *Ready to add*.
  PDFs in `data/inbox/` that match nothing on the pile are added straight away as new papers ("added by hand").
  Processed files move to `data/inbox/done/`.
- **Your Downloads folder (optional):** tick *Check my Downloads folder* on Add by hand (or set
  `INBOX_DIR=/Users/you/Downloads` in `.env`) and *Check the inbox* also looks there, read only: PDFs from the last
  60 days that match a pile item are copied in; nothing in that folder is moved, deleted, or added unless it
  matches. Each file's first pages are read once and remembered (`data/cache/inbox_text.json`).
- **Free copies that only open in a browser:** many free copies (ScienceDirect, Springer, PMC, some repositories)
  answer the tool with a bot check but serve a browser normally. *Open the next in the list* opens the next
  10/20/30 of them (top of the list first, skipping ones opened before) as tabs in your default browser; save each
  PDF to Downloads, come back to the page, and with Downloads checking on they're matched to their papers
  automatically. Bot checks are left to you: the tool never tries to get past one.
  *Open the most important first* does the same but only for papers cited by 3 or more of your papers, the
  most-cited first (ties go to defect or sensing topics, then the closest topic match).
- **Publisher pages:** for papers with no free copy, *Open the next publisher pages* (above the list) opens the
  DOI link of the next 5/10/20 in the list (most cited first, skipping ones opened before), or the library-proxy
  link if `LIBRARY_PROXY` is set. On the university network or VPN the page usually offers the PDF; save it to
  Downloads like the free copies. Garbled DOIs are skipped.
- **Landing pages:** a free-copy link that gives a web page instead of a PDF is followed once to the PDF the page
  names in its `citation_pdf_url` tag (what Google Scholar reads). *Try the N that gave a web page again* re-checks
  the ones that failed before this existed.
- **Zotero:** Zotero's *Find Full Text* fetches PDFs through your university's access (on campus or VPN).
  *Copy the next DOIs for Zotero* copies the next 25/50/100 DOIs in the list (skipping ones copied before; rows
  show "sent to Zotero"); paste them into Zotero's *Add Item by Identifier* (magic wand), select the new items,
  *Find Full Text*. With *Check my Zotero library* ticked (sets `ZOTERO_DIR` in `.env`), every inbox check also
  reads a temporary copy of `zotero.sqlite` (Zotero locks the original while it runs), matches each PDF by its
  item's DOI, else its title, else the text on its first pages, and copies matching PDFs in. Nothing of Zotero's
  is changed. Keep to about 50–100 papers a day: publishers watch for bulk downloading through one university
  login and can block it.
  *Your Zotero library and the database* (shown once Zotero checking is on) compares every Zotero item with the
  database: in the database, copied in and ready to add, a PDF in Zotero not copied in yet, or no PDF in Zotero.
  *Add the N from Zotero to the database* copies those PDFs in and adds them, including Zotero papers that weren't
  on the list (marked "from Zotero" on the Papers page). Zotero's newest changes sit in `zotero.sqlite-wal`, which
  is copied along with the database so nothing recent is missed.
- **Publisher and repository APIs** (`defecttool/publisher.py`): with free keys of your own in `.env`,
  *Try the APIs* fetches PDFs the way publishers allow for text and data mining. Each paper is tried once.
  - `ELSEVIER_API_KEY` (dev.elsevier.com): Elsevier's Article Retrieval API returns the PDF of papers your
    university subscribes to, from the university network or VPN (or anywhere with `ELSEVIER_INSTTOKEN`, an
    institutional token from the library). Without access it sends only the first page, which is thrown away.
  - `WILEY_TDM_TOKEN`: accept Wiley's TDM licence with your ORCID; PDFs of subscribed Wiley papers.
  - `CORE_API_KEY` (core.ac.uk/services/api): finds repository copies of any paper. Copies on the original
    repository are downloaded; CORE's own copies sit behind a bot check, so they're added as free-copy links and
    show up in the browser batch.
  Each API is tried once per paper (`api_tried`), so adding a key later, or running Elsevier on the VPN after a
  CORE run, still tries the papers with the new one.
  - Springer Nature isn't included: its subscription API returns XML without page numbers (the quote check needs
    pages) and costs extra.
  Check with the library that your university's subscriptions allow text and data mining.
- **Priority:** *Start with the N priority papers* (or the two filter boxes) shows only papers about defects or
  sensing that 2+ of your papers cite.
- Command line: `pile inbox`, `pile attach --ids 42 --file paper.pdf`.

OpenAlex budget: without a key, OpenAlex shares a free daily budget ($0.10) across everyone on your network's IP
address. A search costs $0.001 (about 100 searches a day; repeat searches within a day are served from the cache)
and single-paper lookups are free. For your own budget, get a free key at https://openalex.org/settings/api and add
`OPENALEX_API_KEY=...` to `.env`. The tool never sends your email or any other personal detail.

## Scope: wire-fed processes

The tool mainly covers processes where an electric arc melts a wire: WAAM / wire-arc DED, GMAW (MIG/MAG,
short-circuit, pulsed, CO2), CMT, plasma arc and TIG with wire, including arc-welding studies (their sensing
carries over to WAAM). Wire melted by a laser or electron beam (wire-laser DED / WLAM, wire EBAM) is kept too, but
tagged **wire-laser / EB** (`papers.wire_beam`, `examples.family`): every analysis page has a *Leave them out* link
that drops those papers from its counts (remembered in a cookie). Powder feedstock (powder-bed / SLM / blown
powder), laser or electron-beam processes with no wire, friction stir deposition, cold spray and polymer printing
are out. The rule is in `defecttool/scope.py`.

It is applied in three places:
1. **Adding references:** a candidate is only *suggested* if its title, reference text or abstract mentions a
   wire-arc process (or welding, when no laser/powder/friction-stir process is mentioned) or a wire-laser /
   wire-EB process. The Add papers page shows why others weren't suggested.
2. **Extraction:** the instructions (`prompts/extract.md`) still say wire-arc only: they tell the model to return
   no examples for non-arc experiments and to include only the wire-arc builds of papers that compare processes.
3. **Ingest (safety net):** an example whose process is clearly outside wire-fed scope is skipped, listed in the
   paper's check report, and the paper is marked "outside wire-fed scope". A wire-laser / EB example is kept and
   tagged. The draft is kept, so nothing is lost. An unstated process is kept.

Applied to the existing data on 27 Nov (when the rule was wire-arc only), this removed 5 examples: additive friction
stir deposition (3) and selective laser melting for space parts (2).

## Citation graph

The **Citation graph** tab shows the papers as nodes, an arrow when one paper cites another (matched by DOI
or title), and grey nodes for works that at least 2, 3 or 4 of the papers cite. Drag, zoom, click a paper
to open it, click a grey node to open its DOI.

## Automatic extraction with the Claude API

The **Extract defect details** button (on a paper's page, or for ticked papers on the Papers tab; "Select papers
needing extraction" ticks the ones added from references) sends each paper to Claude and runs the result through
the same draft → quote check → support check → ingest path as a hand-made draft.

```bash
python -m defecttool extract --pending --estimate   # cost estimate only
python -m defecttool extract --pending              # extract every paper needing extraction
python -m defecttool extract <slug>                 # one paper (re-extracts if it has a draft)
```

**Setup (once):** create a file called `.env` in this folder containing

```
ANTHROPIC_API_KEY=sk-ant-...
```

then restart the explorer. `.env` is git-ignored. An `ant auth login` profile or an exported
`ANTHROPIC_API_KEY` also works.

- Model `claude-opus-5-5`, effort `high`, streamed, with a JSON schema (`output_config.format`) that matches the
  draft format exactly, so replies always parse. If a safety classifier declines, a server-side fallback re-runs
  the request on another model.
- The paper text is sent without its reference list (saves tokens). The instructions are a cached system prompt.
- Title, authors, year and DOI come from the database, not the model. Each draft records the model, date,
  token usage and cost under `_meta`.
- **Cost:** roughly $0.10–0.40 per paper at Opus 5.5 prices ($4 / $20 per million input / output tokens); the GUI
  shows an estimate and asks before sending. The 36 papers waiting on 27 Nov were estimated at ~$7.60.
- **Checks:** the quote check and the automatic support hints run on every API draft. There's no judge verdict
  file for them, so any fact with hints shows as `suspect` and flags its example until judged.

### Extra help for local models

Local models get more than Claude does (Claude follows the rules alone, and the extra text would cost money):
- **A category guide**: every defect, material, process and sensor name with the other wordings papers use for it
  (from `vocab/*.yaml`), sensors grouped by type, a table of the fixed choices (`in_situ`, `partial`,
  `characterisation`, ...) and common mix-ups.
- **Worked examples** (`prompts/local_examples.md`): short excerpts of papers already in the database with their
  verified answers: an in-situ detection, a post-print detection with a cause and a tested fix, and a review whose
  right answer is no examples. The file is built from the database the first time it's needed; read or edit it,
  or rebuild it with `python -m defecttool local-examples`. An example taken from the paper being read is left out.
- **Hard limits** the model can't break while writing: each quote 25-220 characters (about 30 words), 1-3 quotes
  per fact.

Together they add about 4,600 tokens to each local request (load the model with at least 32k context).
`LMSTUDIO_GUIDE=0` in `.env` turns the guide and examples off. On a trial paper with Gemma 4 26B-A4B, the guide gave
the right names and fixed choices, and the limit stopped over-long quotes; quotes that silently "fix" a typo in the
paper are now named as a mistake to avoid. Claude still found more (which defects were made on purpose, more facts
per defect), so local runs suit a first pass, with Claude for the papers that matter.

### Many papers at once: parallel or batch

Two ways to extract many papers with Claude (choose in the extraction drop-down, or `--backend` on the command line):

- **Claude API, several at once** (default). Papers are sent 4 at a time (`EXTRACT_WORKERS=6` in `.env`, or
  `extract --pending --workers 6`); each reply is saved and checked as it arrives, so progress shows as
  "7 of 24 papers done", and *Stop* sends no more (papers already sent finish and are saved, since they're paid
  for). The first paper goes alone so the shared instructions are cached before the rest start. Rate limits: the
  SDK retries a "too many requests" answer twice; lower the worker count if it keeps happening.
- **Claude Batch API**: half price, but asynchronous. *Submit* sends the papers as one batch; a bar on the Papers
  page shows its progress (checked once a minute) and *Collect batch results* saves and checks each reply when it
  has ended (usually within an hour, at most 24 hours; results stay available for 29 days). Papers in an open batch
  are marked "in a batch" and can't be submitted twice. Command line: `extract --pending --backend claude-batch`,
  then `extract --batch-status` and `extract --collect`. Records are kept in `data/batches/`.
  One difference: the Batches API doesn't take the server-side fallback, so a paper a safety check declines is
  reported as "declined"; extract that one live, where the fallback applies.

## Extraction with a local LLM (LM Studio)

Pick **Local LLM (LM Studio)** in the dropdown next to the extract buttons, or use `--backend lmstudio`:

```bash
python -m defecttool extract --pending --backend lmstudio --estimate   # is LM Studio up, which model, what fits
python -m defecttool extract <slug> --backend lmstudio
```

1. In LM Studio, load a model and start the server (Developer tab → Start Server, or `lms server start`).
2. The tool uses the first loaded LLM, or the one named in `.env`:
   ```
   LMSTUDIO_MODEL=prism-ml/bonsai-27b
   LMSTUDIO_URL=http://localhost:1234        # default
   LMSTUDIO_MAX_TOKENS=16000                 # output budget per paper
   ```
3. **Context length:** papers need roughly 10k–50k tokens plus ~8k for the reply. Papers that don't fit the
   context the model was *loaded* with are skipped with a message (never silently cut). Raise the context length
   when loading the model to include them, but memory use grows with it.
4. Same instructions, JSON schema and checks as the Claude route, so results are comparable; the request asks LM
   Studio for schema-constrained output (`response_format: json_schema`). Drafts record
   `"backend": "lmstudio"`, the model and the time taken. Cost is $0.

**Memory:** on this Mac (64 GB) a 27B model plus a long context can use most of the memory. Loading
`qwen/qwen3.8-27b` (29.5 GB on disk) crashed the computer once. `prism-ml/bonsai-27b` (8.5 GB) is the lighter
option. Close other heavy apps first.

**Re-extracting** a paper (with either backend) moves its previous draft and judge verdicts to
`data/drafts/archive/` and `data/support/archive/` with a timestamp, so you can compare models. Old verdicts are
never reused for a new draft, because they're matched to facts by position.

## Writing a draft by hand (Claude Code)

Ask Claude: *"Run `python -m defecttool prompt <slug>`, follow those instructions on `data/text/<slug>.txt`,
and save the JSON to `data/drafts/<slug>.json`. Then ingest it."* For many papers, use the automatic extraction
above (Claude API, Batch API or the local LLM) instead.

## Vocabulary

`vocab/*.yaml` holds the canonical names for defects, materials, processes and sensors, each with
alternative spellings. Names a draft uses that aren't in the vocabulary are added as **provisional** terms
and flag the example. `summary` lists them, so you can add them to the YAML as new terms or as aliases.

## Detection timing

| timing | meaning |
|---|---|
| `in_situ` | measured during deposition, with the arc on |
| `between_layers` | during the build but with the arc off (dwell-time scans, layer photos) |
| `post_print` | after the build (CT, sectioning, dye penetrant, visual inspection) |

Each detection also records `purpose` (`detection` vs `characterisation`, e.g. SEM on a known crack) and
`result` (`detected`, `missed`, `partial`). That lets you search for sensors that *failed* to find a defect, too.

## Layout

```
defecttool/          the code: about 50 modules (pipeline, finding papers, passes, cause web, second opinion,
                     adjacent fields, similar passages), schema.sql, and web.py (every page and background job)
defecttool/static/   the JavaScript of the Cause web, Adjacent fields graph, Explore map, Drag and drop, UI kit and Charts tabs
prompts/             extract.md (the extraction instructions), local_examples.md (worked examples for local models)
vocab/               controlled vocabulary, defect and sensor groups, grouping fixes for the two graphs
data/                the database, papers, text, and every pass's replies (see data/AGENTS.md)
tests/               the test suite (about 420 tests, offline)
tools/               render_pages.swift (draws scanned pages for OCR)
.venv-embed/         a small separate Python environment for the embedding model (fastembed)
```

Each folder has an `AGENTS.md` describing it in more detail, for anyone (or any LLM) editing the code.

## Results of the first trial (17 papers, 27 Nov 2026)

The database has grown a lot since (about 2,300 papers, 1,790 extracted, 2,600 defect examples by 7 Dec); these
are the numbers from the first hand-checked trial.

- 20 defect examples from 11 papers; 6 papers had none.
- Quote check: every quote found on its cited page (the extractor copied quotes from the page text).
- Support check: of 88 facts, 66 supported, 19 partial, 3 unsupported. 15 of the 19 partials are
  detections, where the claim adds numbers or settings the quote doesn't show.
- The 3 unsupported: a microphone "detection" whose quote only says a microphone was fitted; a
  cross-section claim whose quote only describes etching; and a CT claim that quotes the sentence
  about the sample *without* pores. All three were then fixed with correct quotes and re-judged
  (each verdict file keeps the old verdict and quote under `previous`), so all 20 examples now verify.
- Caveat: the same Claude Code session wrote the drafts and judged them. An independent judge (a
  fresh session or the API) would be a fairer test.

## Next steps

- Search page with Datasette (installed in its own environment, not Anaconda's; then `datasette data/defects.db`):
  faceted browsing of the `example_overview` and `detection_overview` views.
- Accuracy test: check a sample of verified examples by hand, and measure how often the extractor is right. The
  *Second opinion* tab now gives a model's view of this; a hand-checked sample would still be the fairer measure.
