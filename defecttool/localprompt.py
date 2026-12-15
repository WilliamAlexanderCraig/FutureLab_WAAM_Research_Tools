"""Extra help for local models (LM Studio): a category guide and worked examples, added to the usual instructions.

Claude follows the instructions well from the rules alone; smaller local models do better when they also see
  - a category guide: every canonical name with the other wordings papers use for it, sensors grouped by type,
    and a one-line meaning for every fixed choice (in_situ, partial, characterisation, ...);
  - worked examples: short page-marked excerpts from papers already in the database, each with its verified
    answer, plus one paper (a review) whose right answer is an empty list.

The examples are written to prompts/local_examples.md the first time they're needed (or with
`python -m defecttool local-examples`): read it, edit it, or delete it to have it rebuilt.
Turn all of this off with LMSTUDIO_GUIDE=0 in .env.
"""

from __future__ import annotations

import json
import os
import re

from . import ROOT, TEXT_DIR
from .pdftext import read_pages
from .vocab import Vocab

EXAMPLES_FILE = ROOT / "prompts" / "local_examples.md"
WINDOW = 260          # characters of context kept either side of each quote in an excerpt
MAX_ITEMS = 2         # facts per list in a worked example (keeps the prompt short)

FIXED = """### Fixed choices (use exactly these words)
| Field | Value | Use it when |
|---|---|---|
| timing | `in_situ` | the sensor measured **while the arc was on**, during deposition |
| timing | `between_layers` | during the build, but with the arc off (a scan or photo between layers) |
| timing | `post_print` | after the build: CT, sectioning, microscopy, ultrasound or X-ray of the finished part |
| purpose | `detection` | the method shows **whether or where** the defect is |
| purpose | `characterisation` | it only describes a defect already found (SEM, EDX, EBSD, hardness) |
| result | `detected` | the method found the defect |
| result | `partial` | it found it only sometimes, or only some kinds |
| result | `missed` | it was used but did not find the defect |
| induced | `true` / `false` / `null` | made on purpose / arose naturally / not stated |
| tested | `true` / `false` | the paper tried the fix and reported the effect / only suggested it |
| paper_type | `experiment`, `review`, `thesis`, `conference`, `other` | a review gets an empty `examples` list |

### Common mix-ups
- Defects mentioned only in the introduction or literature review are **not** examples.
- A camera filming the arc or melt pool is "Welding Camera" or "High-Speed Camera", not "Thermal Camera".
- A pyrometer measures one spot's temperature; a thermal (infrared) camera gives an image.
- Quotes are copied word for word from the page they cite: 6 to 30 words, no "...", no joining two places.
- Copy quotes **exactly as printed, typos included**: if the paper says "which in beneficial", quote "which in
  beneficial", not "which is beneficial". A corrected quote can't be found in the paper and gets flagged."""


def category_guide(vocab: Vocab) -> str:
    """Every canonical name with how papers tend to word it; sensors grouped by type."""
    def line(t):
        also = [a for a in t.aliases if a.lower() != t.name.lower()][:6]
        return f"- {t.name}" + (f": also written as {', '.join(also)}" if also else "")

    out = ["## Category guide",
           "Use the name before the colon. The words after it are how papers often say the same thing.", ""]
    for kind, label in [("defect", "Defect types"), ("material", "Materials"), ("process", "Processes")]:
        out += [f"### {label}"] + [line(t) for t in vocab.terms if t.kind == kind] + [""]
    out.append("### Sensors and tests, by type")
    sensors = [t for t in vocab.terms if t.kind == "sensor"]
    for cat in sorted({t.category or "other" for t in sensors}):
        out.append(f"**{cat}**")
        out += [line(t) for t in sensors if (t.category or "other") == cat]
    out += ["", "If nothing in a list fits, write a short new name; it's added as a new term.", "", FIXED]
    return "\n".join(out)


# ---------------------------------------------------------------- worked examples

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _excerpt(slug: str, evidence: list[dict]) -> str:
    """The text around each quote, grouped by page, with the same === PAGE n === markers as a real paper."""
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    windows: dict[int, list[tuple[int, int]]] = {}
    texts = {n: _norm(t) for n, t in pages.items()}
    for ev in evidence:
        text = texts.get(ev["page"], "")
        i = text.find(_norm(ev["quote"]))
        if i < 0:
            continue
        start, end = max(0, i - WINDOW), min(len(text), i + len(_norm(ev["quote"])) + WINDOW)
        start = text.rfind(" ", 0, start) + 1 if start else 0           # whole words only
        end = (text.find(" ", end) if text.find(" ", end) != -1 else len(text))
        windows.setdefault(ev["page"], []).append((start, end))
    parts = []
    for page in sorted(windows):
        spans = sorted(windows[page])
        merged = [spans[0]]
        for s, e in spans[1:]:
            if s <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(e, merged[-1][1]))
            else:
                merged.append((s, e))
        body = "\n[...]\n".join(texts[page][s:e] for s, e in merged)
        parts.append(f"=== PAGE {page} ===\n{body}")
    return "\n\n".join(parts)


def _trim(example: dict) -> dict:
    """At most MAX_ITEMS facts per list and one quote per fact, so the worked example stays short."""
    ex = dict(example)
    for key in ("defect", "causes", "detections", "mitigations"):
        ex[key] = [dict(f, evidence=f["evidence"][:1]) for f in (example.get(key) or [])[:MAX_ITEMS]]
    return ex


def _draft(slug: str) -> dict | None:
    from . import DRAFT_DIR
    f = DRAFT_DIR / f"{slug}.json"
    return json.loads(f.read_text()) if f.exists() else None


def _paper_block(d: dict) -> dict:
    p = d["paper"]
    return {"title": p.get("title"), "authors": (p.get("authors") or [])[:3], "year": p.get("year"),
            "doi": p.get("doi"), "pdf_file": p.get("pdf_file"), "paper_type": p.get("paper_type")}


def pick(con) -> list[tuple[str, str, int | None]]:
    """(why, slug, example index in the draft) for the worked examples: an in-situ detection, a post-print
    detection with a cause and a tested fix, and a review (index None: empty answer). Verified examples only,
    every claim supported or not yet judged, and short ones first."""
    def first(sql):
        for r in con.execute(sql):
            key = r["key"] or ""
            idx = int(key[2:key.index(".")]) - 1 if key.startswith("ex") and "." in key else None
            d = _draft(r["slug"])
            if idx is not None and d and idx < len(d["examples"]):
                return r["slug"], idx
        return None
    base = ("SELECT p.slug, (SELECT fact_key FROM facts f WHERE f.example_id = e.id LIMIT 1) key, "
            "(SELECT count(*) FROM facts f WHERE f.example_id = e.id) nf FROM examples e JOIN papers p ON p.id = e.paper_id "
            "WHERE e.status = 'verified' AND NOT EXISTS (SELECT 1 FROM facts f WHERE f.example_id = e.id "
            "AND f.support IN ('unsupported', 'suspect', 'partial')) ")
    out = []
    a = first(base + "AND EXISTS (SELECT 1 FROM facts f WHERE f.example_id = e.id AND f.kind = 'detection' "
              "AND f.timing = 'in_situ' AND f.result IN ('detected', 'partial')) AND EXISTS (SELECT 1 FROM facts f "
              "WHERE f.example_id = e.id AND f.kind = 'cause') ORDER BY nf, e.id")
    if a:
        out.append(("an in-situ detection", *a))
    b = first(base + "AND EXISTS (SELECT 1 FROM facts f WHERE f.example_id = e.id AND f.kind = 'detection' "
              "AND f.timing = 'post_print') AND EXISTS (SELECT 1 FROM facts f WHERE f.example_id = e.id AND "
              "f.kind = 'mitigation' AND f.tested = 1) AND EXISTS (SELECT 1 FROM facts f WHERE f.example_id = e.id "
              "AND f.kind = 'cause')" + (f" AND p.slug <> '{a[0]}'" if a else "") + " ORDER BY nf, e.id")
    if b:
        out.append(("a post-print detection, a cause and a tested fix", *b))
    r = con.execute("SELECT slug FROM papers WHERE paper_type = 'review' ORDER BY slug").fetchone()
    if r and (TEXT_DIR / f"{r['slug']}.txt").exists():
        out.append(("a review paper: the right answer is no examples", r["slug"], None))
    return out


def build_examples(con) -> str:
    """Write prompts/local_examples.md from the database and return its text."""
    parts = ["## Worked examples",
             "Each shows a short excerpt of a real paper and the correct answer for it. Real papers are much longer; "
             "the excerpts keep only the text around each quote ([...] marks a cut). Answers are trimmed to two "
             "facts per list; for a real paper, include every fact the paper supports.", ""]
    for n, (why, slug, idx) in enumerate(pick(con), start=1):
        d = _draft(slug)
        if idx is None:
            pages = read_pages(TEXT_DIR / f"{slug}.txt")
            first_page = min(pages) if pages else 1
            text = _norm(pages.get(first_page, ""))[:900]
            text = text[: text.rfind(" ")] if " " in text else text
            excerpt = f"=== PAGE {first_page} ===\n{text}"
            p = {"title": d["paper"].get("title") if d else slug, "authors": [], "year": None, "doi": None,
                 "pdf_file": (d or {}).get("paper", {}).get("pdf_file", ""), "paper_type": "review"}
            if d:
                p = _paper_block(d) | {"paper_type": "review"}
            answer = {"paper": p, "examples": []}
        else:
            ex = _trim(d["examples"][idx])
            evidence = [ev for key in ("defect", "causes", "detections", "mitigations") for f in ex[key] for ev in f["evidence"]]
            excerpt = _excerpt(slug, evidence)
            answer = {"paper": _paper_block(d), "examples": [ex]}
        parts += [f"### Example {n}: {why}", f"<!-- from {slug} -->", "Paper text (excerpt):", "```", excerpt, "```",
                  "Answer:", "```json", json.dumps(answer, ensure_ascii=False), "```", ""]
    text = "\n".join(parts)
    EXAMPLES_FILE.write_text(text)
    return text


def examples_text(skip_slug: str | None = None) -> str:
    """The worked examples (building the file once if needed), leaving out any taken from the paper being read."""
    if not EXAMPLES_FILE.exists():
        from . import db
        con = db.connect()
        build_examples(con)
    text = EXAMPLES_FILE.read_text()
    if skip_slug:   # never show the model the answer to the paper it's reading
        blocks = re.split(r"(?=^### Example \d+)", text, flags=re.M)
        text = "".join(b for b in blocks if f"<!-- from {skip_slug} -->" not in b)
    return text


def augment(system: str, slug: str | None = None) -> str:
    """The usual instructions plus the category guide and worked examples (unless LMSTUDIO_GUIDE=0)."""
    if os.environ.get("LMSTUDIO_GUIDE", "1") == "0":
        return system
    return system + "\n\n" + category_guide(Vocab.load()) + "\n\n" + examples_text(slug)
