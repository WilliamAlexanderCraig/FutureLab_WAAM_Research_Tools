"""Support check for the full-paper cause-and-effect reading (causal.py): does the paper really support each relation?

A spot check found about two in three relations fully right: some links were inferred rather than stated, some
used a sensor reading as a cause, some named the wrong defect. The quote check (is the quote printed in the paper?)
can't catch those, and the "grounded" mark (are the node's words in the quote?) mostly catches abbreviations.

So Claude Haiku reads each relation with the paper's text around its quotes (about 800 characters either side, or
the cited page when a quote wasn't found) and answers, per relation:
- verdict: "supported" (every link is stated or clearly meant), "partly" (some links are, some aren't), or
  "unsupported" (the text doesn't say this);
- the links that aren't supported (by position), and a short reason.

Results: causal_relations.support / support_note, and relation_links.supported (1 / 0) for each link. The cause web
leaves out unsupported links unless asked to keep them. Answers are kept in data/causal/support.jsonl keyed by the
relation and its quotes, so a re-read paper's unchanged relations are checked for free.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import unicodedata

from . import DATA, TEXT_DIR
from . import vision as vis
from .pdftext import read_pages

SUPPORT_FILE = DATA / "causal" / "support.jsonl"
VERDICTS = ["supported", "partly", "unsupported"]
BATCH = 15
WORKERS = 4
WINDOW = 800


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA = _obj({"results": {"type": "array", "items": _obj({
    "n": {"type": "integer"}, "verdict": {"type": "string", "enum": VERDICTS},
    "unsupported_links": {"type": "array", "items": {"type": "integer"}}, "reason": {"type": "string"}})}})

SYSTEM = """You check cause-and-effect relations that were extracted from research papers on wire-arc additive
manufacturing and welding. Each numbered item gives a relation as a chain of links, numbered [1], [2], ..., then the
paper's own text around the quotes it was based on. Notation: "A (high) -> B" means more of A leads to B; "A (low)
-> B" means less of A (too little, insufficient, lacking, missing) leads to B; "A (present) -> B" means A being
there leads to B. The last node is a defect. Node names are deliberately short, standard and free of direction
words, so they won't match the paper's wording: judge the meaning, not the words.

Count a link as supported when the text states it or clearly means it, including when:
- it is reworded or an abbreviation is spelled out (TS = travel speed, RS = residual stress, WA = wetting angle);
- the text says A "can cause", "increases the risk of", "promotes", "is responsible for", "results in" B;
- the text says a remedy reduces the defect and the link states the reverse (e.g. "the magnetic field reduced
  porosity" supports "magnetic field (low) -> porosity"; "preheating avoids cracks" supports "preheat (low) ->
  cracking");
- the text lists the effects of A and B is among them.

A link is NOT supported when the text doesn't connect A to B at all, connects them the other way round, names a
different defect, or only says A detects, measures or signals B (a sensor reading is not a cause).

Verdict per item: "supported" if every link is supported; "partly" if at least one is and at least one isn't;
"unsupported" if none is. Be fair, not strict: most relations were taken from this text, so "partly" or
"unsupported" needs a definite missing or wrong link, not just different wording.
`unsupported_links`: the numbers of the links that are not supported (empty when "supported"). `reason`: a few
words, e.g. "link 2 not in the text", "sensor signal, not a cause", "different defect"."""


# ---------------------------------------------------------------- context from the paper

def _compact_with_map(text: str) -> tuple[str, list[int]]:
    """The text as lower-case letters and digits only (as verify.compact), with each kept character's position."""
    out, where = [], []
    for i, ch in enumerate(text):
        c = ch.lower()
        if "a" <= c <= "z" or "0" <= c <= "9":
            out.append(c)
            where.append(i)
    return "".join(out), where


def context(pages: dict[int, str], quotes: list[dict], window: int = WINDOW) -> str:
    """The paper's text around each quote (the cited page's start if a quote can't be found), joined."""
    parts = []
    for q in quotes[:2]:
        target = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", q.get("quote") or "").lower())
        page_order = [q.get("found_page") or q.get("page")] + [p for p in pages if p != (q.get("found_page") or q.get("page"))]
        got = None
        for p in page_order:
            text = unicodedata.normalize("NFKC", pages.get(p) or "")
            comp, where = _compact_with_map(text)
            k = comp.find(target) if target else -1
            if k >= 0:
                a, b = where[k], where[min(len(where) - 1, k + len(target) - 1)]
                got = f"(page {p}) ..." + re.sub(r"\s+", " ", text[max(0, a - window): b + window]) + "..."
                break
        if not got:
            p = q.get("page")
            got = f"(page {p}; the quote wasn't found there) " + re.sub(r"\s+", " ", (pages.get(p) or "")[:2 * window])
        parts.append(got)
    return "\n".join(parts) or "(no text)"


# ---------------------------------------------------------------- which relations

def relations(con, only_unchecked: bool = True) -> list[dict]:
    rows = con.execute(
        "SELECT c.id, c.evidence, p.slug FROM causal_relations c JOIN papers p ON p.id = c.paper_id"
        + (" WHERE c.support IS NULL" if only_unchecked else "") + " ORDER BY c.paper_id, c.position").fetchall()
    links: dict[int, list] = {}
    for r in con.execute("SELECT relation_id, src, src_state, dst FROM relation_links ORDER BY relation_id, position"):
        links.setdefault(r[0], []).append((r[1], r[2], r[3]))
    return [{"id": r[0], "slug": r[2], "quotes": json.loads(r[1] or "[]"), "links": links.get(r[0], [])}
            for r in rows if links.get(r[0])]


def chain_text(links) -> str:
    return "  ".join(f"[{i}] {s} ({st}) -> {d}" for i, (s, st, d) in enumerate(links, start=1))


def item_key(rel: dict) -> str:
    raw = json.dumps([rel["links"], [q.get("quote") for q in rel["quotes"]], rel["slug"]], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def load_saved() -> dict:
    out = {}
    if SUPPORT_FILE.exists():
        for line in SUPPORT_FILE.read_text().splitlines():
            try:
                r = json.loads(line)
                out[r["key"]] = r
            except (json.JSONDecodeError, KeyError):
                continue
    return out


# ---------------------------------------------------------------- saving and running

def apply(con, rel: dict, answer: dict) -> str:
    verdict = answer.get("verdict") if answer.get("verdict") in VERDICTS else "partly"
    bad = {int(x) for x in answer.get("unsupported_links") or [] if str(x).lstrip("-").isdigit()}
    if verdict == "unsupported":
        bad = set(range(1, len(rel["links"]) + 1))
    elif verdict == "supported":
        bad = set()
    with con:
        con.execute("UPDATE causal_relations SET support = ?, support_note = ? WHERE id = ?",
                    (verdict, (answer.get("reason") or "").strip()[:200] or None, rel["id"]))
        for pos in range(1, len(rel["links"]) + 1):
            con.execute("UPDATE relation_links SET supported = ? WHERE relation_id = ? AND position = ?",
                        (0 if pos in bad else 1, rel["id"], pos))
    return verdict


def run(con, log=print, model_id: str | None = None, progress=None, should_stop=None) -> dict:
    """Check every relation not checked yet: kept answers first (free), then Claude Haiku, BATCH per request."""
    from . import extract as ex
    from . import parallel
    ex.load_dotenv()                       # before the worker threads start, so none of them finds no API key
    todo = relations(con)
    saved = load_saved()
    stats = {"checked": 0, "reused": 0, "failed": 0, "stopped": 0, "cost": 0.0}
    fresh = []
    for rel in todo:
        hit = saved.get(item_key(rel))
        if hit:
            apply(con, rel, hit["answer"]); stats["reused"] += 1
        else:
            fresh.append(rel)
    if stats["reused"]:
        log(f"Reused {stats['reused']} earlier answer(s).")
    if not fresh:
        log("Nothing new to check."); return stats
    pages_cache: dict[str, dict] = {}

    def pages_of(slug):
        if slug not in pages_cache:
            pages_cache[slug] = read_pages(TEXT_DIR / f"{slug}.txt")
        return pages_cache[slug]

    def message(batch):
        return "\n\n".join(f"{i}. Relation: {chain_text(r['links'])}\nText: {context(pages_of(r['slug']), r['quotes'])}"
                           for i, r in enumerate(batch, start=1))

    batches = [fresh[i:i + BATCH] for i in range(0, len(fresh), BATCH)]
    log(f"Checking {len(fresh)} relation(s) against the paper's text, {len(batches)} request(s), with "
        + (model_id or "claude-haiku-5-5"))
    SUPPORT_FILE.parent.mkdir(parents=True, exist_ok=True)
    counts = {v: 0 for v in VERDICTS}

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
        with SUPPORT_FILE.open("a") as fh:
            for n, rel in enumerate(batch, start=1):
                a = answers.get(n)
                if not a:
                    stats["failed"] += 1
                    continue
                fh.write(json.dumps({"key": item_key(rel), "answer": a, "date": datetime.date.today().isoformat()},
                                    ensure_ascii=False) + "\n")
                counts[apply(con, rel, a)] += 1
                stats["checked"] += 1
        if progress:
            progress(stats["checked"] + stats["failed"], len(fresh))

    r = parallel.run(list(enumerate(batches, start=1)),
                     lambda item: vis._claude_reply(SYSTEM, message(item[1]), f"support batch {item[0]}", log,
                                                    model_id or "claude-haiku-5-5", SCHEMA),
                     save, workers=WORKERS, log=log, should_stop=should_stop, item_timeout=600)
    stats["stopped"] = r["stopped"] * BATCH
    log(f"Support check: {stats['checked']} checked ({counts['supported']} supported, {counts['partly']} partly, "
        f"{counts['unsupported']} unsupported), {stats['reused']} reused, {stats['failed']} failed; ${stats['cost']:.2f}")
    return stats
