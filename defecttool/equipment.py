"""Equipment pass: a separate read of each paper that lists the equipment the authors used, with the make and
model where the paper gives them ("C300 Cavitar welding camera", "Fronius TPS 400i CMT power source", "KUKA KR 16
robot"). It doesn't touch the defect extraction: its own replies (data/equipment/<slug>.json), its own table
(equipment), its own record of which papers have been done (papers.equipment_by / equipment_on).

Every item needs a quote from the paper, and the checks are stricter than for defects, because a model number is
exactly the kind of detail a model can make up:
  - each quote must be on the page it cites (the same check as defect quotes);
  - the make and model must be printed somewhere in the paper.
An item failing either is kept but marked "flagged", with the reason.

Default model: Claude Haiku 5.5 (EQUIPMENT_MODEL in .env to change). Listing equipment is plain reading, and Haiku
costs about a fortieth of Opus: all ~1,200 papers for a few dollars, half that as a batch. Or a local LLM, free.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import unicodedata

from . import DATA, TEXT_DIR
from . import extract as ex
from .pdftext import read_pages
from .vocab import Vocab

EQUIP_DIR = DATA / "equipment"
MODEL = "claude-haiku-5-5"
EFFORT = "medium"
MAX_TOKENS = 16000
WORKERS = 6
# USD per million tokens: (input, output); Haiku 5.5's long-prompt rate applies above 100K prompt tokens
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}
HAIKU_LONG = (0.50, 2.50)

CATEGORIES = {
    "power_source": "Welding power sources",
    "torch_feeder": "Torches and wire feeders",
    "motion": "Robots and motion systems",
    "sensor": "Process sensors and cameras",
    "daq_control": "Data acquisition and control",
    "inspection": "Inspection and NDT",
    "geometry": "Scanners and dimensional measurement",
    "characterisation": "Microscopy and characterisation",
    "mechanical_testing": "Mechanical testing",
    "machining": "Machining and post-processing",
    "software": "Software",
    "other": "Other equipment",
}


# Standard types: the model picks one for each item, so "CMT power source", "GMAW welding machine" and "Fronius
# CMT unit" all land under "Welding power source". The type decides the kind (category) too.
TYPES = {
    "Welding power source": "power_source",
    "Welding torch": "torch_feeder", "Wire feeder": "torch_feeder", "Shielding gas supply or flow controller": "torch_feeder",
    "Industrial robot": "motion", "CNC machine or gantry": "motion", "Positioner or turntable": "motion",
    "Integrated WAAM machine": "motion",
    "Welding camera": "sensor", "High-speed camera": "sensor", "Other camera": "sensor", "Thermal camera": "sensor",
    "Pyrometer": "sensor", "Thermocouple": "sensor", "Microphone": "sensor", "Acoustic emission sensor": "sensor",
    "Current or voltage sensor": "sensor", "Spectrometer": "sensor", "Photodiode or light sensor": "sensor",
    "Illumination laser or light source": "sensor", "Accelerometer or vibration sensor": "sensor",
    "Optical filter or lens": "sensor", "Other sensor": "sensor",
    "Data acquisition system": "daq_control", "Controller or PLC": "daq_control", "Computer or processing hardware": "daq_control",
    "Laser line scanner": "geometry", "3D scanner": "geometry", "Coordinate measuring machine": "geometry",
    "Profilometer or surface measurement": "geometry", "Hand measuring instrument": "geometry",
    "X-ray CT scanner": "inspection", "X-ray radiography": "inspection", "Ultrasonic testing equipment": "inspection",
    "Eddy current equipment": "inspection", "Other NDT equipment": "inspection",
    "Optical microscope": "characterisation", "Electron microscope": "characterisation",
    "EDS or EBSD detector": "characterisation", "X-ray diffractometer": "characterisation",
    "Chemical or density analysis": "characterisation", "Metallographic preparation equipment": "characterisation",
    "Tensile or universal testing machine": "mechanical_testing", "Hardness tester": "mechanical_testing",
    "Fatigue testing machine": "mechanical_testing", "Impact tester": "mechanical_testing",
    "Residual stress measurement": "mechanical_testing",
    "Milling or machining centre": "machining", "Heat treatment furnace": "machining",
    "Cutting equipment": "machining",
    "Software": "software",
    "Other equipment": "other",
}


def kind_of(type_: str | None, fallback: str | None = None) -> str:
    """The kind (category) a type belongs to; for "Other ..." types the model's own category, if valid."""
    k = TYPES.get(type_ or "")
    if k and not (type_ or "").startswith("Other") or not fallback:
        return k or "other"
    return fallback if fallback in CATEGORIES else k or "other"


def model() -> str:
    ex.load_dotenv()
    return os.environ.get("EQUIPMENT_MODEL", MODEL).strip() or MODEL


# ---------------------------------------------------------------- the request

def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _nullable(t: str) -> dict:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


EVIDENCE = {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})}
ITEM = _obj({
    "type": {"type": "string", "enum": list(TYPES)},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "what": {"type": "string"},
    "manufacturer": _nullable("string"),
    "model": _nullable("string"),
    "details": _nullable("string"),
    "used_for": {"type": "string"},
    "sensor": _nullable("string"),
    "evidence": EVIDENCE,
})
SCHEMA = _obj({"equipment": {"type": "array", "items": ITEM}})


def local_schema() -> dict:
    """SCHEMA with the quote limits a local model's constrained decoding can enforce as it writes."""
    import copy
    s = copy.deepcopy(SCHEMA)
    s["properties"]["equipment"]["items"]["properties"]["evidence"] = {
        "type": "array", "minItems": 1, "maxItems": 2,
        "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 20, "maxLength": 220}})}
    return s


def build_prompt(vocab: Vocab) -> str:
    sensors = ", ".join(t.name for t in vocab.terms if t.kind == "sensor")
    cats = "\n".join(f"  - `{k}`: {v}" for k, v in CATEGORIES.items())
    types = "\n".join(f"  - {CATEGORIES[c]}: " + "; ".join(t for t, k in TYPES.items() if k == c) for c in CATEGORIES
                      if any(k == c for k in TYPES.values()))
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM) or arc welding and list the
equipment the authors themselves used in this paper's work: to deposit, move, sense, monitor, record, inspect,
measure, test or machine.

What counts
- Equipment used in THIS paper's own experiments or setup. Not equipment mentioned only in the introduction,
  literature review or discussion of other people's work. A review paper with no setup of its own: an empty list.
- Hardware, plus software only when it ran the setup or did the analysis (LabVIEW, MATLAB, a camera's software).
- Not materials or consumables (wire, gas, substrate plates, etchants).

Each item
- `type`: the closest standard type (exact wording), grouped here by kind:
{types}
  Use an "Other ..." type only when none of the others fits.
- `category`: the kind it belongs to, one of
{cats}
  (for a standard type, the kind it's listed under above)
- `what`: a short plain description in lower case: "welding camera", "high-speed camera", "GMAW power source",
  "6-axis industrial robot", "microphone", "laser line scanner", "X-ray CT scanner", "tensile testing machine".
- `manufacturer` and `model`: exactly as printed ("Cavitar", "C300"; "Fronius", "TPS 400i"; "ABB", "IRB 6700").
  Model numbers matter most: copy them character for character. If the paper doesn't give one, null. Never guess
  or fill one in from what you know: anything not printed in the paper is checked for and flagged.
- `details`: key settings or specifications the paper gives (frame rate, resolution, sampling rate, wavelength,
  accuracy, load capacity), or null.
- `used_for`: what the authors used it for, in a few words ("monitoring the melt pool", "depositing the walls").
- `sensor`: when the item is a sensing, monitoring or inspection device, the closest of these names, else null:
  {sensors}
- `evidence`: one or two quotes copied word for word from the page they cite (6 to 30 words, no "...", no joining
  two places), ideally the sentence that names the item. Pages are marked === PAGE n === in the text.

One entry per distinct device: mention the same camera five times, list it once. Two cameras of different models
are two entries. If nothing in the paper is equipment the authors used, return an empty list."""


def prepare(con, slug: str, vocab: Vocab, log=print):
    """(paper row, system prompt, user message), or None after logging why."""
    got = ex.prepare(con, slug, vocab, log)          # same checks: in the database, has readable text
    if not got:
        return None
    p = got[0]
    return p, build_prompt(vocab), f"Paper: {p['title']}\n\nPaper text:\n\n{ex.paper_text(slug)}"


def cost_of(usage, model_id: str) -> float:
    g = lambda k: getattr(usage, k, 0) or 0
    prompt = g("input_tokens") + g("cache_read_input_tokens") + g("cache_creation_input_tokens")
    price_in, price_out = HAIKU_LONG if model_id.startswith("claude-haiku") and prompt > 100_000 else \
        PRICES.get(model_id, PRICES["claude-opus-5-5"])
    return (g("input_tokens") * price_in + g("output_tokens") * price_out + g("cache_creation_input_tokens") * price_in
            * 1.25 + g("cache_read_input_tokens") * price_in * 0.1) / 1e6


def estimate(slugs: list[str]) -> tuple[int, float]:
    """Rough tokens (chars / 4, plus Haiku's tokenizer counting ~30% more) and live cost, ~1.5k output each."""
    m = model()
    tokens = sum(len(ex.paper_text(s)) // 4 for s in slugs)
    if m.startswith("claude-haiku"):
        tokens = int(tokens * 1.3)
    price_in, price_out = PRICES.get(m, PRICES["claude-opus-5-5"])
    return tokens, tokens / 1e6 * price_in + len(slugs) * 1500 / 1e6 * price_out


def _claude_reply(system: str, user: str, slug: str, log):
    """(reply text, meta, summary) or None after logging why. Streamed, with the shared instructions cached."""
    import anthropic
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder.")
        return None
    m = model()

    def call():
        with ex.client().messages.stream(
            model=m, max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
        ) as stream:
            return stream.get_final_message()
    from .triage import call_with_retry
    try:
        msg = call_with_retry(call, slug, log)
    except anthropic.AuthenticationError:
        log("The Claude API key was rejected. Check ANTHROPIC_API_KEY in .env."); return None
    except anthropic.RateLimitError:
        log(f"{slug[:50]}: rate limited by the API; it stays to do, try again later."); return None
    except anthropic.APIStatusError as e:
        log(f"{slug[:50]}: API error {e.status_code}: {e.message}"); return None
    except anthropic.APIConnectionError:
        log(f"{slug[:50]}: couldn't reach the API (network)."); return None
    if msg.stop_reason == "refusal":
        log(f"{slug[:50]}: the model declined this paper."); return None
    if msg.stop_reason == "max_tokens":
        log(f"{slug[:50]}: reply cut off at {MAX_TOKENS} tokens; not saved."); return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    cost = cost_of(msg.usage, msg.model)
    meta = {"extractor": f"{msg.model} via Claude API", "backend": "claude", "effort": EFFORT,
            "usage": msg.usage.to_dict() if hasattr(msg.usage, "to_dict") else {}, "cost_usd": round(cost, 5)}
    return text, meta, f"${cost:.3f}"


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
        text, info = localllm.complete(m["id"], system, user, local_schema())
    except RuntimeError as e:
        log(f"{slug[:50]}: {e}"); return None
    meta = {"extractor": f"{info['model']} via LM Studio (local)", "backend": "lmstudio",
            "usage": {k: info[k] for k in ("prompt_tokens", "completion_tokens")}, "seconds": info["seconds"],
            "cost_usd": 0.0}
    return text, meta, f"local, {info['seconds'] / 60:.1f} min"


# ---------------------------------------------------------------- checking and saving

COMPANY = re.compile(r"(?i)[\s,]+(gmbh|ag|inc|incorporated|ltd|limited|co|corp|corporation|company|llc|plc|s\.?a|"
                     r"s\.?r\.?l|b\.?v|international|technologies|technology|group|systems?|automation)\.?(?=$|[\s,])")


def company(name: str | None) -> str | None:
    """A manufacturer's name without company suffixes, for grouping ("Fronius International GmbH" -> "Fronius")."""
    if not name:
        return None
    prev = None
    s = name.strip().strip(".,;()")
    while prev != s:
        prev, s = s, COMPANY.sub("", s).strip().strip(".,;")
    s = s or name.strip()
    if re.fullmatch(r"(?:[A-Za-z]\.){2,}[A-Za-z]?\.?", s):        # "G.R.A.S." -> "GRAS"
        s = s.replace(".", "")
    return s if any(c.islower() for c in s) or len(s) <= 4 else s.title()


def _in_paper(value: str, compact_all: str) -> bool:
    from .verify import compact
    c = compact(value)
    return bool(c) and c in compact_all


def check(slug: str, items: list[dict]) -> list[dict]:
    """Each item with status (verified | flagged), problems, and each quote's result."""
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    compact_all = "".join(compact_pages.values())
    out = []
    for it in items:
        problems, quotes = [], []
        for ev in it.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(ev.get("page") or 0), ev.get("quote") or "")
            quotes.append({"page": ev.get("page"), "quote": ev.get("quote"), "result": q.result,
                           "found_page": q.found_page, "note": q.note})
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("quote not found in the paper")
        maker = it.get("manufacturer")
        if maker and not (_in_paper(maker, compact_all) or _in_paper(company(maker) or "", compact_all)):
            problems.append(f"manufacturer \"{maker}\" isn't printed in the paper")
        if it.get("model") and not _in_paper(it["model"], compact_all):
            problems.append(f"model \"{it['model']}\" isn't printed in the paper")
        out.append(dict(it, status="flagged" if problems else "verified", problems=problems, quotes=quotes))
    return out


def ingest(con, slug: str, vocab: Vocab | None = None) -> tuple[int, int]:
    """(verified, flagged): check data/equipment/<slug>.json and replace this paper's rows in the equipment table."""
    vocab = vocab or Vocab.load()
    data = json.loads((EQUIP_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("equipment") or [])
    meta = data.get("_meta") or {}
    with con:
        con.execute("DELETE FROM equipment WHERE paper_id = ?", (p["id"],))
        for it in checked:
            sensor = vocab.canonical("sensor", it.get("sensor")) if it.get("sensor") else None
            sid = con.execute("SELECT id FROM terms WHERE kind = 'sensor' AND name = ?", (sensor,)).fetchone() \
                if sensor else None
            con.execute(
                "INSERT INTO equipment (paper_id, type, category, what, manufacturer, maker, model, details, used_for, "
                "sensor_id, status, problems, evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p["id"], it.get("type") if it.get("type") in TYPES else "Other equipment",
                 kind_of(it.get("type"), it.get("category")),
                 (it.get("what") or "").strip().lower() or "unnamed equipment", it.get("manufacturer"),
                 company(it.get("manufacturer")), (it.get("model") or None), it.get("details"), it.get("used_for"),
                 sid["id"] if sid else None, it["status"], "; ".join(it["problems"]) or None,
                 json.dumps(it["quotes"], ensure_ascii=False)))
        con.execute("UPDATE papers SET equipment_by = ?, equipment_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(it["status"] == "verified" for it in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print, vocab: Vocab | None = None) -> bool:
    """Keep the reply, check its shape, save it as data/equipment/<slug>.json and load it into the table."""
    EQUIP_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (EQUIP_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/equipment/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("equipment"), list):
        log(f"{slug[:50]}: reply isn't an equipment list; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (EQUIP_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug, vocab)
    named = sum(1 for it in data["equipment"] if it.get("model"))
    log(f"{slug[:50]}: {v + fl} item(s) of equipment, {named} with a model number; {v} verified, {fl} flagged ({summary})")
    return True


def to_do(con) -> list[str]:
    """Papers not yet read for equipment."""
    return [r[0] for r in con.execute("SELECT slug FROM papers WHERE equipment_on IS NULL ORDER BY slug")]


# ---------------------------------------------------------------- running it

def extract_many(con, slugs: list[str], vocab: Vocab, log=print, backend: str = "claude", progress=None,
                 should_stop=None) -> dict:
    """Read several papers for equipment: several at once with the Claude API, one at a time locally."""
    from . import parallel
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
    if backend == "claude" and not ex.has_credentials():
        _claude_reply("", "", "", log)
        return stats | {"failed": len(preps)}
    reply = _claude_reply if backend == "claude" else _lmstudio_reply
    log(f"Reading {len(preps)} paper(s) for equipment with "
        + (model() if backend == "claude" else "the local model") + (f", {WORKERS} at a time" if backend == "claude" else ""))

    def save(item, got):
        slug, (p, _, _) = item
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        ok = bool(got) and save_reply(con, slug, *got, log=log, vocab=vocab)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    run = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log), save,
                       workers=WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                       item_timeout=900 if backend == "claude" else 3600)
    stats["stopped"] = run["stopped"]
    log(f"Equipment: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats


def submit_batch(con, slugs: list[str], vocab: Vocab, log=print) -> str | None:
    """Send the papers as one Batches API batch (half price). Collected with the defect batches."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    from . import batches
    ex.load_dotenv()
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder."); return None
    waiting = {s for r in batches.open_batches() if r.get("kind") == "equipment" for s in r["papers"].values()}
    requests, papers, m = [], {}, model()
    for slug in slugs:
        if slug in waiting:
            log(f"{slug[:50]}: already in an equipment batch that hasn't been collected; skipped"); continue
        got = prepare(con, slug, vocab, log)
        if not got:
            continue
        p, system, user = got
        cid = f"equip-{p['id']}"
        papers[cid] = slug
        requests.append(Request(custom_id=cid, params=MessageCreateParamsNonStreaming(
            model=m, max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}})))
    if not requests:
        log("Nothing to submit."); return None
    tokens, cost = estimate(list(papers.values()))
    b = batches._api_errors(log)(lambda: batches._client().with_options(max_retries=0).messages.batches.create(requests=requests))
    if not b:
        log("No batch was recorded (if the reply was lost, check the Console for a batch before trying again)."); return None
    batches._write({"id": b.id, "kind": "equipment", "submitted": datetime.datetime.now().isoformat(timespec="seconds"),
                    "status": "submitted", "model": m, "effort": EFFORT, "papers": papers,
                    "estimate_usd": round(cost / 2, 2)})
    log(f"Submitted {len(requests)} paper(s) for equipment as batch {b.id} (~{tokens:,} input tokens, about "
        f"${cost / 2:.2f} at batch price). Results usually within an hour; then press 'Collect batch results'.")
    return b.id


def batch_reply(rec: dict, msg) -> tuple[str, dict, float]:
    """(reply text, meta, cost at batch price) for one succeeded batch request."""
    text = next((blk.text for blk in msg.content if blk.type == "text"), "")
    cost = cost_of(msg.usage, msg.model) / 2
    meta = {"extractor": f"{msg.model} via Claude Batch API", "backend": "claude", "effort": rec.get("effort"),
            "batch_id": rec["id"], "usage": msg.usage.to_dict() if hasattr(msg.usage, "to_dict") else {},
            "cost_usd": round(cost, 5)}
    return text, meta, cost


# ---------------------------------------------------------------- the same make or model, spelled differently

# Different names for one maker (typos, old names, product brands), by brand_key -> the key they all share.
BRAND_ALIASES = {
    "filr": "flir", "flyr": "flir", "funuc": "fanuc", "kempy": "kemppi", "kempi": "kemppi",
    "bk": "bruelkjaer", "bruelkjear": "bruelkjaer", "bruelandkjaer": "bruelkjaer", "brueelkjaer": "bruelkjaer",
    "ewmhightecwelding": "ewm", "ewmhightec": "ewm", "carlzeiss": "zeiss", "zeissmicroscopy": "zeiss",
    "oxford": "oxfordinstruments", "oxfordinstrument": "oxfordinstruments", "zwick": "zwickroell",
    "thermoscientific": "thermofisher", "thermofisherscientific": "thermofisher", "ni": "nationalinstruments",
    "lincoln": "lincolnelectric", "ipgphotonics": "ipg", "malvernpanalytical": "panalytical",
    "leicamicrosystems": "leica", "otc": "daihen", "otcdaihen": "daihen", "thermocalcsoftwareab": "thermocalc",
    "thermocalcsoftware": "thermocalc", "themathworks": "mathworks", "motoman": "yaskawa", "ixcameras": "ix",
    "integrateddesigntools": "idt", "fastcam": "photron", "avisoft": "avisoftbioacoustics",
    "spectroanalyticalinstruments": "spectro", "imagingdevelopmentsystems": "ids", "idsimagingdevelopment": "ids",
    "idsimagingdevelopmentsystems": "ids",
}
# Words a maker puts in front of its model names, dropped when comparing models (Photron "FASTCAM Mini WX50").
SERIES = {"photron": {"fastcam"}, "yaskawa": {"motoman"}, "basler": {"ace"}}
# Words that describe the kind of equipment rather than the model ("MC500 Weld Camera" is the MC500).
FILLER = {"camera", "cameras", "weld", "welding", "vision", "system", "systems", "robot", "power", "source",
          "machine", "unit", "series", "model", "type", "the", "and"}


def brand_key(name: str | None) -> str:
    """A maker's name for comparing: no accents, case, punctuation or company suffixes, and known aliases joined."""
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", company(name) or name).replace("æ", "ae").replace("ø", "o").replace("Æ", "ae")
    s = re.sub(r"^the\s+", "", "".join(c for c in s if not unicodedata.combining(c)).lower())
    k = re.sub(r"[^a-z0-9]", "", s)
    return BRAND_ALIASES.get(k, k)


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+", unicodedata.normalize("NFKC", text or "").lower())


def split_brand(maker: str | None, model: str | None, known: set[str]) -> tuple[str | None, str | None]:
    """With no maker given but a known maker's name opening the model ("Phantom VEO 410L"), split them."""
    if maker or not model:
        return maker, model
    words = model.split()
    for n in (2, 1):
        if len(words) > n and brand_key(" ".join(words[:n])) in known:
            return " ".join(words[:n]), " ".join(words[n:])
    return maker, model


def model_key(bkey: str, model: str | None) -> str:
    """A model's name for comparing: lower case, letters and numbers apart ("TPS400i" = "TPS 400i"), without the
    maker's name, its series word or describing words, in any order ("CMT 4000 advanced" = "CMT Advanced 4000"),
    and Fronius's TransPuls Synergic written as TPS. "" when no model is named."""
    joined = " ".join(_tokens(model or ""))
    joined = re.sub(r"\btrans ?pl?u?l?s synergic\b|\btrans synergic\b", "tps", joined)
    drop = FILLER | SERIES.get(bkey, set()) | {bkey}
    toks = [t for t in joined.split() if t not in drop and brand_key(t) != bkey]
    return "|".join(sorted(toks))
