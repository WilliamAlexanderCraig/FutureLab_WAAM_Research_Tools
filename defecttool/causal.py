"""Cause-and-effect reading pass (phase 5 of the cause web): reads a whole paper for the cause-and-effect relations
it states about defects, beyond the single cause each defect example carries.

Which papers: the WAAM defect papers (relevance pass: WAAM, with defects a main subject).

Each relation is a small chain of links in the same form as cause_links (causes.py): short typed nodes, the
direction ("high", "low", "present") on the link as the state of the node it starts from, ending at a defect. It also
says its basis: "own results" (the authors' experiments, measurements or simulations show it) or "cited or general"
(stated from the literature or as background), and carries one or two quotes.

Checks: the quotes must be printed in the paper ("flagged" if none is found); every chain must reach a defect with no
loose ends; each node is "grounded" when at least half its words are in the relation's quotes. Defect names are made
canonical with the vocabulary.

Replies go to data/causal/<slug>.json, results to causal_relations and relation_links, and papers.causal_by / _on.
"""

from __future__ import annotations

import datetime
import json

from . import DATA, TEXT_DIR
from . import causes as cz
from . import extract as ex
from . import vision as vis
from .pdftext import read_pages
from .vocab import Vocab, key

CAUSAL_DIR = DATA / "causal"
MODELS = vis.MODELS
BASES = ["own results", "cited or general"]


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


RELATION = _obj({
    "links": {"type": "array", "items": cz.LINK},
    "basis": {"type": "string", "enum": BASES},
    "evidence": {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})},
})
SCHEMA = _obj({"relations": {"type": "array", "items": RELATION}})


def build_prompt(vocab: Vocab) -> str:
    defects = ", ".join(vocab.names("defect"))
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM) or arc welding and list the cause-and-effect
relations it states about defects: what leads to which defect, including the mechanisms in between, and when one
defect leads to another. Report every distinct relation the paper states (up to 30), the paper's own findings first.

Each relation is `links`: a small chain or tree of links that ends at a defect. Each link has `from`, `from_type`,
`from_state`, `to`, `to_type`.
- The chain ends with a link whose `to` is a defect, `to_type` "defect". Use these names where they fit: {defects};
  otherwise the paper's short name for the defect. Every other `to` must be the `from` of another link in the same
  relation (no loose ends).
- Node names: a short noun phrase (1 to 5 words) naming the quantity, thing or phenomenon, WITHOUT any direction word
  (no high, low, excessive, insufficient, increased, reduced, lack of, too much): "heat input", "travel speed",
  "interlayer temperature", "cooling rate", "melt pool size", "shielding gas coverage", "hydrogen in the melt pool".
  Lower case except names and chemical symbols. Prefer the usual term over unusual wording.
- `from_state`: "high" when more of the `from` node causes the effect; "low" when less of it does (too little,
  insufficient, missing); "present" for something that is simply there (contamination, a gap, a crack, an alloy).
- `from_type`: "process parameter" (a chosen setting: current, voltage, wire feed speed, travel speed, heat input,
  interlayer temperature or dwell time, torch angle, contact-tip distance, gas type or flow, path, layer height);
  "condition or material" (feedstock, substrate, alloy and composition, contamination, moisture, environment, part
  geometry, fixturing); "mechanism" (a physical effect in between: melt pool size, cooling rate, arc instability, gas
  solubility, thermal stress, solidification shrinkage, metal transfer); or "defect" (another defect that leads to
  this one).
- Split compound causes into separate links; keep one relation per distinct claim. Use only what the paper says; do
  not add steps from your own knowledge.

`basis`: "own results" when the authors' own experiments, measurements or simulations in this paper show it;
"cited or general" when it is stated from the literature, as background, or as a general explanation.

`evidence`: one or two quotes copied word for word from the paper (6 to 30 words, no "...", no joining two places)
that state the relation, with their page (pages are marked === PAGE n ===).

Only relations that end at a defect or irregularity in the deposited or welded part (porosity, cracking, lack of
fusion, humping, spatter, distortion, residual stress, oxidation, geometric deviation, poor surface, ...). Not
relations about mechanical properties or microstructure alone. If the paper states none, return no relations."""


# ---------------------------------------------------------------- which papers

def candidates(con) -> list[str]:
    """The WAAM defect papers (relevance pass), by slug."""
    return [r[0] for r in con.execute(
        "SELECT p.slug FROM relevance r JOIN papers p ON p.id = r.paper_id "
        "WHERE r.process = 'WAAM' AND r.defects = 'central' ORDER BY p.slug")]


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT slug FROM papers WHERE causal_on IS NOT NULL")}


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
    m = model_id or vis.model()
    tokens = int(sum(len(ex.paper_text(s)) // 4 + 1200 for s in slugs) * (1.3 if m.startswith("claude-haiku") else 1))
    pin, pout = vis.PRICES.get(m, vis.PRICES["claude-opus-5-5"])
    return tokens, tokens / 1e6 * pin + len(slugs) * 3000 / 1e6 * pout


# ---------------------------------------------------------------- checking and saving

def check(slug: str, relations: list[dict], vocab: Vocab | None = None) -> list[dict]:
    from .verify import check_quote, compact
    vocab = vocab or Vocab.load()
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    out = []
    for rel in relations:
        quotes = []
        for e in rel.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(e.get("page") or 0), e.get("quote") or "")
            quotes.append({"page": e.get("page"), "quote": e.get("quote"), "result": q.result, "found_page": q.found_page})
        source = " ".join(q["quote"] or "" for q in quotes)
        node = lambda label, typ: (vocab.canonical("defect", label) or cz.clean_label(label)) if typ == "defect" \
            else cz.clean_label(label)
        links = []
        for l in rel.get("links") or []:
            src, dst = node(l.get("from"), l.get("from_type")), node(l.get("to"), l.get("to_type"))
            if not src or not dst or src == dst:
                continue
            g = (l.get("from_type") == "defect" or cz.grounded(src, source)) and \
                (l.get("to_type") == "defect" or cz.grounded(dst, source))
            links.append({"src": src, "src_type": l.get("from_type"), "src_state": l.get("from_state"),
                          "dst": dst, "dst_type": l.get("to_type"), "grounded": g})
        problems = []
        if not links:
            continue
        froms = {l["src"] for l in links}
        ends = [l for l in links if l["dst"] not in froms]
        if not any(l["dst_type"] == "defect" for l in ends):
            problems.append("doesn't end at a defect")
        loose = sorted({l["dst"] for l in ends if l["dst_type"] != "defect"})
        if loose:
            problems.append("loose end: " + ", ".join(loose))
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        out.append({"links": links, "basis": rel.get("basis") if rel.get("basis") in BASES else "cited or general",
                    "quotes": quotes, "problems": problems, "status": "flagged" if problems else "verified"})
    return out


def ingest(con, slug: str, vocab: Vocab | None = None) -> tuple[int, int]:
    """(verified, flagged): check data/causal/<slug>.json and replace this paper's relations."""
    data = json.loads((CAUSAL_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("relations") or [], vocab)
    from .causegraph import defect_names
    known = defect_names(con)                 # every defect term in the database too (not only the vocabulary files)
    for r in checked:
        for l in r["links"]:
            if l["src_type"] == "defect":
                l["src"] = known.get(key(l["src"]), l["src"])
            if l["dst_type"] == "defect":
                l["dst"] = known.get(key(l["dst"]), l["dst"])
    meta = data.get("_meta") or {}
    with con:
        con.execute("DELETE FROM causal_relations WHERE paper_id = ?", (p["id"],))     # their links cascade
        for i, r in enumerate(checked, start=1):
            rid = con.execute("INSERT INTO causal_relations (paper_id, position, basis, status, problems, evidence) "
                              "VALUES (?, ?, ?, ?, ?, ?)",
                              (p["id"], i, r["basis"], r["status"], "; ".join(r["problems"]) or None,
                               json.dumps(r["quotes"], ensure_ascii=False))).lastrowid
            for j, l in enumerate(r["links"], start=1):
                con.execute("INSERT INTO relation_links (relation_id, paper_id, position, src, src_type, src_state, "
                            "dst, dst_type, grounded) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (rid, p["id"], j, l["src"], l["src_type"], l["src_state"], l["dst"], l["dst_type"],
                             int(l["grounded"])))
        con.execute("UPDATE papers SET causal_by = ?, causal_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(r["status"] == "verified" for r in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print, vocab=None) -> bool:
    CAUSAL_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (CAUSAL_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/causal/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("relations"), list):
        log(f"{slug[:50]}: reply isn't a relation list; not saved."); return False
    data["_meta"] = {**{k: v for k, v in meta.items() if k != "usage"}, "date": datetime.date.today().isoformat()}
    (CAUSAL_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug, vocab)
    log(f"{slug[:50]}: {v + fl} relation(s), {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab=None, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Read several papers for cause and effect: several at once with the Claude API, one at a time locally."""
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
    log(f"Reading {len(preps)} paper(s) for cause and effect with "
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
    log(f"Cause and effect: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
