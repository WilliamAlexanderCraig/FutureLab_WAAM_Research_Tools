"""Claim checker: does every quote in a draft really appear on the page it cites?

Matching ignores case, punctuation, spacing and ligatures, because PDF text extraction
mangles all of these (e.g. "Th erefore", "ﬁ", hyphenated line breaks).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .drafts import FACT_LISTS
from .vocab import Vocab

MIN_WORDS, MAX_WORDS = 6, 30


def compact(text: str) -> str:
    """Lower-case letters and digits only, so formatting differences don't matter."""
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"[^a-z0-9]", "", text)


@dataclass
class QuoteCheck:
    page: int
    quote: str
    result: str              # found | wrong_page | not_found
    found_page: int | None
    note: str = ""


@dataclass
class ExampleCheck:
    index: int
    defect_type: str
    problems: list[str] = field(default_factory=list)
    quotes: dict[tuple[str, int], list[QuoteCheck]] = field(default_factory=dict)  # (list, fact#) -> checks
    support: dict = field(default_factory=dict)  # fact key -> support.Support (filled in by ingest.check)
    out_of_scope: str | None = None  # the non-arc process, if this example is outside wire-fed scope

    @property
    def status(self) -> str:
        if self.out_of_scope:
            return "skipped"
        return "flagged" if self.problems else "verified"


def check_quote(pages: dict[int, str], compact_pages: dict[int, str], page: int, quote: str) -> QuoteCheck:
    words = len(quote.split())
    note = ""
    if words < MIN_WORDS:
        note = f"quote is only {words} words (min {MIN_WORDS})"
    elif words > MAX_WORDS:
        note = f"quote is {words} words (max {MAX_WORDS})"
    q = compact(quote)
    if q and q in compact_pages.get(page, ""):
        return QuoteCheck(page, quote, "found", page, note)
    for p, text in compact_pages.items():
        if q and q in text:
            return QuoteCheck(page, quote, "wrong_page", p, note)
    return QuoteCheck(page, quote, "not_found", None, note)


def check_draft(draft: dict, pages: dict[int, str], vocab: Vocab) -> list[ExampleCheck]:
    compact_pages = {p: compact(t) for p, t in pages.items()}
    results = []
    for i, ex in enumerate(draft.get("examples", []), start=1):
        ec = ExampleCheck(i, ex.get("defect_type", "?"))

        for kind, field_name in [("defect", "defect_type"), ("material", "material"), ("process", "process")]:
            value = ex.get(field_name)
            if value and vocab.canonical(kind, value) is None:
                ec.problems.append(f"{field_name} '{value}' is not in the vocabulary (added as provisional)")
        for d in ex.get("detections") or []:
            if d.get("sensor") and vocab.canonical("sensor", d["sensor"]) is None:
                ec.problems.append(f"sensor '{d['sensor']}' is not in the vocabulary (added as provisional)")

        for list_name in FACT_LISTS:
            for j, fact in enumerate(ex.get(list_name) or [], start=1):
                checks = [check_quote(pages, compact_pages, e["page"], e["quote"]) for e in fact.get("evidence", [])]
                ec.quotes[(list_name, j)] = checks
                for c in checks:
                    if c.result == "wrong_page":
                        ec.problems.append(f"{list_name}[{j}]: quote cited p{c.page} but found on p{c.found_page}")
                    elif c.result == "not_found":
                        ec.problems.append(f"{list_name}[{j}]: quote not found in the paper: \"{c.quote[:60]}...\"")
                    if c.note:
                        ec.problems.append(f"{list_name}[{j}]: {c.note}")
        results.append(ec)
    return results


def report_text(slug: str, checks: list[ExampleCheck], structure: list[str]) -> str:
    lines = [f"# Check report: {slug}", ""]
    if structure:
        lines += ["## Structure errors (draft not ingested)", *[f"- {e}" for e in structure], ""]
    if not checks:
        lines.append("No defect examples in this draft.")
    for ec in checks:
        total = sum(len(v) for v in ec.quotes.values())
        found = sum(1 for v in ec.quotes.values() for c in v if c.result == "found")
        counts = {}
        for s in ec.support.values():
            counts[s.verdict] = counts.get(s.verdict, 0) + 1
        support_txt = ", ".join(f"{n} {v}" for v, n in sorted(counts.items())) or "not assessed"
        if ec.out_of_scope:
            lines += [f"## Example {ec.index}: {ec.defect_type} — SKIPPED (outside wire-fed scope: {ec.out_of_scope})",
                      "- not added to the database; this tool only covers wire-arc processes", ""]
            continue
        lines.append(f"## Example {ec.index}: {ec.defect_type} — {ec.status.upper()} "
                     f"({found}/{total} quotes found on cited page; support: {support_txt})")
        lines += [f"- note: {k}: partial ({s.source}): {s.note}" for k, s in ec.support.items() if s.verdict == "partial"]
        lines += [f"- {p}" for p in ec.problems] or ["- all checks passed"]
        lines.append("")
    return "\n".join(lines)
