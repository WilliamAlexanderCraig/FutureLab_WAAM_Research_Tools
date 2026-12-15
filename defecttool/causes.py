"""Cause-and-effect links (phase 1 of the cause web): every cause the defect extraction found is broken into links
between short, typed nodes, ending at the defect.

A cause such as "High current and small nozzle diameter increasing arc pressure" (for keyhole) becomes
    welding current (high) -> arc pressure;  nozzle diameter (low) -> arc pressure;  arc pressure (high) -> Keyhole
Node labels name the quantity or thing ("heat input", "arc pressure"), never its direction: the direction ("high",
"low" or "present") sits on the link, as the state of the node it starts from. That keeps "high heat input" and "low
heat input" one node (with links of opposite direction) when nodes are grouped by meaning later.

Node types: process parameter, condition or material, mechanism, defect.

Claude Haiku does the splitting, ~40 causes per request, given each cause's text, its quotes and the example's
mechanism note. It is told to use only what those say. Checks: every link must lead on to the defect (no loose
ends); each node label is marked "grounded" when its words appear in the cause, its quotes or the mechanism note
(at least half its words; otherwise the model
added it from its own knowledge). Causes that aren't causes (empty, a defect made on purpose by
drilling or embedding, sample-preparation damage, a restatement of the defect) are dropped, with the reason kept.

Replies are kept in data/causes/replies.jsonl, keyed by the defect, cause text and quotes, so re-extracted papers
(whose facts get new ids) and rebuilds reuse them for free. Results: cause_decomp (one row per cause fact) and
cause_links (its links).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re

from . import DATA
from . import vision as vis
from .vocab import Vocab, key

CAUSES_DIR = DATA / "causes"
REPLIES = CAUSES_DIR / "replies.jsonl"
MODELS = vis.MODELS
BATCH = 40
RETRY_BATCH = 10               # causes left unanswered (a reply cut off at the output limit) are tried again in smaller batches
WORKERS = 4
TYPES = ["process parameter", "condition or material", "mechanism", "defect"]
STATES = ["high", "low", "present"]

# direction words that belong on the link, not in the node's name
DIRECTION = re.compile(r"^(?:too (?:high|low|much|little)|lack of|absence of|high(?:er)?|low(?:er)?|excessive|excess|"
                       r"insufficient|inadequate|increas(?:ed|ing)|decreas(?:ed|ing)|reduced|reducing)\s+", re.I)
STOP = set("the and for not its are was has can due per via with from into that this than then their there which while when where also more less very "
           "during between under over onto upon through such being been have does other".split())


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


LINK = _obj({"from": {"type": "string"}, "from_type": {"type": "string", "enum": TYPES},
             "from_state": {"type": "string", "enum": STATES},
             "to": {"type": "string"}, "to_type": {"type": "string", "enum": TYPES}})
SCHEMA = _obj({"results": {"type": "array", "items": _obj({
    "n": {"type": "integer"}, "keep": {"type": "boolean"}, "dropped_because": {"type": "string"},
    "links": {"type": "array", "items": LINK}})}})


def build_prompt() -> str:
    return """You turn the causes of defects, as research papers on wire-arc additive manufacturing (WAAM) and arc welding
state them, into cause-and-effect links for a cause-and-effect network. Each item gives a defect, the cause the paper
gives for it, the paper's own words (quotes) and a short mechanism note. For each item return its number `n` and:

- `links`: links from causes to the defect, forming a small chain or tree that ends at the defect. Each link has
  `from` (a node), `from_type`, `from_state`, `to` (a node) and `to_type`. Every chain ends with a link whose `to` is
  the item's defect, written exactly as given, with `to_type` "defect". Every other `to` must be the `from` of a
  later link (no loose ends).
- Node names: a short noun phrase (1 to 5 words) naming the quantity, thing or phenomenon, WITHOUT any direction
  word (no high, low, excessive, insufficient, increased, reduced, lack of, too much): "heat input", "travel speed",
  "wire feed speed", "interlayer temperature", "arc pressure", "cooling rate", "melt pool size",
  "shielding gas coverage", "hydrogen in the melt pool", "oxide film on the wire", "thermal stress". Lower case
  except names and chemical symbols. Prefer the usual term over a paper's unusual wording.
- `from_state`: "high" when more of the `from` node (too much, increased, large, fast) causes the effect; "low" when
  less of it (too little, insufficient, small, slow, missing) does; "present" for something that is simply there
  (contamination, a gap, a crack, a particular alloy or gas). "Lack of shielding" = "shielding gas coverage", low.
  "No preheating" = "preheat temperature", low. "Use of CO2 gas" = "CO2 shielding gas", present.
- `from_type`: "process parameter" (a setting chosen for the process: current, voltage, wire feed speed, travel
  speed, heat input, interlayer temperature or dwell time, torch angle, contact-tip distance, gas type or flow, path,
  layer height); "condition or material" (feedstock, substrate, alloy and its composition, contamination, moisture,
  environment, part geometry, fixturing); "mechanism" (a physical effect in between: melt pool size, cooling rate,
  arc instability, gas solubility, thermal stress, solidification shrinkage, metal transfer, Marangoni flow); or
  "defect" (another defect that leads to this one, e.g. spatter leading to porosity: use the defect's usual name).
- Split compound causes: "high wire feed speed and high heat input" gives two links to the defect. "High current
  and small nozzle diameter increasing arc pressure" gives welding current (high) -> arc pressure, nozzle diameter
  (low) -> arc pressure, arc pressure (high) -> the defect.
- Use only what the cause, the quotes and the mechanism note say. Do not add steps or causes from your own
  knowledge. One stated factor gives one link.
- `keep` false (and no links) when the text is not a cause of the defect: empty or "null"; the defect was made on
  purpose by machining, drilling or embedding something (a defect induced through the process itself, e.g. by
  cutting the shielding gas, IS a cause: keep it); damage from cutting, polishing or handling samples; a restatement
  of the defect itself; or too vague to name any factor ("process conditions"). Then say why in `dropped_because`
  (a few words); otherwise `dropped_because` is ""."""


# ---------------------------------------------------------------- the causes

def causes(con, fact_ids=None) -> list[dict]:
    """Cause facts with what the model needs: the defect, the text, its quotes and the example's mechanism note."""
    where = f" AND f.id IN ({','.join('?' * len(fact_ids))})" if fact_ids else ""
    rows = con.execute(
        "SELECT f.id AS fact_id, f.text, e.id AS example_id, e.paper_id, e.mechanism, t.name AS defect "
        "FROM facts f JOIN examples e ON e.id = f.example_id JOIN terms t ON t.id = e.defect_id "
        f"WHERE f.kind = 'cause'{where} ORDER BY f.id", list(fact_ids or [])).fetchall()
    quotes: dict[int, list[str]] = {}
    for r in con.execute("SELECT v.fact_id, v.quote FROM evidence v JOIN facts f ON f.id = v.fact_id "
                         "WHERE f.kind = 'cause' ORDER BY v.id"):
        quotes.setdefault(r[0], []).append(r[1])
    return [dict(r) | {"quotes": quotes.get(r["fact_id"], [])} for r in rows]


def item_key(c: dict) -> str:
    raw = json.dumps([c["defect"], c["text"], c["quotes"], c.get("mechanism") or ""], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def done(con) -> set[int]:
    return {r[0] for r in con.execute("SELECT fact_id FROM cause_decomp")}


def to_do(con) -> list[dict]:
    d = done(con)
    return [c for c in causes(con) if c["fact_id"] not in d]


def load_replies() -> dict[str, dict]:
    out = {}
    if REPLIES.exists():
        for line in REPLIES.read_text().splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[r["key"]] = r
    return out


def user_message(batch: list[dict]) -> str:
    parts = []
    for i, c in enumerate(batch, start=1):
        q = "".join(f'\n  quote: "{x}"' for x in c["quotes"][:3])
        parts.append(f"{i}. defect: {c['defect']}\n  cause: {c['text']}{q}\n  mechanism note: {c.get('mechanism') or ''}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- checking

def clean_label(label: str) -> str:
    s = re.sub(r"\s+", " ", (label or "").strip().strip(".,;:"))
    for _ in range(2):
        s = DIRECTION.sub("", s)
    return s[:1].lower() + s[1:] if s[:2] != s[:2].upper() else s     # keep "CO2", "TIG"; lower "Heat input"


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP}


def grounded(label: str, source: str) -> bool:
    """At least half the content words of the label (first 5 letters) are in the source text: the model kept to the
    paper's words rather than adding a step of its own ("travel speed" for "welding speed" still counts)."""
    words = _words(label)
    return not words or 2 * len(words & _words(source)) >= len(words)


def check(c: dict, reply: dict, vocab: Vocab | None = None) -> dict:
    """The reply for one cause, with labels cleaned, defects named canonically, and the structure checked."""
    vocab = vocab or Vocab.load()
    target = c["defect"]
    source = " ".join([c["text"], *c["quotes"], c.get("mechanism") or ""])

    def node(label, typ):
        if typ == "defect":
            if key(label) == key(target):
                return target
            return vocab.canonical("defect", label) or clean_label(label)
        return clean_label(label)

    links, problems = [], []
    for l in reply.get("links") or []:
        src, dst = node(l.get("from"), l.get("from_type")), node(l.get("to"), l.get("to_type"))
        if not src or not dst or src == dst:
            continue
        g = (l.get("from_type") == "defect" or grounded(src, source)) and \
            (dst == target or l.get("to_type") == "defect" or grounded(dst, source))
        links.append({"src": src, "src_type": l.get("from_type"), "src_state": l.get("from_state"),
                      "dst": dst, "dst_type": "defect" if dst == target else l.get("to_type"), "grounded": g})
    keep = bool(reply.get("keep")) and bool(links)
    if keep:
        froms = {l["src"] for l in links}
        if not any(l["dst"] == target for l in links):
            problems.append("no link reaches the defect")
        loose = sorted({l["dst"] for l in links if l["dst"] != target and l["dst"] not in froms})
        if loose:
            problems.append("loose end: " + ", ".join(loose))
    dropped = None if keep else ((reply.get("dropped_because") or "").strip() or "no links given")
    return {"keep": keep, "dropped": dropped, "links": links if keep else [], "problems": problems,
            "status": "flagged" if problems else "verified"}


# ---------------------------------------------------------------- saving and running

def ingest(con, c: dict, reply: dict, meta: dict, vocab: Vocab | None = None) -> dict:
    r = check(c, reply, vocab)
    with con:
        con.execute("DELETE FROM cause_links WHERE fact_id = ?", (c["fact_id"],))
        con.execute("INSERT OR REPLACE INTO cause_decomp (fact_id, kept, dropped, status, problems, read_by, read_on) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (c["fact_id"], int(r["keep"]), r["dropped"], r["status"], "; ".join(r["problems"]) or None,
                     meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat()))
        for i, l in enumerate(r["links"], start=1):
            con.execute("INSERT INTO cause_links (fact_id, example_id, paper_id, position, src, src_type, src_state, "
                        "dst, dst_type, grounded) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (c["fact_id"], c["example_id"], c["paper_id"], i, l["src"], l["src_type"], l["src_state"],
                         l["dst"], l["dst_type"], int(l["grounded"])))
    return r


def run(con, log=print, model_id: str | None = None, backend: str = "claude", progress=None, should_stop=None,
        fact_ids=None) -> dict:
    """Break every cause not done yet (or just `fact_ids`) into links: kept replies first (free), then the API."""
    from . import parallel
    vocab = Vocab.load()
    todo = causes(con, fact_ids) if fact_ids else to_do(con)
    kept = load_replies()
    stats = {"done": 0, "reused": 0, "failed": 0, "stopped": 0, "cost": 0.0}
    fresh = []
    for c in todo:
        hit = kept.get(item_key(c))
        if hit:
            ingest(con, c, hit["reply"], hit.get("meta") or {}, vocab)
            stats["reused"] += 1
        else:
            fresh.append(c)
    if stats["reused"]:
        log(f"Reused {stats['reused']} earlier answer(s) without asking again.")
    if not fresh:
        log("Nothing new to send."); return stats
    model_id = model_id if model_id in MODELS else None
    reply = vis._claude_reply if backend == "claude" else vis._lmstudio_reply
    system = build_prompt()
    log(f"Breaking {len(fresh)} cause(s) into links, with "
        + ((model_id or vis.model()) if backend == "claude" else "the local model"))
    CAUSES_DIR.mkdir(parents=True, exist_ok=True)
    missed: list[dict] = []

    def save(item, got):
        i, batch = item
        if isinstance(got, Exception):
            log(f"batch {i}: error: {got!r}"); got = None
        answers = {}
        if got:
            try:
                answers = {a.get("n"): a for a in json.loads(got[0]).get("results") or []}
            except (json.JSONDecodeError, AttributeError):
                log(f"batch {i}: reply wasn't valid JSON")
            stats["cost"] += float((got[1] or {}).get("cost_usd") or 0)
        meta = {**((got or [None, {}])[1] or {}), "date": datetime.date.today().isoformat()}
        meta.pop("usage", None)
        with REPLIES.open("a") as fh:
            for n, c in enumerate(batch, start=1):
                a = answers.get(n)
                if not a:
                    missed.append(c)
                    continue
                fh.write(json.dumps({"key": item_key(c), "reply": a, "meta": meta}, ensure_ascii=False) + "\n")
                ingest(con, c, a, meta, vocab)
                stats["done"] += 1
        if got:
            log(f"batch {i}: {sum(1 for n in range(1, len(batch) + 1) if n in answers)} of {len(batch)} answered ({got[2]})")
        if progress:
            progress(stats["done"] + len(missed), len(fresh))

    for size in (BATCH, RETRY_BATCH):
        items, missed = (fresh if size == BATCH else missed), []
        if not items:
            break
        if size != BATCH:
            log(f"Trying the {len(items)} unanswered cause(s) again, {size} per request.")
        batches = [items[i:i + size] for i in range(0, len(items), size)]
        run_ = parallel.run(list(enumerate(batches, start=1)),
                            lambda item: reply(system, user_message(item[1]), f"causes batch {item[0]}", log, model_id, SCHEMA),
                            save, workers=WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                            item_timeout=900 if backend == "claude" else 3600)
        stats["stopped"] += run_["stopped"] * size
        if run_["stopped"]:
            break
    stats["failed"] = len(missed)
    log(f"Cause links: {stats['done']} cause(s) split, {stats['reused']} reused, {stats['failed']} failed"
        + (f", ~{stats['stopped']} not sent (still to do)" if stats["stopped"] else "") + f"; ${stats['cost']:.2f}")
    return stats
