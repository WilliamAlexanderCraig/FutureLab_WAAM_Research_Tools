"""Automatic extraction with the Claude API: paper text -> draft JSON -> the normal check/ingest step.

Credentials: the SDK reads ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN, or an `ant auth login` profile).
You can also put `ANTHROPIC_API_KEY=...` in a `.env` file in this folder (git ignores it).
"""

from __future__ import annotations

import datetime
import json
import os
import re
from pathlib import Path

from . import DRAFT_DIR, ROOT, TEXT_DIR
from . import drafts, ingest
from .refs import reference_section
from .vocab import Vocab

MODEL = "claude-opus-5-5"
EFFORT = "high"                     # extraction is careful reading; Opus 5.5 defaults to medium
MAX_TOKENS = 64000                  # streamed, so no HTTP-timeout concern
PRICE_PER_MTOK = {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20}  # Opus 5.5, USD

# ---------------------------------------------------------------- credentials

_DOTENV_SEEN: dict[Path, int] = {}       # path -> mtime last read: re-read only when the file changes


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader (KEY=value lines); never overrides variables already set. A key added to .env is picked
    up without a restart (the file is read again whenever it changes)."""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return
    if _DOTENV_SEEN.get(path) == mtime:
        return
    _DOTENV_SEEN[path] = mtime
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def has_credentials() -> bool:
    load_dotenv()
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()  # `ant auth login` profile


# ---------------------------------------------------------------- output schema

def _nullable(t: str) -> dict:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


EVIDENCE = {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})}
FACT = _obj({"text": {"type": "string"}, "evidence": EVIDENCE})
DETECTION = _obj({
    "sensor": {"type": "string"},
    "timing": {"type": "string", "enum": sorted(drafts.TIMINGS)},
    "purpose": {"type": "string", "enum": sorted(drafts.PURPOSES)},
    "result": {"type": "string", "enum": sorted(drafts.RESULTS)},
    "signal": {"type": "string"},
    "evidence": EVIDENCE,
})
MITIGATION = _obj({"text": {"type": "string"}, "tested": {"type": "boolean"}, "evidence": EVIDENCE})
EXAMPLE = _obj({
    "defect_type": {"type": "string"},
    "mechanism": _nullable("string"),
    "material": _nullable("string"),
    "material_detail": _nullable("string"),
    "process": _nullable("string"),
    "shielding_gas": _nullable("string"),
    "induced": _nullable("boolean"),
    "defect": {"type": "array", "items": FACT},
    "causes": {"type": "array", "items": FACT},
    "detections": {"type": "array", "items": DETECTION},
    "mitigations": {"type": "array", "items": MITIGATION},
})
DRAFT_SCHEMA = _obj({
    "paper": _obj({
        "title": {"type": "string"},
        "authors": {"type": "array", "items": {"type": "string"}},
        "year": _nullable("integer"),
        "doi": _nullable("string"),
        "pdf_file": {"type": "string"},
        "paper_type": {"type": "string", "enum": sorted(drafts.PAPER_TYPES)},
    }),
    "examples": {"type": "array", "items": EXAMPLE},
})


def local_schema() -> dict:
    """DRAFT_SCHEMA plus limits a local model's constrained decoding enforces as it writes: a quote can't run past
    ~30 words, and every fact needs one to three quotes. (Claude's structured outputs don't take length limits;
    the claim checker enforces them there.)"""
    import copy
    s = copy.deepcopy(DRAFT_SCHEMA)
    ev = {"type": "array", "minItems": 1, "maxItems": 3,
          "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 25, "maxLength": 220}})}
    ex = s["properties"]["examples"]["items"]["properties"]
    for key in ("defect", "causes", "detections", "mitigations"):
        ex[key]["items"]["properties"]["evidence"] = ev
    return s


# ---------------------------------------------------------------- the call

def paper_text(slug: str) -> str:
    """The paper's page-marked text, without its reference list (saves tokens; refs aren't evidence)."""
    text = (TEXT_DIR / f"{slug}.txt").read_text()
    refs = reference_section(text)
    if refs and len(refs) < len(text) * 0.6:
        text = text[: len(text) - len(refs)]
        text = re.sub(r"(?is)\s*(references|bibliography)[\s:]*$", "\n", text)  # drop the leftover heading
    return text


def estimate(slugs: list[str]) -> tuple[int, float]:
    """Rough token count (chars / 4) and cost, assuming ~8k output tokens per paper."""
    tokens = sum(len(paper_text(s)) // 4 for s in slugs)
    cost = tokens / 1e6 * PRICE_PER_MTOK["input"] + len(slugs) * 8000 / 1e6 * PRICE_PER_MTOK["output"]
    return tokens, cost


def client():
    """The Claude API client. It asks for gzip-compressed replies, not brotli: this Python's brotli package
    (brotlipy 0.7) is too old for the HTTP library the SDK uses, and every brotli-compressed reply then fails
    as a "connection error". Streamed replies (live extraction) aren't compressed, which is why only the
    Batches API calls were hit."""
    import anthropic
    return anthropic.Anthropic(default_headers={"Accept-Encoding": "gzip, deflate"})


def call_claude(system: str, user: str):
    client_ = client()
    with client_.beta.messages.stream(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        # Instructions are identical for every paper, so cache them; only the paper text changes.
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": user}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": DRAFT_SCHEMA}},
        # If a safety classifier declines, re-run on a fallback model inside the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    ) as stream:
        return stream.get_final_message()


def cost_of(usage) -> float:
    g = lambda k: getattr(usage, k, 0) or 0
    return (g("input_tokens") * PRICE_PER_MTOK["input"] + g("output_tokens") * PRICE_PER_MTOK["output"]
            + g("cache_creation_input_tokens") * PRICE_PER_MTOK["cache_write"]
            + g("cache_read_input_tokens") * PRICE_PER_MTOK["cache_read"]) / 1e6


BACKENDS = {"claude": "Claude API (claude-opus-5-5)", "lmstudio": "Local LLM (LM Studio)"}


def _claude_reply(system: str, user: str, slug: str, log):
    """Returns (reply text, meta dict, summary) or None after logging why."""
    import anthropic

    if not has_credentials():
        log("No Claude API key set up. Create a file called .env in the tool folder containing "
            "ANTHROPIC_API_KEY=your-key (see README).")
        return None
    log(f"{slug[:50]}: sending to {MODEL} (~{len(user) // 4:,} tokens)…")
    try:
        msg = call_claude(system, user)
    except anthropic.AuthenticationError:
        log("The Claude API key was rejected. Check ANTHROPIC_API_KEY in the .env file in the tool folder.")
        return None
    except TypeError as e:  # the SDK raises this when no credentials resolve at all
        if "authentication" not in str(e).lower():
            raise
        log("No Claude API credentials found. Add ANTHROPIC_API_KEY to the .env file in the tool folder.")
        return None
    except anthropic.RateLimitError:
        log(f"{slug[:50]}: rate limited by the API; try again in a minute."); return None
    except anthropic.APIStatusError as e:
        log(f"{slug[:50]}: API error {e.status_code}: {e.message}"); return None
    except anthropic.APIConnectionError:
        log(f"{slug[:50]}: couldn't reach the API (network)."); return None
    if msg.stop_reason == "refusal":
        log(f"{slug[:50]}: the model declined this paper ({getattr(msg.stop_details, 'category', None)})."); return None
    if msg.stop_reason == "max_tokens":
        log(f"{slug[:50]}: output was cut off at {MAX_TOKENS} tokens; not saved."); return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    cost = cost_of(msg.usage)
    meta = {"extractor": f"{msg.model} via Claude API", "backend": "claude", "effort": EFFORT,
            "message_id": getattr(msg, "id", None),
            "usage": msg.usage.to_dict() if hasattr(msg.usage, "to_dict") else {}, "cost_usd": round(cost, 4)}
    summary = f"${cost:.2f}, cache read {getattr(msg.usage, 'cache_read_input_tokens', 0) or 0:,} tokens"
    return text, meta, summary


def _lmstudio_reply(system: str, user: str, slug: str, log):
    from . import localllm

    load_dotenv()
    st = localllm.status()
    if not st["reachable"]:
        log(f"LM Studio isn't answering at {localllm.base_url()}. Start its server (Developer tab → Start Server, "
            "or `lms server start`) and load a model.")
        return None
    model = localllm.pick_model(st)
    if not model:
        log("LM Studio is running but no model is loaded. Load one in LM Studio (or set LMSTUDIO_MODEL in .env).")
        return None
    # local models get extra help: the category guide and worked examples (see localprompt.py)
    from . import localprompt
    guided = os.environ.get("LMSTUDIO_GUIDE", "1") != "0"
    system = localprompt.augment(system, slug)
    ok, need = localllm.fits(model, len(system) + len(user))
    if not ok:
        log(f"{slug[:50]}: needs ~{need:,} tokens of context but {model['id']} is loaded with "
            f"{model['context']:,}. Reload it with a longer context length in LM Studio; skipped.")
        return None
    log(f"{slug[:50]}: sending to local model {model['id']} (~{need - localllm.OUTPUT_RESERVE:,} tokens; "
        "this can take several minutes)…")
    try:
        text, info = localllm.complete(model["id"], system, user, local_schema())
    except localllm.OutputLimit as e:
        mark_local_limit(slug, e.text, model["id"])
        log(f"{slug[:50]}: {e}; cut-off reply kept in data/reports/{slug}.{CUTOFF_SUFFIX}"); return None
    except RuntimeError as e:
        log(f"{slug[:50]}: {e}"); return None
    meta = {"extractor": f"{info['model']} via LM Studio (local)", "backend": "lmstudio",
            "guide": "category guide + worked examples" if guided else "none",
            "usage": {k: info[k] for k in ("prompt_tokens", "completion_tokens")},
            "seconds": info["seconds"], "cost_usd": 0.0}
    return text, meta, f"local, {info['seconds'] / 60:.1f} min"


CUTOFF_SUFFIX = "lmstudio-cutoff.txt"     # data/reports/<slug>.lmstudio-cutoff.txt: the local model ran out of output


def mark_local_limit(slug: str, text: str, model_id: str = "") -> None:
    """Keep a cut-off local reply. Its file also marks the paper: local runs skip it from then on (it would most
    likely loop again and waste minutes), and the Add papers page offers to extract it with Claude instead."""
    from . import REPORT_DIR
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    head = f"# {datetime.datetime.now():%Y-%m-%d %H:%M} {model_id}: reply cut off at the output limit\n"
    (REPORT_DIR / f"{slug}.{CUTOFF_SUFFIX}").write_text(head + (text or ""))


def hit_local_limit(slug: str) -> bool:
    from . import REPORT_DIR
    return (REPORT_DIR / f"{slug}.{CUTOFF_SUFFIX}").exists()


def _archive_previous(slug: str) -> None:
    """Keep the old draft and its judge verdicts when a paper is re-extracted, so backends can be compared."""
    from . import support
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    for src in (DRAFT_DIR / f"{slug}.json", support.SUPPORT_DIR / f"{slug}.json"):
        if src.exists():
            dest = src.parent / "archive" / f"{slug}.{stamp}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dest)  # verdicts are keyed by fact position, so they must not carry over to a new draft


def prepare(con, slug: str, vocab: Vocab, log=print):
    """(paper row, system prompt, user message) for one paper, or None (after logging why) if it isn't in the
    database or has no readable text: a scan that OCR hasn't read would only get an empty "no defects" answer."""
    from .ocr import THIN_PAPER
    p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
    if not p:
        log(f"{slug}: not in the database")
        return None
    if not (TEXT_DIR / f"{slug}.txt").exists() or len(paper_text(slug).strip()) < THIN_PAPER:
        log(f"{slug[:50]}: no readable text (a scanned PDF?); not sent. Use 'Read scanned pages (OCR)' on its page first.")
        return None
    system = drafts.build_prompt(vocab, "(given in the user message)")
    user = f"PDF file: {p['pdf_file']}\n\nPaper text:\n\n{paper_text(slug)}"
    return p, system, user


def extract_paper(con, slug: str, vocab: Vocab, log=print, backend: str = "claude") -> bool:
    """Run one paper through an LLM, save the draft, and ingest it (quote + support checks)."""
    if backend not in BACKENDS:
        log(f"unknown backend {backend!r}"); return False
    prep = prepare(con, slug, vocab, log)
    if not prep:
        return False
    p, system, user = prep
    got = (_claude_reply if backend == "claude" else _lmstudio_reply)(system, user, slug, log)
    if not got:
        return False
    return save_reply(con, slug, vocab, p, backend, *got, log=log)


def save_reply(con, slug: str, vocab: Vocab, p, backend: str, text: str, meta: dict, summary: str, log=print) -> bool:
    """Database side of an extraction: keep the raw reply, check its shape, save the draft and ingest it."""
    # Keep the raw reply before doing anything else with it, so a later error can't lose the result.
    from . import REPORT_DIR
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"{slug}.{backend}-reply.json").write_text(text)
    try:
        draft = json.loads(text)
    except json.JSONDecodeError:
        log(f"{slug[:50]}: reply wasn't valid JSON; raw reply kept in data/reports/{slug}.{backend}-reply.json")
        return False
    errors = drafts.structure_errors(draft) if isinstance(draft, dict) and isinstance(draft.get("paper"), dict) \
        else ["reply isn't a draft object"]
    if errors:
        log(f"{slug[:50]}: reply doesn't match the draft format ({errors[0]}); not saved.")
        return False

    # Trust the database for bibliographic details; keep the model's paper_type judgement.
    draft["paper"].update({
        "title": p["title"], "authors": json.loads(p["authors"] or "[]") or draft["paper"].get("authors") or [],
        "year": p["year"] or draft["paper"].get("year"), "doi": p["doi"] or draft["paper"].get("doi"),
        "pdf_file": p["pdf_file"]})
    draft["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    _archive_previous(slug)
    DRAFT_DIR.mkdir(parents=True, exist_ok=True)
    (DRAFT_DIR / f"{slug}.json").write_text(json.dumps(draft, indent=2, ensure_ascii=False))

    report, checks, structure = ingest.ingest(con, slug, vocab)
    if structure:
        log(f"{slug[:50]}: draft saved but has {len(structure)} structure errors; see data/reports/{slug}.md")
        return False
    v = sum(c.status == "verified" for c in checks)
    fl = sum(c.status == "flagged" for c in checks)
    sk = sum(c.status == "skipped" for c in checks)
    log(f"{slug[:50]}: {v + fl} defect example(s), {v} verified, {fl} flagged"
        + (f", {sk} skipped as outside wire-fed scope" if sk else "") + f" ({summary})")
    return True


WORKERS = 4   # papers sent to Claude at once (EXTRACT_WORKERS in .env to change)


def extract_many(con, slugs: list[str], vocab: Vocab, log=print, backend: str = "claude", workers: int | None = None,
                 progress=None, should_stop=None) -> dict:
    """Extract several papers. With the Claude API, several are in flight at once (the API calls run in
    threads; saving and checking each result happens here, one at a time, as it arrives). The first paper
    goes alone so the shared instructions are cached before the rest start. A local LLM runs one at a time."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    load_dotenv()
    stats = {"done": 0, "failed": 0, "stopped": 0}
    preps = []
    if backend == "lmstudio" and len(slugs) > 1:
        skip = [s for s in slugs if hit_local_limit(s)]
        if skip:
            log(f"Skipping {len(skip)} paper(s) the local model ran out of output on before (they're offered for "
                f"Claude on the Add papers page): " + ", ".join(s[:40] for s in skip))
            slugs = [s for s in slugs if s not in skip]
    for slug in slugs:
        prep = prepare(con, slug, vocab, log)
        if prep:
            preps.append((slug, prep))
        else:
            stats["failed"] += 1
    if backend != "claude":
        workers = 1
    workers = max(1, min(workers or int(os.environ.get("EXTRACT_WORKERS", WORKERS)), len(preps) or 1))
    if backend == "claude" and not has_credentials():
        _claude_reply("", "", "", log)        # logs the "no key" message
        return stats | {"failed": len(preps)}
    reply = _claude_reply if backend == "claude" else _lmstudio_reply

    def save(slug, p, got):
        ok = bool(got) and save_reply(con, slug, vocab, p, backend, *got, log=log)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    queue = list(preps)
    if workers > 1 and len(queue) > 1:            # warm the prompt cache with one paper first
        slug, (p, system, user) = queue.pop(0)
        save(slug, p, reply(system, user, slug, log))
        log(f"Sending the other {len(queue)} papers, {workers} at a time")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(reply, system, user, slug, log): (slug, p) for slug, (p, system, user) in queue}
        for fut in as_completed(futures):
            slug, p = futures[fut]
            if fut.cancelled():                   # after Stop: never sent, nothing to save
                continue
            try:
                got = fut.result()
            except Exception as e:                # one bad paper shouldn't stop the rest
                log(f"{slug[:50]}: error: {e!r}")
                got = None
            save(slug, p, got)
            if should_stop and should_stop():
                cancelled = sum(f.cancel() for f in futures)
                stats["stopped"] = cancelled
                log(f"Stopping: {cancelled} paper(s) not sent; papers already sent finish first (they're paid for)")
                should_stop = None                # keep saving the ones in flight
    log(f"Extraction finished: {stats['done']} done, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent" if stats["stopped"] else ""))
    return stats
