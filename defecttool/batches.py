"""Extraction through the Message Batches API: half price, results usually within an hour (at most 24 hours).

  submit   sends papers as one batch; a record of it is kept in data/batches/<batch id>.json
  status   how far each open batch has got (read only)
  collect  for batches that have ended: saves each paper's reply and runs the usual checks, as a live
           extraction would
  cancel   stops a batch; papers already finished are still collected

Differences from a live extraction: a batch request can't use streaming or the server-side fallback, so a
paper a safety check declines is reported as declined (extract it live, where the fallback applies).
"""

from __future__ import annotations

import datetime
import json

from . import DATA
from . import extract as ex
from .vocab import Vocab

BATCH_DIR = DATA / "batches"


def _records() -> list[dict]:
    if not BATCH_DIR.exists():
        return []
    return [json.loads(f.read_text()) for f in sorted(BATCH_DIR.glob("msgbatch_*.json"))]


def _write(rec: dict) -> None:
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    (BATCH_DIR / f"{rec['id']}.json").write_text(json.dumps(rec, indent=2))


def open_batches() -> list[dict]:
    """Batches submitted but not yet collected."""
    return [r for r in _records() if r.get("status") != "collected"]


def pending_slugs() -> set[str]:
    """Papers waiting in a defect-extraction batch (equipment batches are separate)."""
    return {slug for r in open_batches() if r.get("kind", "defects") == "defects" for slug in r["papers"].values()}


def _client():
    return ex.client()          # gzip, not brotli: see extract.client()


def _api_errors(log):
    """Run a Batches API call, turning the usual failures into a log line. Returns a decorator-like helper."""
    import anthropic

    def run(fn):
        try:
            return fn()
        except anthropic.AuthenticationError:
            log("The Claude API key was rejected. Check ANTHROPIC_API_KEY in the .env file in the tool folder.")
        except anthropic.RateLimitError:
            log("Rate limited by the API; try again in a minute.")
        except anthropic.APIStatusError as e:
            log(f"API error {e.status_code}: {e.message}")
        except anthropic.APIConnectionError:
            log("Couldn't reach the API (network).")
        return None
    return run


def submit(con, slugs: list[str], vocab: Vocab, log=print) -> str | None:
    """Send papers to the Batches API as one batch. Returns the batch id."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    ex.load_dotenv()
    if not ex.has_credentials():
        log("No Claude API key set up. Create a file called .env in the tool folder containing "
            "ANTHROPIC_API_KEY=your-key (see README).")
        return None
    waiting = pending_slugs()
    requests, papers = [], {}
    for slug in slugs:
        if slug in waiting:
            log(f"{slug[:50]}: already in a batch that hasn't been collected; skipped")
            continue
        prep = ex.prepare(con, slug, vocab, log)
        if not prep:
            continue
        p, system, user = prep
        custom_id = f"paper-{p['id']}"            # custom ids allow only [A-Za-z0-9_-], up to 64 characters
        papers[custom_id] = slug
        requests.append(Request(custom_id=custom_id, params=MessageCreateParamsNonStreaming(
            model=ex.MODEL,
            max_tokens=ex.MAX_TOKENS,               # no HTTP timeout to worry about in a batch
            # identical for every paper: cached, so later requests in the batch read it at a tenth of the price
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": ex.EFFORT, "format": {"type": "json_schema", "schema": ex.DRAFT_SCHEMA}},
        )))
    if not requests:
        log("Nothing to submit."); return None
    tokens, cost = ex.estimate(list(papers.values()))
    # No automatic retries for this one call: if the reply is lost after the API has made the batch, a retry
    # makes a second, duplicate batch (it happened). Better to stop and check the account's batches.
    batch = _api_errors(log)(lambda: _client().with_options(max_retries=0).messages.batches.create(requests=requests))
    if not batch:
        log("No batch was recorded. If the problem was a lost reply, the API may still have made it: "
            "check the open batches (extract --batch-status lists only recorded ones; the Console lists all).")
        return None
    rec = {"id": batch.id, "submitted": datetime.datetime.now().isoformat(timespec="seconds"), "status": "submitted",
           "model": ex.MODEL, "effort": ex.EFFORT, "papers": papers, "estimate_usd": round(cost / 2, 2)}
    _write(rec)
    log(f"Submitted {len(requests)} paper(s) as batch {batch.id} (~{tokens:,} input tokens, about ${cost / 2:.2f} "
        "at batch price). Results usually arrive within an hour (at most 24 h); then press 'Collect batch results'.")
    return batch.id


def status(log=print) -> list[dict]:
    """Ask the API how far each open batch has got. Read only."""
    out = []
    if not open_batches():
        return out
    ex.load_dotenv()
    client = _client()
    for rec in open_batches():
        b = _api_errors(log)(lambda: client.messages.batches.retrieve(rec["id"]))
        if not b:
            continue
        c = b.request_counts
        out.append({"id": rec["id"], "submitted": rec["submitted"], "papers": len(rec["papers"]),
                    "state": b.processing_status, "processing": c.processing, "succeeded": c.succeeded,
                    "errored": c.errored, "canceled": c.canceled, "expired": c.expired,
                    "estimate_usd": rec.get("estimate_usd")})
    return out


def collect(con, vocab: Vocab, log=print) -> dict:
    """Save the results of every open batch that has ended."""
    stats = {"saved": 0, "failed": 0, "still_running": 0}
    batches = open_batches()
    if not batches:
        log("No open batches."); return stats
    ex.load_dotenv()
    client = _client()
    for rec in batches:
        b = _api_errors(log)(lambda: client.messages.batches.retrieve(rec["id"]))
        if not b:
            continue
        if b.processing_status != "ended":
            c = b.request_counts
            stats["still_running"] += 1
            log(f"Batch {rec['id']}: still running ({c.succeeded} of {len(rec['papers'])} papers done so far); "
                "collect again later")
            continue
        outcomes, total = {}, 0.0
        for result in client.messages.batches.results(rec["id"]):
            slug = rec["papers"].get(result.custom_id)
            if not slug:
                continue
            kind = result.result.type
            if kind != "succeeded":
                why = {"errored": f"error ({getattr(result.result.error, 'type', '?')})", "canceled": "canceled",
                       "expired": "expired after 24 h"}.get(kind, kind)
                log(f"{slug[:50]}: not extracted: {why}")
                outcomes[slug] = why; stats["failed"] += 1
                continue
            msg = result.result.message
            if msg.stop_reason == "refusal":
                cat = getattr(getattr(msg, "stop_details", None), "category", None)
                log(f"{slug[:50]}: the model declined this paper ({cat}); extract it live, where the fallback applies")
                outcomes[slug] = "declined"; stats["failed"] += 1
                continue
            if msg.stop_reason == "max_tokens":
                log(f"{slug[:50]}: output was cut off at {ex.MAX_TOKENS} tokens; not saved")
                outcomes[slug] = "cut off"; stats["failed"] += 1
                continue
            if rec.get("kind") == "equipment":           # the separate equipment pass
                from . import equipment
                text, meta, cost = equipment.batch_reply(rec, msg)
                total += cost
                ok = con.execute("SELECT 1 FROM papers WHERE slug = ?", (slug,)).fetchone() and \
                    equipment.save_reply(con, slug, text, meta, f"${cost:.3f} at batch price", log=log, vocab=vocab)
                outcomes[slug] = "saved" if ok else "check failed"
                stats["saved" if ok else "failed"] += 1
                continue
            text = next((blk.text for blk in msg.content if blk.type == "text"), "")
            cost = ex.cost_of(msg.usage) / 2          # batch price
            total += cost
            meta = {"extractor": f"{msg.model} via Claude Batch API", "backend": "claude", "effort": rec.get("effort"),
                    "message_id": getattr(msg, "id", None), "batch_id": rec["id"],
                    "usage": msg.usage.to_dict() if hasattr(msg.usage, "to_dict") else {}, "cost_usd": round(cost, 4)}
            p = con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchone()
            if not p:
                log(f"{slug[:50]}: no longer in the database; reply not saved")
                outcomes[slug] = "paper missing"; stats["failed"] += 1
                continue
            ok = ex.save_reply(con, slug, vocab, p, "claude", text, meta, f"${cost:.2f} at batch price", log=log)
            outcomes[slug] = "saved" if ok else "check failed"
            stats["saved" if ok else "failed"] += 1
        rec.update(status="collected", collected=datetime.datetime.now().isoformat(timespec="seconds"),
                   outcomes=outcomes, cost_usd=round(total, 2))
        _write(rec)
        log(f"Batch {rec['id']}: {sum(v == 'saved' for v in outcomes.values())} of {len(rec['papers'])} papers saved, "
            f"${total:.2f} at batch price")
    return stats


def cancel(batch_id: str, log=print) -> bool:
    rec = next((r for r in open_batches() if r["id"] == batch_id), None)
    if not rec:
        log(f"{batch_id}: not an open batch"); return False
    ex.load_dotenv()
    b = _api_errors(log)(lambda: _client().messages.batches.cancel(batch_id))
    if b:
        log(f"Batch {batch_id}: cancelling; papers already finished can still be collected")
    return bool(b)
