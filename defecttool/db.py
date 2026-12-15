"""SQLite database: create it, sync the vocabulary into it, and look up term ids."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from . import DB_PATH
from .vocab import Vocab, key

SCHEMA = Path(__file__).with_name("schema.sql")


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def own_connection(con: sqlite3.Connection) -> sqlite3.Connection:
    """A connection of its own for work running in a thread beside others (the same database file); an in-memory
    database (the tests) is shared. Close it afterwards if it isn't `con`."""
    path = next((r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main"), "")
    return connect(Path(path)) if path else con


def init(con: sqlite3.Connection, vocab: Vocab) -> None:
    # WAL: pages (read-only connections) can read while a job writes, instead of waiting for it to finish
    con.execute("PRAGMA journal_mode = WAL")
    """Create tables (if missing), add any new columns to older databases, and load vocab/*.yaml."""
    con.executescript(SCHEMA.read_text())
    migrate(con)
    backfill_extractors(con)
    for t in vocab.terms:
        con.execute(
            "INSERT INTO terms (kind, name, category, provisional) VALUES (?, ?, ?, 0) "
            "ON CONFLICT (kind, name) DO UPDATE SET category = excluded.category, provisional = 0",
            (t.kind, t.name, t.category),
        )
        term_id = term_id_for(con, t.kind, t.name)
        for alias in t.aliases:
            con.execute("INSERT OR IGNORE INTO term_aliases (term_id, alias) VALUES (?, ?)", (term_id, key(alias)))
    con.commit()


NEW_COLUMNS = {
    "papers": [("added_via", "TEXT NOT NULL DEFAULT 'seed'"), ("added_from", "INTEGER"),
               ("extracted", "INTEGER NOT NULL DEFAULT 1"), ("scope_note", "TEXT"),
               ("extractor", "TEXT"),         # who extracted the defect details, e.g. "claude-opus-5-5 via Claude API"
               ("extracted_on", "TEXT"),      # and when (YYYY-MM-DD)
               ("authors_on", "TEXT"),        # when its authors and affiliations were looked up (authors.py)
               ("triage", "TEXT"),            # quick first read (triage.py): yes / no / unsure, NULL = not triaged
               ("triage_by", "TEXT"), ("triage_on", "TEXT"), ("triage_note", "TEXT"),
               ("equipment_by", "TEXT"),      # who read it for equipment (the separate equipment pass), NULL = not yet
               ("equipment_on", "TEXT"),
               ("vision_by", "TEXT"),         # who read it for its in-situ cameras (the camera pass, vision.py)
               ("vision_on", "TEXT"),
               ("audio_by", "TEXT"),          # who read it for its microphones / acoustic sensors (audio.py)
               ("audio_on", "TEXT"),
               ("accuracy_by", "TEXT"),       # who read it for the accuracy of its detection methods (accuracy.py)
               ("accuracy_on", "TEXT"),
               ("wire_beam", "INTEGER NOT NULL DEFAULT 0"),   # 1 = a wire-laser / EB paper (scope.tag_papers)
               ("datasets_by", "TEXT"), ("datasets_on", "TEXT"),   # the dataset pass (datasets.py)
               ("uses_learning", "INTEGER"),
               ("causal_by", "TEXT"), ("causal_on", "TEXT"),               # the cause-and-effect pass (causal.py)
               ("consequences_by", "TEXT"), ("consequences_on", "TEXT")],  # what defects result in (consequences.py)                      # 1 = trains or tests a machine-learning model   # 1 = a wire-laser / EB paper (scope.tag_papers)
    "equipment": [("type", "TEXT")],
    "examples": [("family", "TEXT")],
    "causal_relations": [("support", "TEXT"), ("support_note", "TEXT")],   # causal_support.py: supported | partly | unsupported
    "relation_links": [("supported", "INTEGER")],
    "adjacent_lookups": [("search_id", "INTEGER")],                         # the saved search it ran for, if any
    "adjacent_items": [("rating", "INTEGER"),                               # 1 = marked useful, -1 = not useful
                       ("file", "TEXT"), ("file_status", "TEXT"),          # a downloaded copy (adjacent_fetch): pdf, page, none, failed
                       ("file_note", "TEXT"), ("file_pages", "INTEGER"), ("file_on", "TEXT")],                           # 1 / 0, NULL = not checked yet
    "vision_cameras": [("issues", "TEXT")],       # JSON list: problems the paper reports with the camera             # wire-arc | wire-beam (scope.process_family)
    "accuracy_results": [("fact_keys", "TEXT")],   # JSON list: every detection example a result covers          # standard type, e.g. "Welding camera" (equipment.TYPES)
    "pile": [("opened_at", "TEXT"),           # when its free copy was last opened in your browser (Add by hand)
             ("publisher_opened_at", "TEXT"), # when its publisher page was last opened in your browser (Add by hand)
             ("zotero_at", "TEXT"),           # when its DOI was last copied for Zotero (Add by hand)
             ("api_at", "TEXT"),              # when the publisher APIs were last tried for it
             ("api_tried", "TEXT")],          # which of them (comma-separated: elsevier,wiley,core)
}


def extractor_of(draft: dict) -> tuple[str, str | None]:
    """(extractor, date) from a draft: its _meta, or "by hand in Claude Code" for drafts written before _meta existed."""
    meta = draft.get("_meta") or {}
    return meta.get("extractor") or "by hand in Claude Code", meta.get("date")


def label_of(extractor: str | None, extracted: int = 1) -> tuple[str, str]:
    """(group key, short label) for showing and filtering: Claude, Claude (batch), <model> (local), by hand."""
    if not extracted or not extractor:
        return "none", "not extracted"
    if "Batch API" in extractor:
        return "claude-batch", "Claude (batch)"
    if "Claude API" in extractor:
        return "claude", "Claude"
    if "LM Studio" in extractor:
        model = extractor.split(" via ")[0].split("/")[-1]
        return f"local:{model}", f"{model} (local)"
    if "by hand" in extractor:
        return "hand", "by hand (Claude Code)"
    return "other", extractor[:40]


def backfill_extractors(con: sqlite3.Connection) -> None:
    """Fill papers.extractor from the drafts for papers extracted before the column existed."""
    import json
    from . import DRAFT_DIR
    rows = con.execute("SELECT id, slug FROM papers WHERE extracted = 1 AND extractor IS NULL").fetchall()
    for r in rows:
        f = DRAFT_DIR / f"{r['slug']}.json"
        if f.exists():
            who, when = extractor_of(json.loads(f.read_text()))
            con.execute("UPDATE papers SET extractor = ?, extracted_on = ? WHERE id = ?", (who, when, r["id"]))
    con.commit()


def migrate(con: sqlite3.Connection) -> None:
    """Add columns introduced after a database was first created (CREATE IF NOT EXISTS won't)."""
    for table, cols in NEW_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    con.commit()


def term_id_for(con: sqlite3.Connection, kind: str, name: str) -> int | None:
    row = con.execute("SELECT id FROM terms WHERE kind = ? AND name = ?", (kind, name)).fetchone()
    return row["id"] if row else None


def get_or_add_term(con: sqlite3.Connection, kind: str, name: str) -> int:
    """Id of a term; adds it as provisional if the pipeline met a name not in the vocabulary."""
    term_id = term_id_for(con, kind, name)
    if term_id is None:
        cur = con.execute("INSERT INTO terms (kind, name, provisional) VALUES (?, ?, 1)", (kind, name))
        term_id = cur.lastrowid
    return term_id
