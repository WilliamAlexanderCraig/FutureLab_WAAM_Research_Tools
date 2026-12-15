"""Second opinion: a second model checks what the first one extracted from a paper. Two ways:

check  The second model reads the paper together with the first model's defect examples. For every fact it finds
       the place in the paper itself and says confirmed / partly / wrong / not found, quoting the paper; for every
       example, whether the paper really observed it (not just mentioned it); and it lists defects the first model
       missed. Its quotes are checked against the paper like any other, so a "confirmed" it can't back with a real
       quote is shown as such.

blind  The second model extracts the paper from scratch, without seeing the first answer (same instructions as a
       normal extraction). A script lines the two answers up: examples by defect type (and material), detections by
       sensor, the other facts by their wording and quotes. What only one of them found is a disagreement.
       Optionally a judge model (a third local model, or Claude) then reads the paper for just those points, with
       the same check as above, without being told which reader wrote which.

Nothing here changes the draft, the examples in the database or the judge verdicts in data/support: results go to
data/crosscheck/<slug>.json and a summary row in the crosschecks table.

When a local model is used, it is made the only one loaded in LM Studio (two large models at once can run the Mac
out of memory), and the model that was loaded before is put back at the end.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import DATA, DRAFT_DIR
from . import extract as ex
from .drafts import FACT_LISTS, structure_errors
from .support import fact_key
from .verify import check_quote, compact
from .vocab import Vocab

CROSS_DIR = DATA / "crosscheck"
MODES = {"check": "Check the first answer", "blind": "Extract again without seeing it, then compare"}
VERDICTS = ["confirmed", "partly", "wrong", "not_found"]
CLAUDE_MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
MAX_PARALLEL = 8        # papers at once in one run
CONTEXTS = (65536, 131072, 262144)   # what a local model can be loaded with for a run
_SAVE_LOCK = threading.Lock()
CLAUDE_PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.00, 20.00)}   # USD per million in, out
STATUS_LABELS = {"confirmed": "confirmed", "confirmed_unquoted": "confirmed, no quote", "partly": "partly right",
                 "wrong": "wrong", "not_found": "not found", "no_answer": "no answer"}


def is_claude(model: str | None) -> bool:
    return bool(model) and model.startswith("claude-")


# ---------------------------------------------------------------- the first answer

def load_draft(slug: str) -> dict | None:
    path = DRAFT_DIR / f"{slug}.json"
    return json.loads(path.read_text()) if path.exists() else None


def signature(draft: dict) -> str:
    """Identifies the draft that was checked, so a re-extraction shows the second opinion as out of date."""
    return hashlib.sha1(json.dumps(draft.get("examples", []), sort_keys=True).encode()).hexdigest()[:12]


def extractor_model(draft: dict) -> str:
    """The model id that wrote a draft, from its _meta ("google/gemma-4-26b-a4b via LM Studio (local)")."""
    return ((draft.get("_meta") or {}).get("extractor") or "").split(" via ")[0].strip()


def claim(list_name: str, fact: dict) -> str:
    if list_name == "detections":
        return (f"{fact.get('sensor')} {fact.get('result')} the defect ({fact.get('timing')}, {fact.get('purpose')})"
                + (f": {fact['signal']}" if fact.get("signal") else ""))
    if list_name == "mitigations":
        return (fact.get("text") or "") + (" (tested in the paper)" if fact.get("tested") else " (suggested only)")
    return fact.get("text") or ""


def header(e: dict) -> str:
    bits = [f"material: {e.get('material') or '?'}" + (f" ({e['material_detail']})" if e.get("material_detail") else ""),
            f"process: {e.get('process') or '?'}"]
    if e.get("mechanism"):
        bits.append(f"mechanism: {e['mechanism']}")
    if e.get("induced") is not None:
        bits.append("made on purpose" if e["induced"] else "arose naturally")
    return f"{e.get('defect_type')}; " + "; ".join(bits)


def facts_of(draft: dict, prefix: str = "") -> list[tuple[str, str, int, str, dict]]:
    """(key, list name, example number, claim, fact) for every fact; keys are support.fact_key, plus a prefix."""
    out = []
    for i, e in enumerate(draft.get("examples", []), start=1):
        for list_name in FACT_LISTS:
            for j, f in enumerate(e.get(list_name) or [], start=1):
                out.append((prefix + fact_key(i, list_name, j), list_name, i, claim(list_name, f), f))
    return out


# ---------------------------------------------------------------- the check prompt (also used by the judge)

CHECK_SYSTEM = """You are checking notes that another reader made on a research paper about wire-arc additive
manufacturing (WAAM). The notes list the defects the paper itself observed ("examples"), each with facts: what the
defect was, its causes, how it was detected and how it was mitigated. {WHO}

Check every fact (each has a key such as ex1.causes.2) against the paper:
- Find the place in the paper that says it yourself. Don't rely on the quote the notes give: check that the paper
  really says what the claim says, about this paper's own work.
- verdict:
  - confirmed: the paper says this about its own work.
  - partly: right in part; put what the paper actually says in "correction".
  - wrong: the paper says something different; put what it says in "correction".
  - not_found: you can't find it in this paper, or the paper only says it about other studies (introduction,
    literature review).
- For a detection, check the sensor, when it measured (in_situ = while the arc was on, between_layers = during the
  build with the arc off, post_print = on the finished part), whether it detected or only characterised the
  defect, and whether it found it (detected / partial / missed).
- evidence: one or two quotes from the paper that back your verdict, copied word for word as printed (6 to 30
  words, typos included, no "..."), each with the page number from the === PAGE n === markers. No quote for
  not_found.
- reason: one short sentence. correction: empty unless the verdict is partly or wrong.

Check every example too (keys such as ex1):
- observed: yes if this paper's own experiments produced or examined this defect; no if the paper only mentions it
  (introduction, literature review, other studies); unsure.
- labels: right if the defect type, material and process are right; wrong if one is wrong (say which in "note");
  unsure.
{MISSED}
Judge meaning, not wording: a fact worded differently from the paper is still confirmed if it says the same thing.
Answer every key."""

CHECK_WHO = "The other reader may have made mistakes: facts the paper doesn't state, findings from other studies " \
            "taken as this paper's, the wrong sensor, timing or result, or defects missed altogether."
JUDGE_WHO = "Two readers made notes on this paper and disagreed. Below are only the points one of them noted and " \
            "the other didn't (or noted differently). Each may be right or wrong."
MISSED_TEXT = """
Then, under "missed", list any defect this paper observed in its own work that the notes leave out entirely, with
a quote. Leave it empty if there is none. Don't list defects the paper only mentions from other studies.
"""


def notes_text(groups: list[tuple[str, str, list[tuple[str, str, dict]]]]) -> str:
    """groups: (example key, example header, [(fact key, claim, fact)]) -> the notes as the checker sees them."""
    lines = []
    for gkey, head, facts in groups:
        lines.append(f"## {gkey}: {head}")
        for key, text, f in facts:
            lines.append(f"- {key}: {text}")
            for e in f.get("evidence") or []:
                lines.append(f"  cited p{e.get('page')}: \"{e.get('quote')}\"")
        lines.append("")
    return "\n".join(lines) if lines else "(The notes list no defect examples for this paper.)"


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def check_schema(fact_keys: list[str], example_keys: list[str], missed: bool = True, local: bool = True) -> dict:
    quote = {"type": "string", "minLength": 25, "maxLength": 220} if local else {"type": "string"}
    evidence = {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": quote})}
    if local:
        evidence["maxItems"] = 2
    props = {}
    if fact_keys:
        facts = {"type": "array", "items": _obj({
            "key": {"type": "string", "enum": fact_keys}, "verdict": {"type": "string", "enum": VERDICTS},
            "reason": {"type": "string"}, "correction": {"type": "string"}, "evidence": evidence})}
        if local:
            facts["minItems"] = facts["maxItems"] = len(fact_keys)
        props["facts"] = facts
    if example_keys:
        exs = {"type": "array", "items": _obj({
            "example": {"type": "string", "enum": example_keys},
            "observed": {"type": "string", "enum": ["yes", "no", "unsure"]},
            "labels": {"type": "string", "enum": ["right", "wrong", "unsure"]}, "note": {"type": "string"}})}
        if local:
            exs["minItems"] = exs["maxItems"] = len(example_keys)
        props["examples"] = exs
    if missed:
        m_ev = dict(evidence, minItems=1) if local else evidence
        props["missed"] = {"type": "array", "items": _obj({"defect_type": {"type": "string"},
                                                           "what": {"type": "string"}, "evidence": m_ev})}
    return _obj(props)


def score_check(reply: dict, fact_keys: list[str], example_keys: list[str], pages: dict[int, str]) -> dict:
    """The checker's answer with its quotes checked: facts {key: {...status}}, examples {key: {...}}, missed [...]."""
    cp = {p: compact(t) for p, t in pages.items()}

    def quotes(ev):
        out = []
        for e in ev or []:
            if not isinstance(e, dict) or not e.get("quote"):
                continue
            try:
                c = check_quote(pages, cp, int(e.get("page") or 0), e["quote"])
            except (TypeError, ValueError):
                continue
            out.append({"page": c.found_page or c.page, "quote": e["quote"], "found": c.result != "not_found"})
        return out

    facts = {}
    for f in reply.get("facts") or []:
        k = f.get("key")
        if k not in fact_keys or k in facts or f.get("verdict") not in VERDICTS:
            continue
        ev = quotes(f.get("evidence"))
        status = f["verdict"]
        if status == "confirmed" and not any(e["found"] for e in ev):
            status = "confirmed_unquoted"
        facts[k] = {"verdict": f["verdict"], "status": status, "reason": (f.get("reason") or "").strip(),
                    "correction": (f.get("correction") or "").strip(), "evidence": ev}
    for k in fact_keys:
        facts.setdefault(k, {"verdict": None, "status": "no_answer", "reason": "", "correction": "", "evidence": []})
    examples = {}
    for e in reply.get("examples") or []:
        if e.get("example") in example_keys and e["example"] not in examples:
            examples[e["example"]] = {"observed": e.get("observed"), "labels": e.get("labels"),
                                      "note": (e.get("note") or "").strip()}
    missed = [{"defect_type": (m.get("defect_type") or "").strip(), "what": (m.get("what") or "").strip(),
               "evidence": quotes(m.get("evidence"))} for m in reply.get("missed") or [] if m.get("defect_type")]
    return {"facts": facts, "examples": examples, "missed": missed}


def check_counts(scored: dict) -> dict:
    c = {s: 0 for s in STATUS_LABELS}
    for f in scored["facts"].values():
        c[f["status"]] += 1
    c["facts"] = len(scored["facts"])
    c["not_observed"] = sum(e["observed"] == "no" for e in scored["examples"].values())
    c["wrong_labels"] = sum(e["labels"] == "wrong" for e in scored["examples"].values())
    c["missed"] = sum(any(q["found"] for q in m["evidence"]) for m in scored.get("missed", []))
    return c


# ---------------------------------------------------------------- comparing two blind answers

STOP = set("the a an of in on at to and or for with by from as is are was were be been this that these those it its "
           "which during after before than then into using used use due their there such can not no also more less "
           "between both each other".split())


def stems(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in STOP}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _canon(vocab: Vocab, kind: str, value) -> str:
    return (vocab.canonical(kind, value) or str(value or "")).strip().lower()


def fact_similarity(list_name: str, fa: dict, fb: dict, vocab: Vocab) -> float:
    """How alike two facts are, 0..1. Detections: the same sensor. Others: the same quote, or similar wording."""
    if list_name == "detections":
        return 1.0 if _canon(vocab, "sensor", fa.get("sensor")) == _canon(vocab, "sensor", fb.get("sensor")) else 0.0
    qa = [compact(e.get("quote", "")) for e in fa.get("evidence") or []]
    qb = [compact(e.get("quote", "")) for e in fb.get("evidence") or []]
    for x in qa:
        for y in qb:
            if x and y and (x in y or y in x or shared_run(x, y) >= 40 or jaccard(stems(x), stems(y)) >= 0.6):
                return 1.0
    words = jaccard(stems(fa.get("text")), stems(fb.get("text")))
    quotes = jaccard(stems(" ".join(e.get("quote", "") for e in fa.get("evidence") or [])),
                     stems(" ".join(e.get("quote", "") for e in fb.get("evidence") or [])))
    return max(words, quotes * 0.9)


def shared_run(a: str, b: str) -> int:
    """Length of the longest stretch two (compacted) quotes share: overlapping quotes of one sentence share a lot."""
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b)).size


MATCH_AT = 0.3          # facts at least this alike count as the same fact


def _greedy(scores: list[tuple[float, int, int]], at: float) -> list[tuple[int, int, float]]:
    used_a, used_b, out = set(), set(), []
    for s, i, j in sorted(scores, reverse=True):
        if s >= at and i not in used_a and j not in used_b:
            used_a.add(i); used_b.add(j); out.append((i, j, round(s, 2)))
    return out


DETECTION_FIELDS = ("timing", "purpose", "result")
EXAMPLE_FIELDS = (("material", "material"), ("process", "process"), ("shielding_gas", None), ("induced", None))


def compare(a: dict, b: dict, vocab: Vocab) -> dict:
    """Line up two drafts of one paper. Keys of the first are fact keys (ex1.causes.2), of the second b:ex1.causes.2."""
    ea, eb = a.get("examples") or [], b.get("examples") or []

    def lists_alike(x, y):
        n = sum(len(x.get(l) or []) + len(y.get(l) or []) for l in FACT_LISTS) or 1
        hit = sum(1 for l in FACT_LISTS for fx in x.get(l) or [] for fy in y.get(l) or []
                  if fact_similarity(l, fx, fy, vocab) >= MATCH_AT)
        return min(1.0, 2 * hit / n)

    scores = []
    for i, x in enumerate(ea, start=1):
        for j, y in enumerate(eb, start=1):
            if _canon(vocab, "defect", x.get("defect_type")) != _canon(vocab, "defect", y.get("defect_type")):
                continue
            same_mat = _canon(vocab, "material", x.get("material")) == _canon(vocab, "material", y.get("material"))
            scores.append((1 + same_mat + lists_alike(x, y), i, j))
    pairs = _greedy(scores, 1)
    out, c = [], {"agreed": 0, "only_a": 0, "only_b": 0, "differ": 0}
    for i, j, _ in sorted(pairs):
        x, y = ea[i - 1], eb[j - 1]
        fields = {}
        for field, kind in EXAMPLE_FIELDS:
            va, vb = x.get(field), y.get(field)
            same = (compact(_canon(vocab, kind, va)) == compact(_canon(vocab, kind, vb))) if kind else \
                (compact(str(va)) == compact(str(vb)) if va is not None and vb is not None else True)
            if not same:
                fields[field] = [va, vb]
        lists = {}
        for l in FACT_LISTS:
            fx, fy = x.get(l) or [], y.get(l) or []
            matched = _greedy([(fact_similarity(l, p, q, vocab), m, n) for m, p in enumerate(fx, 1)
                               for n, q in enumerate(fy, 1)], MATCH_AT)
            agreed, differ = [], []
            for m, n, s in matched:
                ka, kb = fact_key(i, l, m), "b:" + fact_key(j, l, n)
                diff = {f: [fx[m - 1].get(f), fy[n - 1].get(f)] for f in DETECTION_FIELDS
                        if l == "detections" and fx[m - 1].get(f) != fy[n - 1].get(f)}
                (differ if diff else agreed).append([ka, kb, s] + ([diff] if diff else []))
            only_a = [fact_key(i, l, m) for m in range(1, len(fx) + 1) if m not in {p[0] for p in matched}]
            only_b = ["b:" + fact_key(j, l, n) for n in range(1, len(fy) + 1) if n not in {p[1] for p in matched}]
            lists[l] = {"agreed": agreed, "differ": differ, "only_a": only_a, "only_b": only_b}
            c["agreed"] += len(agreed); c["differ"] += len(differ); c["only_a"] += len(only_a); c["only_b"] += len(only_b)
        out.append({"a": i, "b": j, "defect": x.get("defect_type"), "fields": fields, "lists": lists})
    for i, x in enumerate(ea, start=1):
        if i not in {p[0] for p in pairs}:
            keys = [k for k, *_ in facts_of({"examples": [x]})]
            keys = [k.replace("ex1.", f"ex{i}.", 1) for k in keys]
            out.append({"a": i, "b": None, "defect": x.get("defect_type"), "fields": {}, "only_a": keys})
            c["only_a"] += len(keys)
    for j, y in enumerate(eb, start=1):
        if j not in {p[1] for p in pairs}:
            keys = ["b:" + k.replace("ex1.", f"ex{j}.", 1) for k, *_ in facts_of({"examples": [y]})]
            out.append({"a": None, "b": j, "defect": y.get("defect_type"), "fields": {}, "only_b": keys})
            c["only_b"] += len(keys)
    total = c["agreed"] + c["differ"] + c["only_a"] + c["only_b"]
    a_facts, b_facts = len(facts_of(a)), len(facts_of(b))
    both = c["agreed"] + c["differ"]
    c.update(examples_a=len(ea), examples_b=len(eb), examples_matched=len(pairs), a_facts=a_facts, b_facts=b_facts,
             a_found_by_b=round(both / a_facts, 2) if a_facts else None, b_found_by_a=round(both / b_facts, 2) if b_facts else None,
             agreement=round((c["agreed"] + 0.5 * c["differ"]) / total, 2) if total else (1.0 if not ea and not eb else 0.0))
    return {"examples": out, "counts": c}


def disputed(cmp: dict, a: dict, b: dict) -> tuple[list, list[str], list[str]]:
    """What the judge reads: (groups for notes_text, fact keys, example keys), with neutral labels: the judge sees
    "ex1", "ex2", ... numbered afresh, so it can't tell which reader wrote what. `labels` maps them back."""
    by_key = {k: (l, f, e) for d, p in ((a, ""), (b, "b:")) for k, l, e, _, f in facts_of(d, p)}
    groups, fact_keys, example_keys, labels = [], [], [], {}
    for n, row in enumerate(cmp["examples"], start=1):
        src = a["examples"][row["a"] - 1] if row["a"] else b["examples"][row["b"] - 1]
        keys = list(row.get("only_a", [])) + list(row.get("only_b", []))
        for l in (row.get("lists") or {}).values():
            keys += l["only_a"] + l["only_b"] + [k for d in l["differ"] for k in d[:2]]
        if not keys:
            continue
        gkey = f"ex{n}"
        facts = []
        for m, k in enumerate(keys, start=1):
            l, f, _ = by_key[k]
            nk = f"{gkey}.{l}.{m}"
            labels[nk] = k
            facts.append((nk, claim(l, f), f))
            fact_keys.append(nk)
        if row["a"] is None or row["b"] is None:       # one reader's example only: was it really observed?
            labels[gkey] = ("ex%d" % row["a"]) if row["a"] else ("b:ex%d" % row["b"])
            example_keys.append(gkey)
        groups.append((gkey, header(src), facts))
    return groups, fact_keys, example_keys, labels


def judge_counts(cmp: dict, judged: dict) -> dict:
    """Of what only one reader found, how much the judge confirmed."""
    c = {"a_confirmed": 0, "a_rejected": 0, "b_confirmed": 0, "b_rejected": 0, "unclear": 0}
    open_keys = set()
    for row in cmp["examples"]:
        open_keys |= set(row.get("only_a", [])) | set(row.get("only_b", []))
        for l in (row.get("lists") or {}).values():
            open_keys |= set(l["only_a"]) | set(l["only_b"]) | {k for d in l["differ"] for k in d[:2]}
    for k, v in judged["facts"].items():
        if k not in open_keys:                  # agreed after all (e.g. the comparison was redone)
            continue
        side = "b" if k.startswith("b:") else "a"
        if v["status"] in ("confirmed", "partly"):
            c[f"{side}_confirmed"] += 1
        elif v["status"] in ("wrong", "not_found"):
            c[f"{side}_rejected"] += 1
        else:
            c["unclear"] += 1
    return c


# ---------------------------------------------------------------- calling a model

def _local(system: str, user: str, slug: str, log, model_id: str, schema: dict):
    from . import localllm
    st = localllm.status()
    m = next((x for x in st["loaded"] if x["id"] == model_id), None) or {"id": model_id, "context": None}
    ok, need = localllm.fits(m, len(system) + len(user))
    if not ok:
        log(f"{slug[:50]}: needs ~{need:,} tokens of context but {model_id} has {m['context']:,}; skipped.")
        return None
    try:
        text, info = localllm.complete(model_id, system, user, schema)
    except localllm.OutputLimit:
        log(f"{slug[:50]}: the reply hit the output limit (the model was probably repeating itself); skipped.")
        return None
    except RuntimeError as e:
        if "Context size has been exceeded" in str(e):
            raise ContextFull(str(e))
        log(f"{slug[:50]}: {e}"); return None
    return text, {"model": info["model"], "seconds": info["seconds"], "cost_usd": 0.0}


def _claude(system: str, user: str, slug: str, log, model_id: str, schema: dict, max_tokens: int = 32000):
    import anthropic
    from .triage import call_with_retry
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder."); return None
    t0 = time.time()

    def call():
        with ex.client().messages.stream(
                model=model_id, max_tokens=max_tokens,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user}],
                output_config={"format": {"type": "json_schema", "schema": schema}}) as stream:
            return stream.get_final_message()
    try:
        msg = call_with_retry(call, slug, log)
    except anthropic.APIError as e:
        log(f"{slug[:50]}: Claude API error: {getattr(e, 'message', e)}"); return None
    if msg.stop_reason in ("refusal", "max_tokens"):
        log(f"{slug[:50]}: no answer ({msg.stop_reason})."); return None
    pin, pout = CLAUDE_PRICES.get(model_id, (4.0, 20.0))
    u = msg.usage
    cost = ((u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0)) * pin
            + u.output_tokens * pout) / 1e6
    return next((b.text for b in msg.content if b.type == "text"), ""), \
        {"model": msg.model, "seconds": round(time.time() - t0, 1), "cost_usd": round(cost, 4)}


def ask(system, user, slug, log, model_id, local_schema, claude_schema):
    """(parsed JSON, info) or None."""
    got = _claude(system, user, slug, log, model_id, claude_schema) if is_claude(model_id) else \
        _local(system, user, slug, log, model_id, local_schema)
    if not got:
        return None
    try:
        return json.loads(got[0]), got[1]
    except json.JSONDecodeError:
        log(f"{slug[:50]}: the reply wasn't valid JSON; skipped."); return None


def estimate(slugs: list[str], model_id: str, mode: str, judge: str | None = None) -> dict:
    """Tokens and (for Claude) dollars."""
    tokens = sum(len(ex.paper_text(s)) // 4 for s in slugs if (ex.TEXT_DIR / f"{s}.txt").exists())
    cost = 0.0
    out_per = 8000 if mode == "blind" else 3000
    for m, share in ((model_id, 1.0), (judge, 0.5 if mode == "blind" else 0)):
        if share and is_claude(m):
            pin, pout = CLAUDE_PRICES.get(m, (4.0, 20.0))
            cost += share * (tokens * pin + len(slugs) * out_per * pout) / 1e6
    return {"papers": len(slugs), "tokens": tokens, "cost": round(cost, 2)}


# ---------------------------------------------------------------- one paper

def load(slug: str) -> dict:
    path = CROSS_DIR / f"{slug}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _save(con, slug: str, mode: str, result: dict) -> None:
    with _SAVE_LOCK:
        _save_now(con, slug, mode, result)


def _save_now(con, slug: str, mode: str, result: dict) -> None:
    CROSS_DIR.mkdir(parents=True, exist_ok=True)
    data = load(slug)
    data[mode] = result
    (CROSS_DIR / f"{slug}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))
    con.execute("INSERT OR REPLACE INTO crosschecks (slug, mode, model, judge, run_on, draft_sig, counts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (slug, mode, result["model"], (result.get("judge") or {}).get("model"), result["date"],
                 result["draft_sig"], json.dumps(result["counts"])))
    con.commit()


def _pages(slug: str, draft: dict) -> dict[int, str]:
    from .ingest import pages_for
    return pages_for(slug, draft)


def check_paper(con, slug: str, vocab: Vocab, model_id: str, log=print) -> bool:
    """The informed check: the second model sees the first answer and confirms or disputes each fact."""
    draft = load_draft(slug)
    if not draft:
        log(f"{slug[:50]}: not extracted yet; nothing to check."); return False
    facts = facts_of(draft)
    example_keys = [f"ex{i}" for i in range(1, len(draft.get("examples") or []) + 1)]
    groups = [(f"ex{i}", header(e), [(k, t, f) for k, _, n, t, f in facts if n == i])
              for i, e in enumerate(draft.get("examples") or [], start=1)]
    system = CHECK_SYSTEM.replace("{WHO}", CHECK_WHO).replace("{MISSED}", MISSED_TEXT)
    user = f"Paper text:\n\n{ex.paper_text(slug)}\n\n# Notes to check\n\n{notes_text(groups)}"
    keys = [k for k, *_ in facts]
    log(f"{slug[:50]}: {model_id} is checking {len(keys)} fact(s) in {len(example_keys)} example(s)…")
    got = ask(system, user, slug, log, model_id, check_schema(keys, example_keys),
              check_schema(keys, example_keys, local=False))
    if not got:
        return False
    reply, info = got
    scored = score_check(reply, keys, example_keys, _pages(slug, draft))
    counts = check_counts(scored)
    _save(con, slug, "check", {"model": info["model"], "date": datetime.date.today().isoformat(),
                               "seconds": info["seconds"], "cost_usd": info["cost_usd"],
                               "first": extractor_model(draft), "draft_sig": signature(draft),
                               "counts": counts, **scored})
    log(f"{slug[:50]}: {counts['confirmed']} of {counts['facts']} confirmed, {counts['partly']} partly, "
        f"{counts['wrong']} wrong, {counts['not_found']} not found"
        + (f", {counts['confirmed_unquoted']} confirmed without a quote that's in the paper" if counts["confirmed_unquoted"] else "")
        + (f"; {counts['missed']} missed defect(s)" if counts["missed"] else "")
        + (f"; {counts['not_observed']} example(s) not really observed" if counts["not_observed"] else ""))
    return True


def blind_paper(con, slug: str, vocab: Vocab, model_id: str, log=print) -> bool:
    """The blind run: extract again with the second model and compare (the judge runs later, for all papers)."""
    from . import verify
    draft = load_draft(slug)
    if not draft:
        log(f"{slug[:50]}: not extracted yet; nothing to compare with."); return False
    prep = ex.prepare(con, slug, vocab, log)
    if not prep:
        return False
    _, system, user = prep
    if not is_claude(model_id):
        from . import localprompt
        system = localprompt.augment(system, slug)
    log(f"{slug[:50]}: {model_id} is extracting it without seeing the first answer (this can take minutes)…")
    got = ask(system, user, slug, log, model_id, ex.local_schema(), ex.DRAFT_SCHEMA)
    if not got:
        return False
    second, info = got
    errors = structure_errors(second) if isinstance(second, dict) and isinstance(second.get("paper"), dict) \
        else ["reply isn't a draft object"]
    if errors:
        log(f"{slug[:50]}: the second answer doesn't match the draft format ({errors[0]}); skipped."); return False
    pages = _pages(slug, draft)
    checks = verify.check_draft(second, pages, vocab)
    q_all = [c for ec in checks for cs in ec.quotes.values() for c in cs]
    cmp = compare(draft, second, vocab)
    counts = dict(cmp["counts"], quotes_found=sum(c.result != "not_found" for c in q_all), quotes=len(q_all))
    _save(con, slug, "blind", {"model": info["model"], "date": datetime.date.today().isoformat(),
                               "seconds": info["seconds"], "cost_usd": info["cost_usd"],
                               "first": extractor_model(draft), "draft_sig": signature(draft),
                               "second": second, "compare": cmp["examples"], "counts": counts, "judge": None})
    c = counts
    log(f"{slug[:50]}: {round(c['agreement'] * 100)}% agreement: {c['agreed']} fact(s) both found, {c['differ']} "
        f"found by both but told differently, {c['only_a']} only in the first answer, {c['only_b']} only in the second "
        f"({c['examples_matched']} of {c['examples_a']} / {c['examples_b']} examples matched)")
    return True


JUDGE_BATCH = 12        # points per judge call: past ~15 local models tend to run on until the output limit


def judge_batches(groups: list, example_keys: list[str], size: int | None = None) -> list[tuple[list, list, list]]:
    """Split the disputed points into calls of at most `size` facts: (groups, fact keys, example keys) each. An
    example with more points than that is split across calls, its header repeated; its own key goes with the first."""
    size = size or JUDGE_BATCH
    batches, cur, fks, eks = [], [], [], []
    for gkey, head, facts in groups:
        for i in range(0, max(len(facts), 1), size):
            piece = facts[i:i + size]
            if fks and len(fks) + len(piece) > size:
                batches.append((cur, fks, eks)); cur, fks, eks = [], [], []
            cur.append((gkey, head, piece))
            fks += [k for k, _, _ in piece]
            if i == 0 and gkey in example_keys:
                eks.append(gkey)
    if cur:
        batches.append((cur, fks, eks))
    return batches


def judge_paper(con, slug: str, vocab: Vocab, model_id: str, log=print) -> bool:
    """A third model reads the paper for the points two blind answers disagree on."""
    data = load(slug).get("blind")
    draft = load_draft(slug)
    if not data or not draft:
        return False
    cmp = {"examples": data["compare"]}
    groups, fact_keys, example_keys, labels = disputed(cmp, draft, data["second"])
    if not fact_keys and not example_keys:
        log(f"{slug[:50]}: the two answers agree; nothing for the judge.")
        data["judge"] = {"model": model_id, "date": datetime.date.today().isoformat(), "facts": {}, "examples": {},
                         "counts": judge_counts(cmp, {"facts": {}})}
        _save(con, slug, "blind", data | {"counts": data["counts"] | {"judge": data["judge"]["counts"]}})
        return True
    system = CHECK_SYSTEM.replace("{WHO}", JUDGE_WHO).replace("{MISSED}", "")
    paper = ex.paper_text(slug)
    batches = judge_batches(groups, example_keys)
    log(f"{slug[:50]}: {model_id} is judging {len(fact_keys)} disputed point(s)"
        + (f" in {len(batches)} batches…" if len(batches) > 1 else "…"))
    reply, info = {"facts": [], "examples": []}, {"model": model_id, "seconds": 0.0, "cost_usd": 0.0}
    for part, fks, eks in batches:
        user = f"Paper text:\n\n{paper}\n\n# Points to check\n\n{notes_text(part)}"
        got = ask(system, user, slug, log, model_id, check_schema(fks, eks, missed=False),
                  check_schema(fks, eks, missed=False, local=False))
        if not got:                                    # all or nothing, so a paper is never half judged
            return False
        reply["facts"] += got[0].get("facts") or []
        reply["examples"] += got[0].get("examples") or []
        info = {"model": got[1]["model"], "seconds": info["seconds"] + got[1]["seconds"],
                "cost_usd": info["cost_usd"] + got[1]["cost_usd"]}
    scored = score_check(reply, fact_keys, example_keys, _pages(slug, draft))
    judged = {"facts": {labels[k]: v for k, v in scored["facts"].items()},
              "examples": {labels[k]: v for k, v in scored["examples"].items()}}
    jc = judge_counts(cmp, judged)
    old = data.get("judge")
    if old and old.get("facts") and old.get("model") != info["model"]:   # a different judge before: keep its verdicts
        data.setdefault("earlier_judges", {})[old["model"]] = old
    data["judge"] = {"model": info["model"], "date": datetime.date.today().isoformat(), "seconds": info["seconds"],
                     "cost_usd": info["cost_usd"], **judged, "counts": jc}
    data["counts"] = data["counts"] | {"judge": jc}
    _save(con, slug, "blind", data)
    log(f"{slug[:50]}: of what only the first answer had, {jc['a_confirmed']} confirmed and {jc['a_rejected']} "
        f"rejected; of what only the second had, {jc['b_confirmed']} confirmed and {jc['b_rejected']} rejected")
    return True


# ---------------------------------------------------------------- many papers

def run(con, slugs: list[str], vocab: Vocab, mode: str, model_id: str, judge: str | None = None, log=print,
        progress=None, should_stop=None, wait_for_others=None, parallel: int = 1, context: int | None = None) -> dict:
    """Run a second opinion on several papers, `parallel` of them at a time. Each local model is loaded once for all
    of them (check or blind first, then the judge), and the model loaded before is put back at the end."""
    from . import localllm
    ex.load_dotenv()
    stats = {"done": 0, "failed": 0, "skipped": 0}
    todo = []
    for s in slugs:
        d = load_draft(s)
        if not d:
            log(f"{s[:50]}: not extracted yet; skipped."); stats["skipped"] += 1
        elif mode == "judge":                          # judge again only: needs a blind answer for this draft
            if load(s).get("blind", {}).get("draft_sig") == signature(d):
                todo.append(s)
            else:
                log(f"{s[:50]}: no blind second answer for the current draft; skipped."); stats["skipped"] += 1
        elif extractor_model(d) == model_id:
            log(f"{s[:50]}: was extracted by {model_id} itself; choose a different model for a second opinion.")
            stats["skipped"] += 1
        else:
            todo.append(s)
    phases = [(mode, model_id)] + ([("judge", judge)] if mode == "blind" and judge else [])
    # mode "judge" (judge again, keeping both answers) is a run's mode only; results are saved under "blind"
    workers = max(1, min(int(parallel or 1), MAX_PARALLEL, len(todo) or 1))
    previous = None
    total = len(todo) * len(phases)
    try:
        for n_phase, (phase, m) in enumerate(phases):
            if should_stop and should_stop():
                break
            if not is_claude(m):
                if wait_for_others:
                    wait_for_others(log)
                    if should_stop and should_stop():
                        break
                if previous is None:
                    previous = localllm.status()["loaded"]
                if not localllm.use_model(m, log, context=context):
                    stats["failed"] += len(todo); break
            if workers > 1:
                slots = None
                if not is_claude(m):
                    from . import adjlocal
                    slots = adjlocal.parallel_slots(m)
                log(f"{workers} papers at a time with {m}" + (f" (LM Studio answers {slots} at once for this model; "
                                                               f"the rest wait their turn)" if slots and slots < workers else "") + ".")
            fn = {"check": check_paper, "blind": blind_paper, "judge": judge_paper}[phase]
            counted = phase != "judge" or mode == "judge"      # after a blind phase the judge adds to a counted paper
            budget = guard = None
            if not is_claude(m):
                ctx = next((x["context"] for x in localllm.status()["loaded"] if x["id"] == m), None)
                budget = ctx if workers > 1 else None

                def guard(m=m, ctx=ctx):                    # still loaded, with the same context?
                    st = localllm.status()
                    now = next((x for x in st["loaded"] if x["id"] == m), None)
                    if now and now["context"] == ctx:
                        return None
                    return (f"LM Studio isn't answering" if not st["reachable"] else
                            f"{m} was unloaded from LM Studio" if not now else
                            f"{m} was reloaded with a {now['context']:,}-token context instead of {ctx:,}")
            stopped = _run_phase(con, todo, fn, vocab, m, log, workers, should_stop, stats if counted else None,
                                 (lambda d, base=n_phase * len(todo): progress(base + d, total)) if progress else None,
                                 budget=budget, need=lambda s, ph=phase: tokens_needed(s, ph), guard=guard)
            if stopped:
                stats["skipped"] += stopped
                break
            if phase == mode and mode == "blind":
                todo = [s for s in todo if load(s).get("blind", {}).get("draft_sig") == signature(load_draft(s))]
    finally:
        if previous:
            localllm.restore(previous, log)
    log(f"Second opinion finished: {stats['done']} paper(s) done, {stats['failed']} failed, {stats['skipped']} skipped")
    return stats


REPLY_TOKENS = {"check": 10000, "blind": 16000, "judge": 6000}
PROMPT_TOKENS = 3000    # instructions and notes besides the paper
BUDGET_CHARS_PER_TOKEN = 2.8   # measured: LM Studio counted a paper at ~2.9 characters a token (3.5 underestimates)


class ContextFull(Exception):
    """LM Studio ran out of the context it shares among the requests it was answering at once."""
LOOKAHEAD = 30          # how far down the list a run looks for a paper that fits beside those running


def tokens_needed(slug: str, phase: str) -> int:
    """About how much of LM Studio's context one paper takes while it runs: the paper, the instructions, the reply."""
    try:
        n = len(ex.paper_text(slug))
    except OSError:
        n = 0
    return int(n / BUDGET_CHARS_PER_TOKEN) + PROMPT_TOKENS + REPLY_TOKENS.get(phase, 10000)


def _run_phase(con, todo, fn, vocab, model_id, log, workers, should_stop, stats, progress,
               budget=None, need=None, guard=None) -> int:
    """Run `fn` on each paper, `workers` at a time; each running paper has its own database connection.
    LM Studio shares one context among the requests it answers at once, so with a `budget` (the loaded context, in
    tokens) a paper starts only when it fits beside those running; a paper too big to share runs on its own.
    `guard` says why to stop (the model was unloaded or reloaded) or None. Returns how many papers weren't started
    because of it."""
    from . import db as dbmod
    tag = (lambda i: f"[{i}/{len(todo)}] ") if workers > 1 else (lambda i: "")

    def one(i, s, c):
        try:
            return fn(c, s, vocab, model_id, lambda msg: log(tag(i) + msg))
        except ContextFull:
            if s in retried or not budget:
                log(f"{tag(i)}{s[:50]}: LM Studio ran out of context; skipped."); return False
            log(f"{tag(i)}{s[:50]}: LM Studio ran out of the context it shares among the papers running at once; "
                f"it will run again on its own.")
            return RETRY
        except Exception as e:                         # one bad paper shouldn't stop the rest
            log(f"{tag(i)}{s[:50]}: error: {e!r}"); return False
        finally:
            if c is not con:
                c.close()

    def finished(ok):
        nonlocal n_done
        n_done += 1
        if stats is not None:
            stats["done" if ok else "failed"] += 1
        if progress:
            progress(n_done)

    def halted():
        why = guard() if guard else None
        if why:
            log(f"Stopping: {why}. The {len(queue)} paper(s) not started are left for another run"
                + (f" (waiting for the {len(running)} already started)" if running else "") + ".")
        return why

    sizes, passed, retried, RETRY = {}, {}, set(), object()

    def size(s):
        if s not in sizes:
            sizes[s] = need(s)
        return sizes[s]

    n_done, queue, running, left = 0, list(enumerate(todo, start=1)), {}, 0
    if workers == 1:                                   # one at a time: right here, as before
        while queue:
            if should_stop and should_stop():
                log("Stopped."); break
            if halted():
                return len(queue)
            i, s = queue.pop(0)
            finished(one(i, s, con))
        return 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while queue or running:
            while queue and len(running) < workers:
                if should_stop and should_stop():
                    log(f"Stopped; waiting for the {len(running)} paper(s) already started." if running else "Stopped.")
                    queue.clear(); break
                if halted():
                    left = len(queue); queue.clear(); break
                k, t = 0, 0
                if budget and need:                    # the first paper (of the next few) that fits beside those
                    free = budget - sum(running.values())    # running; a big one waits for room, not the others
                    look = queue[:LOOKAHEAD] if passed.get(queue[0][1], 0) < workers else queue[:1]
                    k = next((k for k, (_, s) in enumerate(look) if not running or size(s) <= free), None)
                    if k is None:
                        break                          # wait until enough of the context is free
                    t = size(queue[k][1])
                    if k:                              # gone ahead of the first; after a few, the first gets its turn
                        passed[queue[0][1]] = passed.get(queue[0][1], 0) + 1
                i, s = queue.pop(k)
                f = pool.submit(one, i, s, dbmod.own_connection(con))
                f.index, f.paper = i, s
                running[f] = t
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for f in done:
                running.pop(f)
                if f.result() is RETRY:                # again later, with all of the context to itself
                    s = f.paper
                    retried.add(s); sizes[s] = budget
                    queue.insert(min(len(queue), workers), (f.index, s))
                else:
                    finished(f.result())
    return left


# ---------------------------------------------------------------- for the pages

def summary(con) -> list[dict]:
    """One row per checked paper, with whether the draft has changed since."""
    rows = con.execute("SELECT c.*, p.title, p.id paper_id FROM crosschecks c JOIN papers p ON p.slug = c.slug "
                       "ORDER BY c.run_on DESC, c.slug").fetchall()
    out = []
    for r in rows:
        d = load_draft(r["slug"])
        out.append(dict(r) | {"counts": json.loads(r["counts"] or "{}"),
                              "stale": bool(d) and signature(d) != r["draft_sig"]})
    return out


def detail(slug: str) -> dict:
    """Everything the paper's second-opinion page shows: the first answer's facts with the verdicts next to them."""
    draft = load_draft(slug) or {"examples": []}
    data = load(slug)
    facts = {k: {"list": l, "example": n, "claim": t, "fact": f} for k, l, n, t, f in facts_of(draft)}
    out = {"draft": draft, "facts": facts, "sig": signature(draft), "labels": STATUS_LABELS}
    if "check" in data:
        out["check"] = data["check"]
    if "blind" in data:
        b = data["blind"]
        out["blind"] = b
        out["second_facts"] = {k: {"list": l, "example": n, "claim": t, "fact": f}
                               for k, l, n, t, f in facts_of(b.get("second") or {}, "b:")}
        out["judges"], out["judges_split"] = judges(b)
    return out


def _leaning(v: dict | None) -> str | None:
    s = (v or {}).get("status")
    return "yes" if s in ("confirmed", "partly") else "no" if s in ("wrong", "not_found") else None


def judges(blind: dict) -> tuple[list[dict], set[str]]:
    """Every judge that has read this paper's disagreements, the latest first, each with a short name; and the
    points where one judge confirmed and another rejected."""
    out = [j for j in [blind.get("judge")] + list((blind.get("earlier_judges") or {}).values()) if j and j.get("model")]
    out = [j | {"short": j["model"].split("/")[-1]} for j in out]
    split = set()
    for k in set().union(*(j.get("facts") or {} for j in out)) if out else ():
        leanings = {_leaning(j.get("facts", {}).get(k)) for j in out} - {None}
        if len(leanings) > 1:
            split.add(k)
    return out, split
