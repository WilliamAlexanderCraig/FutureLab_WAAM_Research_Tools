-- Paper defects database.
-- One paper -> many defect examples -> many facts (defect, cause, detection, mitigation)
-- -> each fact backed by evidence quotes with page numbers.

PRAGMA foreign_keys = ON;

-- Controlled vocabulary: defect types, materials, processes, sensors.
CREATE TABLE IF NOT EXISTS terms (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('defect', 'material', 'process', 'sensor')),
    name        TEXT NOT NULL,
    category    TEXT,                      -- sensors only: acoustic, optical, thermal, ndt, ...
    provisional INTEGER NOT NULL DEFAULT 0, -- 1 = added by the pipeline, not in vocab/*.yaml
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS term_aliases (
    term_id INTEGER NOT NULL REFERENCES terms(id) ON DELETE CASCADE,
    alias   TEXT NOT NULL,                 -- stored lower-case
    PRIMARY KEY (term_id, alias)
);

CREATE TABLE IF NOT EXISTS papers (
    id         INTEGER PRIMARY KEY,
    slug       TEXT NOT NULL UNIQUE,       -- from the draft file name
    title      TEXT NOT NULL,
    authors    TEXT,                       -- JSON list
    year       INTEGER,
    doi        TEXT,
    pdf_file   TEXT,
    paper_type TEXT CHECK (paper_type IN ('experiment', 'review', 'thesis', 'conference', 'other')),
    added_at   TEXT NOT NULL DEFAULT (datetime('now')),
    added_via  TEXT NOT NULL DEFAULT 'seed',   -- 'seed' (added by hand) or 'reference' (found in another paper's references)
    added_from INTEGER,                        -- the citing paper, for papers added from references
    extracted  INTEGER NOT NULL DEFAULT 1,     -- 0 = defect examples not extracted yet (no draft ingested)
    scope_note TEXT                            -- set when examples were skipped as outside wire-arc scope
);

CREATE TABLE IF NOT EXISTS examples (
    id              INTEGER PRIMARY KEY,
    paper_id        INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    defect_id       INTEGER NOT NULL REFERENCES terms(id),
    mechanism       TEXT,                  -- short description, e.g. "humping-induced shielding loss"
    material_id     INTEGER REFERENCES terms(id),
    material_detail TEXT,                  -- exact grade, e.g. "ER70S-6, 1.2 mm"
    process_id      INTEGER REFERENCES terms(id),
    shielding_gas   TEXT,
    induced         INTEGER,               -- 1 = made on purpose, 0 = natural, NULL = unclear
    status          TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    check_notes     TEXT                   -- why it was flagged
);

CREATE TABLE IF NOT EXISTS facts (
    id         INTEGER PRIMARY KEY,
    example_id INTEGER NOT NULL REFERENCES examples(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('defect', 'cause', 'detection', 'mitigation')),
    text       TEXT NOT NULL,
    -- detection facts only:
    sensor_id  INTEGER REFERENCES terms(id),
    timing     TEXT CHECK (timing IN ('in_situ', 'between_layers', 'post_print')),
    purpose    TEXT CHECK (purpose IN ('detection', 'characterisation')),
    result     TEXT CHECK (result IN ('detected', 'missed', 'partial')),
    -- mitigation facts only:
    tested     INTEGER,
    verified   INTEGER NOT NULL DEFAULT 0, -- 1 = every quote found on its cited page
    fact_key   TEXT,                       -- e.g. "ex2.detections.1", stable across re-ingests
    support    TEXT NOT NULL DEFAULT 'unchecked'
               CHECK (support IN ('supported', 'partial', 'unsupported', 'suspect', 'unchecked')),
    support_note   TEXT,
    support_source TEXT                    -- 'judge' or 'hint'
);

CREATE TABLE IF NOT EXISTS evidence (
    id         INTEGER PRIMARY KEY,
    fact_id    INTEGER NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
    page       INTEGER NOT NULL,
    quote      TEXT NOT NULL,
    result     TEXT NOT NULL CHECK (result IN ('found', 'wrong_page', 'not_found')),
    found_page INTEGER
);

-- Each paper's reference list, and what we found out about each reference online.
CREATE TABLE IF NOT EXISTS refs (
    id          INTEGER PRIMARY KEY,
    paper_id    INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    n           INTEGER NOT NULL,          -- position in the paper's reference list
    text        TEXT NOT NULL,             -- the reference as printed
    doi         TEXT,
    doi_source  TEXT,                      -- 'text' (printed in the reference) or 'crossref' (looked up)
    title       TEXT,
    year        INTEGER,
    is_oa       INTEGER,                   -- 1 = OpenAlex lists an open-access copy
    pdf_urls    TEXT,                      -- JSON list of candidate open-access PDF links
    status      TEXT NOT NULL DEFAULT 'parsed'
                CHECK (status IN ('parsed', 'no_doi', 'closed', 'oa_found', 'downloaded', 'download_failed')),
    pdf_file    TEXT,                      -- path under data/refs/ once downloaded
    note        TEXT,
    UNIQUE (paper_id, n)
);

-- The suggested pile: papers that look like WAAM defect/sensing work and aren't in the database yet.
-- Filled from every paper's reference list (quick check on the title) and from web searches (OpenAlex).
CREATE TABLE IF NOT EXISTS pile (
    id          INTEGER PRIMARY KEY,
    doi         TEXT,                      -- lower-case; NULL until found
    title       TEXT NOT NULL,             -- looked-up title, or the reference as printed
    year        INTEGER,
    authors     TEXT,                      -- JSON list
    venue       TEXT,
    source      TEXT NOT NULL CHECK (source IN ('references', 'web search')),
    query       TEXT,                      -- web search terms that found it
    cited_by    TEXT,                      -- JSON list of database paper slugs whose references include it
    ref_ids     TEXT,                      -- JSON list of refs.id rows it came from
    match_text  TEXT,                      -- the text the topic check read
    reasons     TEXT,                      -- JSON {core, topics, scope}
    score       INTEGER NOT NULL DEFAULT 0,
    is_oa       INTEGER,
    pdf_urls    TEXT,                      -- JSON list of open-access PDF links
    status      TEXT NOT NULL DEFAULT 'suggested'
                CHECK (status IN ('suggested', 'dismissed', 'closed', 'downloaded', 'download_failed', 'added')),
    pdf_file    TEXT,                      -- path under data/ once downloaded
    paper_slug  TEXT,                      -- set once added to the database
    note        TEXT,
    added_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS pile_doi ON pile (doi) WHERE doi IS NOT NULL;

-- One row per defect example, for searching and faceting.
CREATE VIEW IF NOT EXISTS example_overview AS
SELECT
    e.id                                   AS example_id,
    d.name                                 AS defect,
    e.mechanism,
    m.name                                 AS material,
    e.material_detail,
    pr.name                                AS process,
    CASE e.induced WHEN 1 THEN 'induced' WHEN 0 THEN 'natural' ELSE 'unclear' END AS origin,
    (SELECT group_concat(DISTINCT s.name) FROM facts f JOIN terms s ON s.id = f.sensor_id
      WHERE f.example_id = e.id AND f.kind = 'detection' AND f.purpose = 'detection'
        AND f.result IN ('detected', 'partial') AND f.support <> 'unsupported' AND f.timing = 'in_situ')        AS in_situ_sensors,
    (SELECT group_concat(DISTINCT s.name) FROM facts f JOIN terms s ON s.id = f.sensor_id
      WHERE f.example_id = e.id AND f.kind = 'detection' AND f.purpose = 'detection'
        AND f.result IN ('detected', 'partial') AND f.support <> 'unsupported' AND f.timing = 'between_layers') AS between_layer_sensors,
    (SELECT group_concat(DISTINCT s.name) FROM facts f JOIN terms s ON s.id = f.sensor_id
      WHERE f.example_id = e.id AND f.kind = 'detection' AND f.purpose = 'detection'
        AND f.result IN ('detected', 'partial') AND f.support <> 'unsupported' AND f.timing = 'post_print')     AS post_print_sensors,
    (SELECT group_concat(DISTINCT s.name) FROM facts f JOIN terms s ON s.id = f.sensor_id
      WHERE f.example_id = e.id AND f.kind = 'detection' AND f.result = 'missed') AS missed_by,
    e.status,
    p.title                                AS paper,
    p.year,
    p.doi,
    p.pdf_file
FROM examples e
JOIN papers p      ON p.id = e.paper_id
JOIN terms d       ON d.id = e.defect_id
LEFT JOIN terms m  ON m.id = e.material_id
LEFT JOIN terms pr ON pr.id = e.process_id;

-- One row per (example, sensor) pair, for "which sensors detect which defects".
CREATE VIEW IF NOT EXISTS detection_overview AS
SELECT
    e.id     AS example_id,
    d.name   AS defect,
    m.name   AS material,
    s.name   AS sensor,
    s.category AS sensor_category,
    f.timing,
    f.purpose,
    f.result,
    f.text   AS signal,
    f.verified,
    f.support,
    p.title  AS paper,
    p.year
FROM facts f
JOIN examples e   ON e.id = f.example_id
JOIN papers p     ON p.id = e.paper_id
JOIN terms d      ON d.id = e.defect_id
LEFT JOIN terms m ON m.id = e.material_id
JOIN terms s      ON s.id = f.sensor_id
WHERE f.kind = 'detection';

-- Equipment the authors used (the separate equipment pass; see equipment.py). One row per device per paper.
CREATE TABLE IF NOT EXISTS equipment (
    id           INTEGER PRIMARY KEY,
    paper_id     INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    category     TEXT NOT NULL,              -- power_source, sensor, inspection, ... (equipment.CATEGORIES)
    type         TEXT,                       -- standard type: "Welding camera" (equipment.TYPES)
    what         TEXT NOT NULL,              -- plain description: "welding camera"
    manufacturer TEXT,                       -- as printed: "Fronius International GmbH"
    maker        TEXT,                       -- for grouping: "Fronius"
    model        TEXT,                       -- as printed: "TPS 400i"
    details      TEXT,                       -- settings / specifications given
    used_for     TEXT,
    sensor_id    INTEGER REFERENCES terms(id),  -- the matching sensor term, for sensing and inspection devices
    status       TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems     TEXT,                       -- why flagged
    evidence     TEXT                        -- JSON: [{page, quote, result, found_page, note}]
);
CREATE INDEX IF NOT EXISTS equipment_paper ON equipment (paper_id);

-- Authors and where they work (from OpenAlex; see authors.py).
CREATE TABLE IF NOT EXISTS authors (
    id     TEXT PRIMARY KEY,                  -- OpenAlex author id (A5058846152), so name variants are one person
    name   TEXT NOT NULL,
    orcid  TEXT
);
CREATE TABLE IF NOT EXISTS institutions (
    id      TEXT PRIMARY KEY,                 -- OpenAlex institution id
    name    TEXT NOT NULL,
    country TEXT,                             -- ISO code: GB, DE, CN, ...
    type    TEXT                              -- education, company, facility, government, ...
);
CREATE TABLE IF NOT EXISTS paper_authors (
    paper_id      INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL,           -- 1 = first author
    author_id     TEXT NOT NULL REFERENCES authors(id),
    role          TEXT,                       -- first, middle, last
    corresponding INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (paper_id, position)
);
CREATE TABLE IF NOT EXISTS paper_author_institutions (
    paper_id       INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    institution_id TEXT NOT NULL REFERENCES institutions(id),
    PRIMARY KEY (paper_id, position, institution_id)
);
CREATE INDEX IF NOT EXISTS paper_authors_author ON paper_authors (author_id);
CREATE INDEX IF NOT EXISTS pai_institution ON paper_author_institutions (institution_id);

-- In-situ cameras (the separate camera pass; see vision.py). One row per camera per paper.
CREATE TABLE IF NOT EXISTS vision_cameras (
    id                   INTEGER PRIMARY KEY,
    paper_id             INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position             INTEGER NOT NULL,          -- 1, 2, ... in the paper
    role                 TEXT,
    camera_type          TEXT,                      -- vision.CAMERA_TYPES
    manufacturer         TEXT, maker TEXT, model TEXT,
    sensor_type          TEXT, colour TEXT, bit_depth INTEGER,
    resolution_printed   TEXT, width_px INTEGER, height_px INTEGER,
    frame_rate_printed   TEXT, fps REAL,
    mounting             TEXT,                      -- tool head | fixed | other | not stated
    mounting_detail      TEXT,
    distance_printed     TEXT, distance_mm REAL, distance_to TEXT,
    view_position        TEXT, view_angle_printed TEXT, view_angle_deg REAL,
    lens                 TEXT, focal_length_printed TEXT, focal_length_mm REAL,
    filters              TEXT,                      -- JSON list
    illumination         TEXT, illumination_detail TEXT,
    exposure_printed     TEXT, exposure_ms REAL, triggering TEXT,
    field_of_view        TEXT, spatial_resolution TEXT,
    imaged               TEXT,                      -- JSON list
    analysis             TEXT, method TEXT, use TEXT,
    dataset_images       INTEGER, dataset_classes INTEGER,
    defects              TEXT,                      -- JSON list
    issues               TEXT,                      -- JSON list: problems the paper reports
    status               TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems             TEXT,
    evidence             TEXT                       -- JSON: [{page, quote, result, found_page, note}]
);
CREATE INDEX IF NOT EXISTS vision_cameras_paper ON vision_cameras (paper_id);

-- Acoustic sensors: microphones, contact AE sensors, accelerometers (the separate microphone pass; see audio.py).
CREATE TABLE IF NOT EXISTS audio_sensors (
    id                   INTEGER PRIMARY KEY,
    paper_id             INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position             INTEGER NOT NULL,          -- 1, 2, ... in the paper
    role                 TEXT,
    sensor_kind          TEXT,                      -- audio.SENSOR_KINDS
    manufacturer         TEXT, maker TEXT, model TEXT,
    directivity          TEXT,
    timing               TEXT,                      -- in situ | post-process | both
    frequency_range_printed TEXT, freq_low_hz REAL, freq_high_hz REAL,
    sample_rate_printed  TEXT, sample_rate_hz REAL, bit_depth INTEGER,
    sensitivity_printed  TEXT, sensitivity_mv_pa REAL,
    placement            TEXT,                      -- tool head | fixed | on the part | on the table or fixture | other | not stated
    placement_detail     TEXT, relative_position TEXT,
    distance_printed     TEXT, distance_mm REAL, distance_to TEXT,
    angle_printed        TEXT, angle_deg REAL,
    coupling             TEXT, daq TEXT, amplifier TEXT, gain_printed TEXT, gain_db REAL,
    filtering            TEXT, synchronisation TEXT, noise_handling TEXT,
    analysis             TEXT, method TEXT, use TEXT,
    dataset_samples      INTEGER, dataset_classes INTEGER,
    fused_with           TEXT, domains TEXT, useful_bands TEXT, defects TEXT, issues TEXT,   -- JSON lists
    status               TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems             TEXT,
    evidence             TEXT                       -- JSON: [{page, quote, result, found_page, note}]
);
CREATE INDEX IF NOT EXISTS audio_sensors_paper ON audio_sensors (paper_id);

-- Reported accuracy of detection methods (the separate accuracy pass; see accuracy.py). One row per method and
-- evaluation per paper, tied to a detection example by fact_key when it matches one.
CREATE TABLE IF NOT EXISTS accuracy_results (
    id           INTEGER PRIMARY KEY,
    paper_id     INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    fact_key     TEXT,                       -- the first detection fact it covers (facts.fact_key), NULL = none
    fact_keys    TEXT,                       -- JSON: every detection fact it covers
    method       TEXT, model TEXT,
    role         TEXT,                       -- proposed method | only method | baseline or comparison
    task         TEXT, target TEXT,
    evaluated_on TEXT,                       -- accuracy.EVALUATIONS
    dataset      TEXT,
    accuracy REAL, precision REAL, recall REAL, f1 REAL, auc REAL, map REAL, iou REAL,   -- percentages
    metrics      TEXT,                       -- JSON: [{metric, name, printed, value}]
    caveats      TEXT,                       -- JSON list
    status       TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems     TEXT,
    evidence     TEXT
);
CREATE INDEX IF NOT EXISTS accuracy_results_paper ON accuracy_results (paper_id);

-- The category each reported issue (cameras, microphones) was grouped into (issues.py). Keyed by the issue's text.
CREATE TABLE IF NOT EXISTS issue_categories (
    kind      TEXT NOT NULL,                 -- vision | audio
    issue     TEXT NOT NULL,
    category  TEXT NOT NULL,
    grouped_by TEXT,
    PRIMARY KEY (kind, issue)
);

-- Indexes for the links between tables: the example_overview view looks up each example's facts four times, and
-- without these every look-up read the whole facts table (1.6 s for the Examples page).
CREATE INDEX IF NOT EXISTS facts_example ON facts (example_id, kind);
CREATE INDEX IF NOT EXISTS evidence_fact ON evidence (fact_id);
CREATE INDEX IF NOT EXISTS examples_paper ON examples (paper_id);
CREATE INDEX IF NOT EXISTS refs_paper ON refs (paper_id);

-- Training data of the machine-learning papers, and whether it's published (the dataset pass; see datasets.py).
CREATE TABLE IF NOT EXISTS dataset_entries (
    id           INTEGER PRIMARY KEY,
    paper_id     INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    name         TEXT, origin TEXT, kind TEXT, description TEXT, size TEXT,
    availability TEXT,                       -- public link | on request | not shared | not stated
    host         TEXT, statement TEXT,
    links        TEXT,                       -- JSON: [{printed, url, in_paper, status: works | broken | unknown}]
    code_links   TEXT,                       -- JSON: [{printed, url, in_paper}]
    status       TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems     TEXT,
    evidence     TEXT
);
CREATE INDEX IF NOT EXISTS dataset_entries_paper ON dataset_entries (paper_id);

-- The relevance pass (relevance.py): what each paper is about, to tell the WAAM defect papers from the rest.
CREATE TABLE IF NOT EXISTS relevance (
    paper_id   INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    process    TEXT,                         -- WAAM | arc welding | wire-laser / EB AM | other metal AM | other
    defects    TEXT,                         -- central | mentioned | none
    kind       TEXT,                         -- own experiments | review | modelling only | other
    monitoring INTEGER,                      -- 1 = senses, monitors or inspects the process or parts
    topic      TEXT, reason TEXT,
    evidence   TEXT,                         -- JSON: [{page, quote, result, found_page}]
    status     TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems   TEXT,
    read_by    TEXT, read_on TEXT
);

-- Cause-and-effect links (causes.py): each cause fact broken into links between short typed nodes, ending at the defect.
CREATE TABLE IF NOT EXISTS cause_decomp (
    fact_id  INTEGER PRIMARY KEY REFERENCES facts(id) ON DELETE CASCADE,
    kept     INTEGER NOT NULL,               -- 0 = not a cause (see dropped)
    dropped  TEXT,
    status   TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems TEXT,
    read_by  TEXT, read_on TEXT
);
CREATE TABLE IF NOT EXISTS cause_links (
    id         INTEGER PRIMARY KEY,
    fact_id    INTEGER NOT NULL REFERENCES facts(id) ON DELETE CASCADE,
    example_id INTEGER NOT NULL REFERENCES examples(id) ON DELETE CASCADE,
    paper_id   INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,
    src TEXT NOT NULL, src_type TEXT, src_state TEXT,   -- state: high | low | present
    dst TEXT NOT NULL, dst_type TEXT,
    grounded   INTEGER NOT NULL DEFAULT 1    -- 0 = a node's words aren't in the cause, its quotes or the mechanism note
);
CREATE INDEX IF NOT EXISTS cause_links_fact ON cause_links (fact_id);
CREATE INDEX IF NOT EXISTS cause_links_paper ON cause_links (paper_id);

-- The full-paper cause-and-effect pass (causal.py): relations a paper states about defects, as chains of links.
CREATE TABLE IF NOT EXISTS causal_relations (
    id        INTEGER PRIMARY KEY,
    paper_id  INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL,
    basis     TEXT,                          -- own results | cited or general
    status    TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems  TEXT,
    evidence  TEXT                           -- JSON: [{page, quote, result, found_page}]
);
CREATE TABLE IF NOT EXISTS relation_links (
    id          INTEGER PRIMARY KEY,
    relation_id INTEGER NOT NULL REFERENCES causal_relations(id) ON DELETE CASCADE,
    paper_id    INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    src TEXT NOT NULL, src_type TEXT, src_state TEXT,
    dst TEXT NOT NULL, dst_type TEXT,
    grounded    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS causal_relations_paper ON causal_relations (paper_id);
CREATE INDEX IF NOT EXISTS relation_links_relation ON relation_links (relation_id);

-- The consequence reading (consequences.py): what a paper says its defects result in for the part.
CREATE TABLE IF NOT EXISTS consequence_items (
    id          INTEGER PRIMARY KEY,
    paper_id    INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    defect      TEXT NOT NULL,
    consequence TEXT,                        -- as the paper puts it
    grp         TEXT NOT NULL,               -- one of consequences.GROUPS
    effect      TEXT,                        -- worse | no clear effect
    basis       TEXT,                        -- own results | cited or general
    amount      TEXT,
    status      TEXT NOT NULL CHECK (status IN ('verified', 'flagged')),
    problems    TEXT,
    evidence    TEXT                         -- JSON: [{page, quote, result, found_page}]
);
CREATE INDEX IF NOT EXISTS consequence_items_paper ON consequence_items (paper_id);

-- Research adjacent fields (adjacent.py): material from fields next to WAAM defect detection, kept apart from the
-- paper database. Only the Adjacent fields tab reads these tables; nothing else joins to them.
CREATE TABLE IF NOT EXISTS adjacent_lookups (
    id        INTEGER PRIMARY KEY,
    topic     TEXT NOT NULL,
    field     TEXT, kind TEXT, model TEXT,
    searches  INTEGER, cost_usd REAL,
    writeup   TEXT,                          -- what Claude wrote from its searches
    sources   TEXT,                          -- JSON: [{url, title, page_age, cited}] the search returned
    added     INTEGER,
    run_on    TEXT
);
CREATE TABLE IF NOT EXISTS adjacent_items (
    id        INTEGER PRIMARY KEY,
    lookup_id INTEGER REFERENCES adjacent_lookups(id) ON DELETE SET NULL,
    field     TEXT NOT NULL,                 -- adjacent.FIELDS
    kind      TEXT NOT NULL,                 -- adjacent.KINDS
    title     TEXT NOT NULL,
    url       TEXT, year INTEGER, source TEXT,
    summary   TEXT, relevance TEXT,          -- what it says; why it matters for detecting defects in WAAM
    tags      TEXT,                          -- JSON: {methods, defects, materials, processes}
    evidence  TEXT,                          -- JSON: text the search cited from the link
    notes     TEXT,                          -- your own notes
    status    TEXT NOT NULL DEFAULT 'verified' CHECK (status IN ('verified', 'flagged', 'hidden')),
    problems  TEXT,
    added_by  TEXT, added_on TEXT
);
CREATE INDEX IF NOT EXISTS adjacent_items_field ON adjacent_items (field);

-- Saved adjacent-field searches (adjacent.py): topics re-run on a schedule to collect new items.
CREATE TABLE IF NOT EXISTS adjacent_searches (
    id          INTEGER PRIMARY KEY,
    topic       TEXT NOT NULL,
    field       TEXT, kind TEXT, count INTEGER, model TEXT,
    every_days  INTEGER NOT NULL DEFAULT 7,     -- how often it is due again
    active      INTEGER NOT NULL DEFAULT 1,
    last_run    TEXT, runs INTEGER NOT NULL DEFAULT 0, added_total INTEGER NOT NULL DEFAULT 0,
    origin      TEXT,                           -- by hand | suggested by Claude
    created_on  TEXT
);

-- The Explore map (Adjacent fields → Explore): graphs you build yourself, one row per map; data is JSON
-- {nodes: [{key, label, text, type, sub, x, y}], edges: [{a, b, how, strength}]}.
CREATE TABLE IF NOT EXISTS adjacent_maps (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    data       TEXT NOT NULL DEFAULT '{"nodes": [], "edges": []}',
    created_on TEXT, updated_on TEXT
);

-- Second opinions (crosscheck.py): a second model checking an extraction, one row per paper and way of checking
-- ('check': it saw the first answer; 'blind': it extracted the paper again on its own and the two were compared).
-- The full result is in data/crosscheck/<slug>.json; counts is a JSON summary for the list page.
CREATE TABLE IF NOT EXISTS crosschecks (
    slug      TEXT NOT NULL,
    mode      TEXT NOT NULL CHECK (mode IN ('check', 'blind')),
    model     TEXT, judge TEXT,
    run_on    TEXT,
    draft_sig TEXT,                              -- which draft was checked (a re-extraction makes the result stale)
    counts    TEXT,
    PRIMARY KEY (slug, mode)
);

-- The Clipboard (clips.py): links saved quickly, to sort out later. Kept apart from the paper tables, like the
-- adjacent fields: nothing here is counted on the other pages.
CREATE TABLE IF NOT EXISTS clips (
    id          INTEGER PRIMARY KEY,
    url         TEXT NOT NULL,
    norm        TEXT NOT NULL UNIQUE,          -- adjacent.norm_url(url): the same page isn't saved twice
    note        TEXT,                          -- yours, optional
    title       TEXT, description TEXT, site TEXT,
    excerpt     TEXT,                          -- the start of the page's text, for tagging
    fetched     TEXT,                          -- "ok", or why the page couldn't be read; NULL = not tried yet
    fetched_on  TEXT,
    tags        TEXT,                          -- JSON [{name, by: vocab | claude | you}]
    tag_note    TEXT,                          -- JSON {kind, relevance, why, model, cost} from the last auto tag
    tagged_on   TEXT,
    added_on    TEXT NOT NULL DEFAULT (datetime('now'))
);
