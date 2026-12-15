"""Support check: does each quote actually back up the claim it's attached to?

Two layers:
1. Automatic hints (this module): cheap rules that catch common mismatches, e.g. a number in the
   claim that isn't in the quote, or a "detected" claim whose quote never mentions the defect or a
   detection result.
2. A judge's verdicts: data/support/<slug>.json, written by a reviewer (Claude Code now, an API
   judge later) from the sheet that `support-sheet` prints. Verdicts override hints.

Fact keys are stable across re-ingests: "ex<example#>.<list>.<fact#>", e.g. "ex2.detections.1".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import DATA
from .drafts import FACT_LISTS
from .verify import compact
from .vocab import Vocab

SUPPORT_DIR = DATA / "support"
VERDICTS = {"supported", "partial", "unsupported"}

# Words that show a quote is about finding / measuring something, not just describing equipment.
DETECTION_WORDS = re.compile(
    r"detect|identif|classif|distinguish|reveal|observ|show|visible|indicat|correlat|accura|precision|"
    r"recall|f1|f2|peak|drop|increase|decrease|fluctuat|signal|captur|monitor|measur|found|appear|"
    r"ineffective|undetected|not detected|difference",
    re.I,
)
# Numbers in a claim, but not ones that are part of a name ("ResNet-18", "Ti-6Al-4V", "VGG16").
NUMBER = re.compile(r"(?<![\w.\-])\d+(?:\.\d+)?(?![\w\-])")


@dataclass
class Support:
    verdict: str          # judge: supported | partial | unsupported; no judge: suspect (hints) | unchecked
    note: str = ""
    source: str = ""      # judge | hint | ""


def fact_key(example_index: int, list_name: str, fact_index: int) -> str:
    return f"ex{example_index}.{list_name}.{fact_index}"


def claim_text(list_name: str, fact: dict) -> str:
    if list_name == "detections":
        return f"{fact.get('sensor')} {fact.get('result')} it ({fact.get('timing')}): {fact.get('signal') or ''}"
    return fact.get("text") or ""


def _mentions(vocab: Vocab, kind: str, name: str | None, text: str) -> bool:
    """Does `text` mention the term `name` (or one of its aliases)?"""
    if not name:
        return False
    canonical = vocab.canonical(kind, name) or name
    variants = [canonical, name]
    for t in vocab.terms:
        if t.kind == kind and t.name == canonical:
            variants += t.aliases
    c = compact(text)
    # also accept the first word of multi-word names ("Porosity" -> "poros")
    stems = {compact(v) for v in variants if len(compact(v)) >= 3}
    stems |= {s[:5] for s in stems if len(s) > 5}
    return any(s in c for s in stems)


def hints(ex: dict, list_name: str, fact: dict, vocab: Vocab) -> list[str]:
    """Rule-based warnings that the quotes may not support the claim."""
    quotes = " ".join(e.get("quote", "") for e in fact.get("evidence", []))
    out = []
    # 1. Numbers in the claim should appear in the quotes.
    claim = claim_text(list_name, fact) if list_name != "detections" else (fact.get("signal") or "")
    qc = compact(quotes)
    # Numbers that are part of the material's name (alloy grades like 5356, 4043, 316L) aren't claims.
    material = compact(" ".join(str(ex.get(k) or "") for k in ("material", "material_detail")))
    missing = [n for n in NUMBER.findall(claim) if compact(n) not in qc and compact(n) not in material]
    if missing:
        out.append(f"number(s) {', '.join(missing)} in the claim aren't in the quote")
    # 2. Detection claims need a quote about this defect or about a detection result.
    if list_name == "detections" and fact.get("purpose") == "detection":
        about_defect = _mentions(vocab, "defect", ex.get("defect_type"), quotes)
        about_result = bool(DETECTION_WORDS.search(quotes))
        if not (about_defect or about_result):
            out.append("quote mentions neither the defect nor a detection result")
        if fact.get("result") == "missed" and not re.search(r"not|no |ineffective|fail|miss|undetect|little", quotes, re.I):
            out.append("claim says 'missed' but the quote doesn't say the method failed")
    # 3. Defect facts should name the defect.
    if list_name == "defect" and not _mentions(vocab, "defect", ex.get("defect_type"), quotes):
        out.append(f"quote doesn't mention {ex.get('defect_type')}")
    return out


def load_verdicts(slug: str) -> dict:
    path = SUPPORT_DIR / f"{slug}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def assess(slug: str, draft: dict, vocab: Vocab) -> dict[str, Support]:
    """Support status for every fact: judge verdict if there is one, otherwise hints."""
    verdicts = load_verdicts(slug)
    result = {}
    for i, ex in enumerate(draft.get("examples", []), start=1):
        for list_name in FACT_LISTS:
            for j, fact in enumerate(ex.get(list_name) or [], start=1):
                k = fact_key(i, list_name, j)
                v = verdicts.get(k)
                if v and v.get("verdict") in VERDICTS:
                    result[k] = Support(v["verdict"], v.get("reason", ""), "judge")
                else:
                    h = hints(ex, list_name, fact, vocab)
                    result[k] = Support("suspect", "; ".join(h), "hint") if h else Support("unchecked")
    return result


def sheet(slug: str, draft: dict, pages: dict[int, str], vocab: Vocab) -> str:
    """A review sheet for a judge: each claim, its quote, the text around the quote, and any hints."""
    lines = [f"# Support review: {slug}", "",
             "For each fact, decide whether the quote (read with its context) supports the claim.",
             f"Write verdicts to data/support/{slug}.json as",
             '`{"ex1.causes.1": {"verdict": "supported | partial | unsupported", "reason": "..."}}`.',
             "Judge only the claim against the quote and context, not against your own knowledge.", ""]
    for i, ex in enumerate(draft.get("examples", []), start=1):
        lines.append(f"## Example {i}: {ex.get('defect_type')} in {ex.get('material')} ({ex.get('mechanism')})")
        for list_name in FACT_LISTS:
            for j, fact in enumerate(ex.get(list_name) or [], start=1):
                k = fact_key(i, list_name, j)
                lines.append(f"\n### {k}\n**Claim:** {claim_text(list_name, fact)}")
                for e in fact.get("evidence", []):
                    lines.append(f"**Quote (p{e['page']}):** \"{e['quote']}\"")
                    ctx = context(pages.get(e["page"], ""), e["quote"])
                    if ctx:
                        lines.append(f"**Context:** …{ctx}…")
                h = hints(ex, list_name, fact, vocab)
                if h:
                    lines.append("**Hints:** " + "; ".join(h))
        lines.append("")
    if not draft.get("examples"):
        lines.append("No examples, nothing to review.")
    return "\n".join(lines)


def context(page_text: str, quote: str, chars: int = 220) -> str:
    """Roughly the text around a quote on its page (located via its first few words)."""
    flat = re.sub(r"\s+", " ", page_text)
    first = re.escape(" ".join(quote.split()[:3]))
    m = re.search(first.replace(r"\ ", r"\s*"), flat, re.I)
    if not m:
        return ""
    return flat[max(0, m.start() - chars): m.start() + len(quote) + chars].strip()
