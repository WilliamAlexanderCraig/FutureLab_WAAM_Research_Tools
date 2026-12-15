"""Load a checked draft into the database (replacing any earlier version of the same paper)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import DRAFT_DIR, PDF_DIR, REPORT_DIR, TEXT_DIR
from . import db, drafts, pdftext, support, verify
from .scope import WIRE_ARC, process_family, process_in_scope, tag_papers
from .vocab import Vocab


def pages_for(slug: str, draft: dict) -> dict[int, str]:
    """Page text for a paper, extracting it from the PDF if it hasn't been yet."""
    text_file = TEXT_DIR / f"{slug}.txt"
    if not text_file.exists():
        pdf = PDF_DIR / (draft.get("paper", {}).get("pdf_file") or "")
        if not pdf.is_file():
            raise FileNotFoundError(f"No text in {text_file} and PDF not found at {pdf}")
        text_file = pdftext.extract(pdf)
    return pdftext.read_pages(text_file)


def check(slug: str, vocab: Vocab) -> tuple[dict, list[str], list[verify.ExampleCheck], str]:
    """Quote check plus support check. Support problems are added to each example's problems,
    so an example is only 'verified' if its quotes exist AND none is judged unsupported or suspect."""
    draft = drafts.load(DRAFT_DIR / f"{slug}.json")
    structure = drafts.structure_errors(draft)
    checks = [] if structure else verify.check_draft(draft, pages_for(slug, draft), vocab)
    supports = {} if structure else support.assess(slug, draft, vocab)
    for ec, ex in zip(checks, draft.get("examples", []) if not structure else []):
        if process_in_scope(ex.get("process")) is False:
            ec.out_of_scope = ex.get("process")
    for ec in checks:
        for k, s in supports.items():
            if not k.startswith(f"ex{ec.index}."):
                continue
            ec.support[k] = s
            if s.verdict in ("unsupported", "suspect"):
                ec.problems.append(f"{k}: {s.verdict} ({s.source}): {s.note}")
    report = verify.report_text(slug, checks, structure)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"{slug}.md").write_text(report)
    return draft, structure, checks, report


def _term(con, vocab: Vocab, kind: str, value: str | None) -> int | None:
    if not value:
        return None
    return db.get_or_add_term(con, kind, vocab.canonical(kind, value) or value.strip())


def ingest(con: sqlite3.Connection, slug: str, vocab: Vocab) -> tuple[str, list[verify.ExampleCheck], list[str]]:
    draft, structure, checks, report = check(slug, vocab)
    if structure:
        return report, checks, structure

    paper = draft["paper"]
    with con:
        # Update the paper in place (keeping its references and where it came from); replace only its examples.
        values = (paper["title"], json.dumps(paper.get("authors") or []), paper.get("year"),
                  paper.get("doi"), paper.get("pdf_file"), paper["paper_type"])
        row = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
        if row:
            paper_id = row["id"]
            con.execute("UPDATE papers SET title = ?, authors = ?, year = ?, doi = ?, pdf_file = ?, paper_type = ?, "
                        "extracted = 1 WHERE id = ?", (*values, paper_id))
            con.execute("DELETE FROM examples WHERE paper_id = ?", (paper_id,))
        else:
            paper_id = con.execute(
                "INSERT INTO papers (slug, title, authors, year, doi, pdf_file, paper_type, extracted) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 1)", (slug, *values),
            ).lastrowid

        from .db import extractor_of
        con.execute("UPDATE papers SET extractor = ?, extracted_on = ? WHERE id = ?", (*extractor_of(draft), paper_id))
        skipped = sorted({ec.out_of_scope for ec in checks if ec.out_of_scope})
        con.execute("UPDATE papers SET scope_note = ? WHERE id = ?",
                    (f"outside wire-fed scope: {', '.join(skipped)}" if skipped else None, paper_id))
        for ex, ec in zip(draft["examples"], checks):
            if ec.out_of_scope:
                continue
            induced = ex.get("induced")
            example_id = con.execute(
                "INSERT INTO examples (paper_id, defect_id, mechanism, material_id, material_detail, process_id, "
                "shielding_gas, induced, status, check_notes, family) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (paper_id, _term(con, vocab, "defect", ex["defect_type"]), ex.get("mechanism"),
                 _term(con, vocab, "material", ex.get("material")), ex.get("material_detail"),
                 _term(con, vocab, "process", ex.get("process")), ex.get("shielding_gas"),
                 None if induced is None else int(induced), ec.status, "\n".join(ec.problems) or None,
                 "wire-beam" if process_family(ex.get("process")) == "wire-beam" else WIRE_ARC),
            ).lastrowid

            for list_name in drafts.FACT_LISTS:
                kind = {"defect": "defect", "causes": "cause", "detections": "detection",
                        "mitigations": "mitigation"}[list_name]
                for j, fact in enumerate(ex.get(list_name) or [], start=1):
                    qchecks = ec.quotes.get((list_name, j), [])
                    verified = int(bool(qchecks) and all(c.result == "found" for c in qchecks))
                    key = support.fact_key(ec.index, list_name, j)
                    s = ec.support.get(key) or support.Support("unchecked")
                    fact_id = con.execute(
                        "INSERT INTO facts (example_id, kind, text, sensor_id, timing, purpose, result, tested, verified, "
                        "fact_key, support, support_note, support_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (example_id, kind, fact.get("signal") or fact.get("text") or "",
                         _term(con, vocab, "sensor", fact.get("sensor")) if kind == "detection" else None,
                         fact.get("timing"), fact.get("purpose"), fact.get("result"),
                         None if fact.get("tested") is None else int(fact["tested"]), verified,
                         key, s.verdict, s.note or None, s.source or None),
                    ).lastrowid
                    for c in qchecks:
                        con.execute(
                            "INSERT INTO evidence (fact_id, page, quote, result, found_page) VALUES (?, ?, ?, ?, ?)",
                            (fact_id, c.page, c.quote, c.result, c.found_page),
                        )
    tag_papers(con, [paper_id])
    return report, checks, structure
