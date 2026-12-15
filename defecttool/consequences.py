"""Consequence reading: what the papers say their defects RESULT IN for the part (failure modes, lost properties,
shorter fatigue life, rejected parts). It extends the cause web downstream: defect -> consequence.

Which papers: the WAAM defect papers (as causal.py).

Each consequence: the defect; the consequence in the paper's terms ("fatigue cracks initiate from pores"); one of a
fixed set of consequence GROUPS, so the web gets a small, clean set of end points without embedding; whether it made
things worse or the paper found no clear effect (a useful negative result); the basis (own results or cited / general);
the size of the effect when given ("fatigue limit 139.8 vs 160.2 MPa"); one or two quotes.

A small test on 10 random papers found about 6 consequences per paper, 2 in 3 from the authors' own tests; the
prompt now leaves out causes and defect-to-defect relations, which that test mixed in as "other".

Checks: quotes must be printed in the paper; defect names are made canonical with the vocabulary. Replies go to
data/consequences/<slug>.json, results to consequence_items and papers.consequences_by / _on.
"""

from __future__ import annotations

import datetime
import json

from . import DATA, TEXT_DIR
from . import causal
from . import extract as ex
from . import vision as vis
from .pdftext import read_pages
from .vocab import Vocab

CONSEQ_DIR = DATA / "consequences"
MODELS = vis.MODELS
GROUPS = ["fatigue life or strength", "tensile or yield strength", "ductility or elongation",
          "toughness or impact resistance", "hardness", "crack initiation site", "premature or brittle fracture",
          "anisotropy", "corrosion resistance", "leak or pressure tightness", "dimensional accuracy",
          "surface finish or extra machining", "part rejected or reworked", "other performance loss"]
EFFECTS = ["worse", "no clear effect"]
BASES = causal.BASES


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA = _obj({"consequences": {"type": "array", "items": _obj({
    "defect": {"type": "string"}, "consequence": {"type": "string"},
    "group": {"type": "string", "enum": GROUPS}, "effect": {"type": "string", "enum": EFFECTS},
    "basis": {"type": "string", "enum": BASES}, "amount": {"type": "string"},
    "evidence": {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})}})}})


def build_prompt(vocab: Vocab) -> str:
    defects = ", ".join(vocab.names("defect"))
    groups = "; ".join(f'"{g}"' for g in GROUPS)
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM) or arc welding and list what it says its
defects RESULT IN for the finished part: how the part fails (where cracks start, brittle or premature fracture), lost
mechanical properties (tensile or yield strength, ductility, toughness, hardness), shorter fatigue life or lower
fatigue strength, anisotropy, corrosion, leaks, geometry out of tolerance, extra machining, or a rejected part.

Not causes of defects, and not one defect leading to another defect (those are recorded elsewhere): only effects on
the part's properties, performance, geometry or usability.

For each consequence (up to 20, the authors' own test results first):
- `defect`: the defect it comes from. Use these names where they fit: {defects}; otherwise a short name.
- `consequence`: the consequence as the paper puts it, short ("fatigue cracks initiate from pores", "elongation
  reduced", "fracture along the interlayer boundary").
- `group`: one of {groups}.
- `effect`: "worse" when the defect harms the part; "no clear effect" when the paper says the defect did NOT
  noticeably affect it (e.g. "internal voids did not result in failure").
- `basis`: "own results" when the authors' own tests show it; "cited or general" when it is from the literature or
  stated generally.
- `amount`: the size of the effect when the paper gives one ("fatigue limit 139.8 vs 160.2 MPa", "UTS 3.6% lower"),
  copied faithfully; else "".
- `evidence`: one or two quotes copied word for word (6 to 30 words, no "...", no joining two places) with their page
  (pages are marked === PAGE n ===).
Only what the paper states. If it states no consequences, return none."""


# ---------------------------------------------------------------- which papers

def candidates(con) -> list[str]:
    return causal.candidates(con)


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT slug FROM papers WHERE consequences_on IS NOT NULL")}


def to_do(con) -> list[str]:
    d = done(con)
    return [s for s in candidates(con) if s not in d]


def prepare(con, slug: str, vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(vocab), f"Paper: {p['title']}\n\nPaper text:\n\n{ex.paper_text(slug)}"


def estimate(slugs: list[str], model_id: str | None = None) -> tuple[int, float]:
    return causal.estimate(slugs, model_id)


# ---------------------------------------------------------------- checking and saving

def check(slug: str, items: list[dict], vocab: Vocab | None = None) -> list[dict]:
    from .verify import check_quote, compact
    vocab = vocab or Vocab.load()
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    out = []
    for it in items:
        defect = (it.get("defect") or "").strip()
        if not defect or it.get("group") not in GROUPS:
            continue
        quotes = []
        for e in it.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(e.get("page") or 0), e.get("quote") or "")
            quotes.append({"page": e.get("page"), "quote": e.get("quote"), "result": q.result, "found_page": q.found_page})
        problems = []
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        name = vocab.canonical("defect", defect) or (defect[:1].upper() + defect[1:])
        out.append({"defect": name, "consequence": (it.get("consequence") or "").strip()[:200], "group": it["group"],
                    "effect": it.get("effect") if it.get("effect") in EFFECTS else "worse",
                    "basis": it.get("basis") if it.get("basis") in BASES else "cited or general",
                    "amount": (it.get("amount") or "").strip()[:200] or None, "quotes": quotes, "problems": problems,
                    "status": "flagged" if problems else "verified"})
    return out


def ingest(con, slug: str, vocab: Vocab | None = None) -> tuple[int, int]:
    data = json.loads((CONSEQ_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("consequences") or [], vocab)
    from .causegraph import defect_names
    from .vocab import key
    known = defect_names(con)                 # every defect term in the database too (not only the vocabulary files)
    for c in checked:
        c["defect"] = known.get(key(c["defect"]), c["defect"])
    meta = data.get("_meta") or {}
    with con:
        con.execute("DELETE FROM consequence_items WHERE paper_id = ?", (p["id"],))
        for i, c in enumerate(checked, start=1):
            con.execute("INSERT INTO consequence_items (paper_id, position, defect, consequence, grp, effect, basis, "
                        "amount, status, problems, evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (p["id"], i, c["defect"], c["consequence"], c["group"], c["effect"], c["basis"], c["amount"],
                         c["status"], "; ".join(c["problems"]) or None, json.dumps(c["quotes"], ensure_ascii=False)))
        con.execute("UPDATE papers SET consequences_by = ?, consequences_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(c["status"] == "verified" for c in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print, vocab=None) -> bool:
    CONSEQ_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (CONSEQ_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/consequences/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("consequences"), list):
        log(f"{slug[:50]}: reply isn't a consequence list; not saved."); return False
    data["_meta"] = {**{k: v for k, v in meta.items() if k != "usage"}, "date": datetime.date.today().isoformat()}
    (CONSEQ_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug, vocab)
    log(f"{slug[:50]}: {v + fl} consequence(s), {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab=None, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    from . import parallel
    vocab = vocab or Vocab.load()
    stats = {"done": 0, "failed": 0, "stopped": 0}
    preps = []
    for slug in slugs:
        got = prepare(con, slug, vocab, log)
        if got:
            preps.append((slug, got))
        else:
            stats["failed"] += 1
    if not preps:
        log("Nothing to send."); return stats
    model_id = model_id if model_id in MODELS else None
    reply = vis._claude_reply if backend == "claude" else vis._lmstudio_reply
    ex.load_dotenv()
    log(f"Reading {len(preps)} paper(s) for what their defects result in, with "
        + ((model_id or vis.model()) if backend == "claude" else "the local model"))

    def save(item, got):
        slug = item[0]
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        ok = bool(got) and save_reply(con, slug, *got, log=log, vocab=vocab)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    run = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log, model_id, SCHEMA), save,
                       workers=vis.WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                       item_timeout=900 if backend == "claude" else 3600)
    stats["stopped"] = run["stopped"]
    log(f"Consequences: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
