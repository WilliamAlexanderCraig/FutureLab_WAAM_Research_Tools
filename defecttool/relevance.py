"""Relevance pass: is each paper in the database a WAAM defect paper, i.e. immediately relevant to the project?

A small model (Claude Haiku 5.5 by default) reads the start of each paper (title, abstract, introduction) and its
conclusions, and answers three questions:
- process: which process the paper is about (WAAM, arc welding, wire-laser / EB AM, other metal AM, other);
- defects: how central defects are (the main subject, only mentioned, or not at all), where "defects" includes
  detecting, monitoring, predicting or preventing them;
- kind: the authors' own experiments, a review, modelling or simulation only, or other.
plus whether it senses or monitors the process, a few-word topic, a reason and one or two quotes (checked against the
paper like every other pass).

The relevance level is worked out from those answers (level()), not asked for, so the rule can change without
reading the papers again:
- "WAAM defect paper": WAAM, with defects the main subject (immediately relevant);
- "related": WAAM that only mentions defects, or arc welding / wire-laser / EB AM with defects the main subject;
- "not relevant": the rest.

Replies go to data/relevance/<slug>.json, results to the relevance table (one row per paper).
"""

from __future__ import annotations

import datetime
import json
import re

from . import DATA, TEXT_DIR
from . import extract as ex
from . import vision as vis
from .pdftext import PAGE_MARK, read_pages

RELEVANCE_DIR = DATA / "relevance"
MODELS = vis.MODELS
WORKERS = 8                    # short requests, so more at once than the full-text passes
HEAD_CHARS = 10_000            # title, abstract, introduction, usually the start of the method
TAIL_CHARS = 5_000             # the conclusions

PROCESSES = ["WAAM", "arc welding", "wire-laser / EB AM", "other metal AM", "other"]
PROCESS_HELP = {
    "WAAM": "wire-arc additive manufacturing or arc-based DED: GMAW / MIG / MAG, CMT, TIG / GTAW or plasma arc "
            "depositing layers from a wire (hybrids that include an arc count)",
    "arc welding": "arc welding that isn't additive manufacturing: single beads, joints, pipes, cladding, hardfacing",
    "wire-laser / EB AM": "wire fed into a laser or electron beam (WLAM, wire-laser DED, wire EBAM)",
    "other metal AM": "powder bed (LPBF, SLM, EBM), blown-powder DED, binder jetting, friction stir, cold spray, ...",
    "other": "anything else: polymers, machining, general manufacturing, pure materials science, ...",
}
DEFECTS = ["central", "mentioned", "none"]
KINDS = ["own experiments", "review", "modelling only", "other"]
LEVELS = ["WAAM defect paper", "related", "not relevant"]


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA = _obj({
    "process": {"type": "string", "enum": PROCESSES},
    "defects": {"type": "string", "enum": DEFECTS},
    "kind": {"type": "string", "enum": KINDS},
    "monitoring": {"type": "boolean"},
    "topic": {"type": "string"},
    "reason": {"type": "string"},
    "evidence": {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})},
})


def level(process: str | None, defects: str | None) -> str:
    """The relevance level from the model's answers (see the module notes)."""
    if process == "WAAM" and defects == "central":
        return "WAAM defect paper"
    if (process == "WAAM" and defects == "mentioned") or \
            (process in ("arc welding", "wire-laser / EB AM") and defects == "central"):
        return "related"
    return "not relevant"


def build_prompt() -> str:
    procs = "\n".join(f'  - "{p}": {h}' for p, h in PROCESS_HELP.items())
    return f"""You sort research papers for a project on defects in wire-arc additive manufacturing (WAAM): which defects
occur, what causes them, and how sensors (cameras, microphones, arc current and voltage, ...) detect them. You get the
start of a paper (title, abstract, introduction) and its conclusions, and answer:

- `process`: the process the paper is mainly about:
{procs}
  When a paper covers several, pick the one its experiments or main subject use.
- `defects`: how central defects are to the paper.
  "central": defects are a main subject: the paper studies, measures, detects, monitors, classifies, predicts or
  prevents defects or irregularities (porosity, cracks, lack of fusion, humping, spatter, oxidation, distortion,
  residual-stress deformation, geometric or dimensional deviation, uneven layers, poor surface, ...), or reviews them.
  Process monitoring or control aimed at finding or avoiding such problems counts.
  "mentioned": defects appear (e.g. a few pores in a micrograph, "defect-free walls", a defect named as motivation)
  but the paper is about something else (microstructure, mechanical properties, path planning, a new alloy, ...).
  "none": defects don't come up.
- `kind`: "own experiments" (the authors made and tested parts or welds), "review" (a review, survey or overview),
  "modelling only" (simulation or modelling with no parts of their own), or "other".
- `monitoring`: true if the paper senses, monitors or inspects the process or parts with sensors, cameras,
  microphones, electrical signals, scanners, NDT or machine learning.
- `topic`: what the paper is about in at most 10 words ("porosity in aluminium WAAM walls", "CNN detecting
  burn-through from weld pool images").
- `reason`: one sentence on your choice of process and defects.
- `evidence`: one or two quotes copied word for word from the pages given (6 to 30 words, no "...", no joining two
  places), with their page (pages are marked === PAGE n ===), that best show the process and the role of defects."""


def excerpt(slug: str) -> str:
    """The start of the paper and its conclusions (or its last part), with page marks kept."""
    text = ex.paper_text(slug)
    if len(text) <= HEAD_CHARS + TAIL_CHARS:
        return text
    cut = text.rfind("\n", 0, HEAD_CHARS)
    head = text[: cut if cut > HEAD_CHARS // 2 else HEAD_CHARS]
    concl = [m for m in re.finditer(r"(?im)^\s*(?:\d+\.?\s*)?(?:conclusions?|concluding remarks|summary and conclusions?)\b",
                                    text) if m.start() > len(head)]
    start = concl[-1].start() if concl else max(len(head), len(text) - TAIL_CHARS)
    marks = [m for m in PAGE_MARK.finditer(text) if m.start() <= start]
    mark = marks[-1].group(0) if marks else ""
    tail = text[start: start + TAIL_CHARS]
    if mark and not tail.lstrip().startswith("==="):
        tail = f"{mark}\n{tail}"
    return f"{head}\n\n[... middle of the paper left out ...]\n\n{tail}"


def prepare(con, slug: str, vocab=None, log=print):
    got = _prepare(con, slug, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(), f"Paper: {p['title']}\n\nStart and conclusions of the paper:\n\n{excerpt(slug)}"


def _prepare(con, slug: str, log):
    from .ocr import THIN_PAPER
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not p:
        log(f"{slug}: not in the database"); return None
    if not (TEXT_DIR / f"{slug}.txt").exists() or len(ex.paper_text(slug).strip()) < THIN_PAPER:
        log(f"{slug[:50]}: no readable text (a scanned PDF?); not sent."); return None
    return (p,)


# ---------------------------------------------------------------- which papers

def unreadable(con) -> set[str]:
    """Papers with no usable text (scans OCR hasn't read): they can't be sorted."""
    from .ocr import THIN_PAPER, text_chars
    return {r[0] for r in con.execute("SELECT slug FROM papers") if text_chars(r[0]) < THIN_PAPER}


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT p.slug FROM relevance r JOIN papers p ON p.id = r.paper_id")}


def to_do(con) -> list[str]:
    d, bad = done(con), unreadable(con)
    return [r[0] for r in con.execute("SELECT slug FROM papers ORDER BY slug") if r[0] not in d and r[0] not in bad]


def estimate(slugs: list[str], model_id: str | None = None) -> tuple[int, float]:
    m = model_id or vis.model()
    slugs = [s for s in slugs if (TEXT_DIR / f"{s}.txt").exists()]
    tokens = sum(min(len(ex.paper_text(s)), HEAD_CHARS + TAIL_CHARS) // 4 + 900 for s in slugs)
    if m.startswith("claude-haiku"):
        tokens = int(tokens * 1.3)
    pin, pout = vis.PRICES.get(m, vis.PRICES["claude-opus-5-5"])
    return tokens, tokens / 1e6 * pin + len(slugs) * 700 / 1e6 * pout


# ---------------------------------------------------------------- checking and saving

def check(slug: str, reply: dict) -> dict:
    """The reply with its quotes checked against the paper; status "flagged" if none is found."""
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    quotes = []
    for e in reply.get("evidence") or []:
        q = check_quote(pages, compact_pages, int(e.get("page") or 0), e.get("quote") or "")
        quotes.append({"page": e.get("page"), "quote": e.get("quote"), "result": q.result, "found_page": q.found_page})
    problems = []
    if not quotes:
        problems.append("no quote")
    elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
        problems.append("no quote found in the paper")
    for k, allowed in (("process", PROCESSES), ("defects", DEFECTS), ("kind", KINDS)):
        if reply.get(k) not in allowed:
            problems.append(f"unknown {k} {reply.get(k)!r}")
    return dict(reply, quotes=quotes, problems=problems, status="flagged" if problems else "verified")


def ingest(con, slug: str) -> dict:
    data = json.loads((RELEVANCE_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    r = check(slug, data)
    meta = data.get("_meta") or {}
    with con:
        con.execute("DELETE FROM relevance WHERE paper_id = ?", (p["id"],))
        con.execute("INSERT INTO relevance (paper_id, process, defects, kind, monitoring, topic, reason, evidence, "
                    "status, problems, read_by, read_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (p["id"], r.get("process"), r.get("defects"), r.get("kind"), int(bool(r.get("monitoring"))),
                     (r.get("topic") or "").strip() or None, (r.get("reason") or "").strip() or None,
                     json.dumps(r["quotes"], ensure_ascii=False), r["status"], "; ".join(r["problems"]) or None,
                     meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat()))
    return r


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print) -> bool:
    RELEVANCE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log(f"{slug[:50]}: reply wasn't valid JSON; not saved."); return False
    if not isinstance(data, dict) or data.get("process") not in PROCESSES:
        log(f"{slug[:50]}: reply isn't a relevance answer; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (RELEVANCE_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    r = ingest(con, slug)
    log(f"{slug[:50]}: {level(r.get('process'), r.get('defects'))} ({r.get('process')}, defects {r.get('defects')}"
        f"{', flagged' if r['status'] == 'flagged' else ''}; {summary})")
    return True


def extract_many(con, slugs: list[str], vocab=None, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Sort several papers: several at once with the Claude API, one at a time locally."""
    from . import parallel
    stats = {"done": 0, "failed": 0, "stopped": 0}
    preps = []
    for slug in slugs:
        got = prepare(con, slug, None, log)
        if got:
            preps.append((slug, got))
        else:
            stats["failed"] += 1
    if not preps:
        log("Nothing to send."); return stats
    model_id = model_id if model_id in MODELS else None
    reply = vis._claude_reply if backend == "claude" else vis._lmstudio_reply
    log(f"Sorting {len(preps)} paper(s) by relevance with "
        + ((model_id or vis.model()) if backend == "claude" else "the local model"))

    def save(item, got):
        slug = item[0]
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        ok = bool(got) and save_reply(con, slug, *got, log=log)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    run = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log, model_id, SCHEMA), save,
                       workers=WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                       item_timeout=600 if backend == "claude" else 1800)
    stats["stopped"] = run["stopped"]
    log(f"Relevance: {stats['done']} paper(s) sorted, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
