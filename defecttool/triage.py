"""Triage: a quick, cheap first read that decides whether a paper is worth a full (Opus) defect extraction.

A small model (Claude Haiku 5.5 by default, or the local LLM) answers one question per paper: did the authors
observe defects in parts they made themselves with a wire-arc process? It answers yes, no or unsure, with the
defects it saw, the process, a reason and a quote. Only "yes" and "unsure" go on to the full extraction, so the
papers with nothing to extract (reviews, simulations, laser or powder processes, experiments with no defects) don't
cost an Opus call. A wrongly skipped paper loses its examples while a wrongly sent one only costs a few cents, so
the instructions lean towards "unsure".

Results: papers.triage (yes / no / unsure), triage_by, triage_on, triage_note (JSON: reason, defects, process,
quote). Nothing else is changed; a "no" paper can still be extracted by hand.
"""

from __future__ import annotations

import datetime
import json
import os

from . import extract as ex
from .vocab import Vocab

MODEL = "claude-haiku-5-5"
EFFORT = "medium"
MAX_TOKENS = 8000
WORKERS = 3                           # papers at once: more mostly hits the per-minute token limit
SEND = ("yes", "unsure")              # verdicts that go on to the full extraction
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}


def model() -> str:
    ex.load_dotenv()
    return os.environ.get("TRIAGE_MODEL", MODEL).strip() or MODEL


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _nullable(t: str) -> dict:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


SCHEMA = _obj({
    "verdict": {"type": "string", "enum": ["yes", "no", "unsure"]},
    "own_experiments": {"type": "boolean"},
    "process": _nullable("string"),
    "defects": {"type": "array", "items": {"type": "string"}},
    "reason": {"type": "string"},
    "quote": _nullable("string"),
    "page": _nullable("integer"),
})


def build_prompt(vocab: Vocab) -> str:
    defects = ", ".join(t.name for t in vocab.terms if t.kind == "defect")
    return f"""You screen research papers for a database of defects in wire-arc additive manufacturing (WAAM) and
other arc-based deposition. A later, careful reader will extract each defect example from the papers you pass on.
Your job is only to decide whether that careful read is worth doing.

Answer "yes" when the authors made parts, walls, beads or layers themselves with a wire-arc process (GMAW / MIG /
MAG, CMT, GTAW / TIG, plasma arc, WAAM or arc DED in general) AND report at least one defect or irregularity they
observed, measured, detected or deliberately induced in them. Defects include: {defects}, and anything similar
(irregular bead shape, poor surface, oxidation, residual stress causing distortion, unmelted wire, ...). It counts
whether the defect is the paper's main topic or only mentioned in the results, and whether it was found by a sensor,
by inspection or by sectioning. In particular these all count as "yes":
- distortion, warping, residual-stress deformation, dimensional or geometric deviation, uneven layer height or bead
  width that the authors measured, even when it is the quantity the study sets out to reduce rather than called a
  "defect";
- defects that a sensor, camera or machine-learning model classified or detected in the authors' own welds or
  deposits (e.g. images labelled "burn-through", "deviation", "porosity"), even if the paper is about the algorithm;
- arc welding studies (single beads, joints, pipes) as well as WAAM builds.

Answer "no" when there is nothing to extract:
- a review, survey or overview with no experiments of the authors' own;
- simulation or modelling only, with no parts made;
- a process that isn't wire-arc: laser or electron-beam powder bed, laser or electron-beam DED, laser wire DED,
  binder jetting, friction stir, cold spray, ultrasonic welding, polymer printing, ...;
- wire-arc experiments that report no defect or irregularity at all (only mechanical properties, microstructure
  or path planning, with every part sound).

Answer "unsure" whenever you can't tell, e.g. the process isn't clear, or defects are mentioned but it isn't clear
they were seen in the authors' own parts. When in doubt, "unsure": a paper wrongly skipped loses its examples.

Also give: own_experiments (did the authors make parts themselves), process (as named, or null), defects (the
defect types you saw reported in their own parts, short names; empty if none), reason (one sentence), and the
quote (6 to 30 words copied exactly from the paper, ideally where a defect in their own parts is reported) with its
page (pages are marked === PAGE n ===), or null for both if there's nothing to quote."""


def prepare(con, slug: str, vocab: Vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(vocab), f"Paper: {p['title']}\n\nPaper text:\n\n{ex.paper_text(slug)}"


def cost_of(usage, model_id: str) -> float:
    g = lambda k: getattr(usage, k, 0) or 0
    prompt = g("input_tokens") + g("cache_read_input_tokens") + g("cache_creation_input_tokens")
    pin, pout = (0.50, 2.50) if model_id.startswith("claude-haiku") and prompt > 100_000 else \
        PRICES.get(model_id, PRICES["claude-opus-5-5"])
    return (g("input_tokens") * pin + g("output_tokens") * pout + g("cache_creation_input_tokens") * pin * 1.25
            + g("cache_read_input_tokens") * pin * 0.1) / 1e6


def estimate(slugs: list[str]) -> tuple[int, float]:
    m = model()
    tokens = sum(len(ex.paper_text(s)) // 4 for s in slugs)
    if m.startswith("claude-haiku"):
        tokens = int(tokens * 1.3)
    pin, pout = PRICES.get(m, PRICES["claude-opus-5-5"])
    return tokens, tokens / 1e6 * pin + len(slugs) * 600 / 1e6 * pout


def _stream(m: str, system: str, user: str):
    with ex.client().messages.stream(
        model=m, max_tokens=MAX_TOKENS,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
    ) as stream:
        return stream.get_final_message()


def call_with_retry(call, slug: str, log, tries: int = 6):
    """Run an API call, waiting and trying again when the account's per-minute limit is hit (the wait the API
    asks for, else 20 s, 40 s, ...). Reading many long papers at once hits the input-token limit quickly."""
    import time
    import anthropic
    for attempt in range(tries):
        try:
            return call()
        except anthropic.RateLimitError as e:
            if attempt == tries - 1:
                raise
            wait = 20 * (attempt + 1)
            try:
                wait = max(wait, int(float(e.response.headers.get("retry-after", 0))))
            except (AttributeError, ValueError, TypeError):
                pass
            if attempt == 0:
                log(f"{slug[:50]}: rate limited; waiting {wait} s and trying again")
            time.sleep(min(wait, 120))


def _claude_reply(system: str, user: str, slug: str, log):
    import anthropic
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder.")
        return None
    m = model()
    try:
        msg = call_with_retry(lambda: _stream(m, system, user), slug, log)
    except anthropic.AuthenticationError:
        log("The Claude API key was rejected. Check ANTHROPIC_API_KEY in .env."); return None
    except anthropic.RateLimitError:
        log(f"{slug[:50]}: still rate limited after waiting; it stays to do."); return None
    except anthropic.APIStatusError as e:
        log(f"{slug[:50]}: API error {e.status_code}: {e.message}"); return None
    except anthropic.APIConnectionError:
        log(f"{slug[:50]}: couldn't reach the API (network)."); return None
    if msg.stop_reason in ("refusal", "max_tokens"):
        log(f"{slug[:50]}: no answer ({msg.stop_reason})."); return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    return text, f"{msg.model} via Claude API", cost_of(msg.usage, msg.model)


def _lmstudio_reply(system: str, user: str, slug: str, log):
    from . import localllm
    ex.load_dotenv()
    st = localllm.status()
    if not st["reachable"]:
        log(f"LM Studio isn't answering at {localllm.base_url()}. Start its server and load a model."); return None
    m = localllm.pick_model(st)
    if not m:
        log("LM Studio is running but no model is loaded."); return None
    ok, need = localllm.fits(m, len(system) + len(user))
    if not ok:
        log(f"{slug[:50]}: needs ~{need:,} tokens of context but {m['id']} has {m['context']:,}; skipped."); return None
    try:
        text, info = localllm.complete(m["id"], system, user, SCHEMA)
    except RuntimeError as e:
        log(f"{slug[:50]}: {e}"); return None
    return text, f"{info['model']} via LM Studio (local)", 0.0


def save(con, slug: str, text: str, by: str) -> str | None:
    """Store one triage answer. Returns the verdict, or None if the reply wasn't usable."""
    try:
        r = json.loads(text)
    except json.JSONDecodeError:
        return None
    if r.get("verdict") not in ("yes", "no", "unsure"):
        return None
    note = {k: r.get(k) for k in ("reason", "defects", "process", "own_experiments", "quote", "page")}
    with con:
        con.execute("UPDATE papers SET triage = ?, triage_by = ?, triage_on = ?, triage_note = ? WHERE slug = ?",
                    (r["verdict"], by, datetime.date.today().isoformat(), json.dumps(note, ensure_ascii=False), slug))
    return r["verdict"]


def to_do(con) -> list[str]:
    """Papers not extracted yet and not triaged yet."""
    return [r[0] for r in con.execute("SELECT slug FROM papers WHERE extracted = 0 AND triage IS NULL ORDER BY slug")]


def worth_extracting(con) -> list[str]:
    """Papers not extracted yet that triage sent on (yes or unsure)."""
    return [r[0] for r in con.execute(
        f"SELECT slug FROM papers WHERE extracted = 0 AND triage IN ({','.join('?' * len(SEND))}) ORDER BY slug", SEND)]


def run(con, slugs: list[str], vocab: Vocab, log=print, backend: str = "claude", progress=None, should_stop=None) -> dict:
    """Triage several papers: several at once with the Claude API, one at a time locally."""
    from . import parallel
    stats = {"yes": 0, "no": 0, "unsure": 0, "failed": 0, "stopped": 0}
    preps = []
    for slug in slugs:
        got = prepare(con, slug, vocab, log)
        if got:
            preps.append((slug, got))
        else:
            stats["failed"] += 1
    if not preps:
        log("Nothing to triage."); return stats
    reply = _claude_reply if backend == "claude" else _lmstudio_reply
    log(f"Triage: {len(preps)} paper(s) with " + (model() if backend == "claude" else "the local model"))
    total = 0.0

    def on_result(item, got):
        nonlocal total
        slug = item[0]
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        verdict = save(con, slug, got[0], got[1]) if got else None
        if verdict:
            total += got[2]
            stats[verdict] += 1
            note = json.loads(con.execute("SELECT triage_note FROM papers WHERE slug = ?", (slug,)).fetchone()[0])
            log(f"{slug[:50]}: {verdict} ({note.get('reason') or ''})"[:220])
        else:
            stats["failed"] += 1
        if progress:
            progress(sum(stats[k] for k in ("yes", "no", "unsure", "failed")), len(preps))

    r = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log), on_result,
                     workers=WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                     item_timeout=600 if backend == "claude" else 3600)
    stats["stopped"] = r["stopped"]
    log(f"Triage done: {stats['yes']} yes, {stats['unsure']} unsure, {stats['no']} no (skip), {stats['failed']} failed"
        + (f", {stats['stopped']} not done (stopped)" if stats["stopped"] else "") + f"; ${total:.3f}")
    return stats
