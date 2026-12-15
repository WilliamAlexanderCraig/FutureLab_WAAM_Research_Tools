"""Camera pass: a separate read of the papers that detect defects in situ with a camera, listing each camera's setup
so the setups can be compared across papers: the camera, its resolution, frame rate, where it is mounted (on the
tool head, fixed, ...), how far it is from the weld pool, and the optics, lighting, exposure and image analysis.

It doesn't touch the defect extraction: its own replies (data/vision/<slug>.json), its own table (vision_cameras),
its own record of which papers have been done (papers.vision_by / vision_on). Which papers: those with at least one
in-situ detection by a sensor in the Vision group (vocab/groups.yaml); any other paper can be read from its page.

Every camera needs a quote from the paper, and numbers are checked, because a frame rate or a distance is exactly
the kind of detail a model can make up:
  - each quote must be on the page it cites (the same check as defect quotes);
  - the make and model must be printed in the paper;
  - every number in a value "as printed" (resolution, frame rate, distance, angle, exposure, focal length) must be
    printed in the paper, and the number given for comparison must match it (or be a unit conversion of it).
A camera failing any of these is kept but marked "flagged", with the reasons.

Default model: Claude Haiku 5.5 (VISION_MODEL in .env, or pick Opus on the Cameras page). Or a local LLM, free.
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

VISION_DIR = DATA / "vision"
MODEL = "claude-haiku-5-5"
MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
EFFORT = "medium"
MAX_TOKENS = 16000
WORKERS = 4
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}
HAIKU_LONG = (0.50, 2.50)

CAMERA_TYPES = ["Welding camera (high dynamic range)", "High-speed camera", "Machine-vision or industrial camera",
                "Near-infrared camera", "Stereo or binocular camera", "Consumer camera or webcam", "Other camera"]
MOUNTINGS = {"tool head": "On the tool head (moves with the torch)", "fixed": "Fixed in place (doesn't move with the torch)",
             "other": "Other (e.g. on a separate robot or slide)", "not stated": "Not stated"}
POSITIONS = ["in front of the torch", "behind the torch", "beside the torch", "above or coaxial", "other", "not stated"]
ILLUMINATIONS = ["passive (arc light only)", "active laser", "active LED or lamp", "both passive and active", "not stated"]
IMAGED = ["melt pool", "arc", "droplets or metal transfer", "bead or layer surface", "wire", "spatter", "keyhole",
          "seam or groove", "other"]
ANALYSES = ["classical image processing", "machine learning", "both", "by eye", "not stated"]
USES = ["closed-loop control", "real-time monitoring", "offline analysis", "not stated"]

# value "as printed" -> (number field, units the number is given in, units that mean the model converted it)
NUMBERS = {
    "frame_rate_printed": ("fps", r"fps|frames?\s*(per|/)\s*s|hz|frame", r"khz|ms|µs|μs"),
    "distance_printed": ("distance_mm", r"mm", r"cm|\bm\b|inch|in\b|\"|”|′′"),
    "view_angle_printed": ("view_angle_deg", r"°|deg", r"rad"),
    "exposure_printed": ("exposure_ms", r"ms", r"µs|μs|us\b|\bs\b|sec|ns"),
    "focal_length_printed": ("focal_length_mm", r"mm", r"cm|inch"),
}


def model() -> str:
    ex.load_dotenv()
    return os.environ.get("VISION_MODEL", MODEL).strip() or MODEL


# ---------------------------------------------------------------- which papers

def candidates(con) -> list[str]:
    """Papers with at least one in-situ detection by a Vision-group sensor (the same rule as the matrix)."""
    from .groups import Groups
    G = Groups.load()
    rows = con.execute(
        "SELECT DISTINCT p.slug, d.sensor, d.sensor_category FROM detection_overview d JOIN examples e ON e.id = d.example_id "
        "JOIN papers p ON p.id = e.paper_id WHERE d.timing = 'in_situ' AND d.purpose = 'detection' "
        "AND d.result IN ('detected', 'partial') AND d.support <> 'unsupported'").fetchall()
    return sorted({r["slug"] for r in rows if G.of("sensor", r["sensor"], r["sensor_category"]) == "Vision"})


def to_do(con) -> list[str]:
    done = {r[0] for r in con.execute("SELECT slug FROM papers WHERE vision_on IS NOT NULL")}
    return [s for s in candidates(con) if s not in done]


# ---------------------------------------------------------------- the request

def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _n(t: str) -> dict:
    return {"anyOf": [{"type": t}, {"type": "null"}]}


def _enum(values) -> dict:
    return {"type": "string", "enum": list(values)}


EVIDENCE = {"type": "array", "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string"}})}
# Every number goes in one list of measurements, each with the value as printed: the API allows only a few nullable
# fields, and a measurement the paper doesn't give is simply left out of the list.
QUANTITIES = {   # quantity -> the "as printed" column it fills (None: checked against the paper's numbers directly)
    "width_px": "resolution_printed", "height_px": "resolution_printed", "fps": "frame_rate_printed",
    "distance_mm": "distance_printed", "view_angle_deg": "view_angle_printed", "exposure_ms": "exposure_printed",
    "focal_length_mm": "focal_length_printed", "bit_depth": None, "dataset_images": None, "dataset_classes": None,
}
INTS = {"width_px", "height_px", "bit_depth", "dataset_images", "dataset_classes"}
TEXTS = ["role", "manufacturer", "model", "mounting_detail", "distance_to", "lens", "illumination_detail",
         "triggering", "field_of_view", "spatial_resolution", "method"]
CAMERA = _obj({
    **{k: {"type": "string"} for k in TEXTS[:3]},
    "camera_type": _enum(CAMERA_TYPES),
    "sensor_type": _enum(["CCD", "CMOS", "not stated"]),
    "colour": _enum(["monochrome", "colour", "not stated"]),
    "mounting": _enum(MOUNTINGS), "mounting_detail": {"type": "string"},
    "distance_to": {"type": "string"},
    "view_position": _enum(POSITIONS),
    "lens": {"type": "string"},
    "filters": {"type": "array", "items": {"type": "string"}},
    "illumination": _enum(ILLUMINATIONS), "illumination_detail": {"type": "string"},
    "triggering": {"type": "string"},
    "field_of_view": {"type": "string"}, "spatial_resolution": {"type": "string"},
    "imaged": {"type": "array", "items": _enum(IMAGED)},
    "analysis": _enum(ANALYSES), "method": {"type": "string"},
    "use": _enum(USES),
    "defects": {"type": "array", "items": {"type": "string"}},
    "issues": {"type": "array", "items": {"type": "string"}},
    "measurements": {"type": "array", "items": _obj({"quantity": _enum(QUANTITIES), "printed": {"type": "string"},
                                                       "value": {"type": "number"}})},
    "evidence": EVIDENCE,
})
SCHEMA = _obj({"cameras": {"type": "array", "items": CAMERA}})


def flatten(cam: dict) -> dict:
    """A camera as the model wrote it -> one flat record: "" -> None, "not stated" kept for the enums, and each
    measurement in its own field (with its "as printed" text)."""
    out = {k: v for k, v in cam.items() if k != "measurements"}
    for k in TEXTS:
        out[k] = (cam.get(k) or "").strip() or None
    for k in ("sensor_type", "colour"):
        out[k] = None if cam.get(k) in (None, "", "not stated") else cam[k]
    out["_bare"] = {}
    for m in cam.get("measurements") or []:
        q = m.get("quantity")
        if q not in QUANTITIES or m.get("value") is None or out.get(q) is not None:
            continue
        out[q] = int(round(m["value"])) if q in INTS else m["value"]
        col, text = QUANTITIES[q], (m.get("printed") or "").strip()
        if col and text and out.get(col) and text not in out[col]:
            out[col] = f"{out[col]}; {text}"          # width and height printed separately: keep both
        elif col:
            out[col] = out.get(col) or text or None
        else:
            out["_bare"][q] = (m.get("printed") or "").strip()
    return out


def local_schema() -> dict:
    import copy
    s = copy.deepcopy(SCHEMA)
    s["properties"]["cameras"]["items"]["properties"]["evidence"] = {
        "type": "array", "minItems": 1, "maxItems": 4,
        "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 20, "maxLength": 220}})}
    return s


def build_prompt() -> str:
    lst = lambda xs: ", ".join(f'"{x}"' for x in xs)
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM) or arc welding and describe each
camera the authors themselves used to watch the process WHILE it ran (in situ): welding cameras, high-speed cameras,
machine-vision cameras, near-infrared cameras, stereo set-ups, webcams. The descriptions are compared across papers,
so be exact and leave out anything the paper doesn't say.

What counts
- Cameras in THIS paper's own experiments that image the process as it happens (melt pool, arc, droplets, bead,
  wire, spatter), whether for monitoring, defect detection, measurement or control.
- Not thermal / infrared cameras that measure temperature (7.5-14 µm, radiometric): leave them out.
- Not cameras used only after the build (inspecting finished parts, microscopy), and not cameras in other people's
  work cited in the introduction or discussion. If the authors used no in-situ camera: an empty list.
- One entry per physical camera. Two identical cameras in different places are two entries.

Each camera
- `role`: what it was for, in a few words ("melt pool monitoring for defect classification").
- `camera_type`: one of {lst(CAMERA_TYPES)}.
- Text fields: "" when the paper doesn't say. Enums have "not stated".
- `manufacturer`, `model`: exactly as printed ("Xiris", "XVC-1000E"), else "". Never fill in from what you know.
- `sensor_type` (CCD / CMOS) and `colour` (monochrome / colour): only if stated.
- `measurements`: every number the paper gives for this camera, one entry each, with `quantity`, `printed` (the
  value copied with its unit as printed: "1292 × 964 pixels", "30 fps", "200 mm", "45°", "2.0 ms", "25 mm",
  "8-bit") and `value` (the number in the quantity's unit):
    width_px and height_px (the camera's resolution: two entries sharing the same `printed`), fps (frame rate),
    distance_mm, view_angle_deg, exposure_ms, focal_length_mm, bit_depth, dataset_images and dataset_classes
    (the number of images and of classes or labels if a model was trained or tested on this camera's images).
  Convert only units (0.25 in -> 6.35 mm; 150 µs -> 0.15 ms; 1 kHz -> 1000 fps). Leave out what the paper doesn't
  give. Never estimate, never add numbers up (a dataset given as 1,200 training and 300 test images: give the
  total only if the paper prints it), never take a number from a figure you can't read, never give the size images were cropped
  or resized to as the camera's resolution (put that in `method`).
- `mounting`: "tool head" if it moves with the torch or deposition head (mounted on the torch, the robot's end
  effector or the head), "fixed" if it stays in one place while the torch moves (a tripod, the machine frame, the
  cell), "other" (e.g. on its own robot or slide), or "not stated". `mounting_detail`: how the paper describes it.
- Distance: the camera's (or lens's) distance goes in `measurements`, and what it is measured to
  ("weld pool", "torch", "substrate", "arc") in `distance_to`. Only a distance the paper gives for this camera.
- `view_position`: one of {lst(POSITIONS)}; its viewing angle goes in `measurements`; say in `mounting_detail`
  what the angle is measured from if the paper says.
- `lens`: the lens as printed (its focal length goes in `measurements`).
- `filters`: each optical filter as described ("650 nm band-pass", "ND filter", "polarising filter"); empty if none.
- `illumination`: one of {lst(ILLUMINATIONS)}; `illumination_detail`: e.g. "905 nm pulsed diode laser".
- `triggering`: how frames were timed ("triggered in the base-current period", "synchronised with
  the pulsed laser"), else "".
- `field_of_view`, `spatial_resolution` (e.g. "0.05 mm/pixel"): as printed, else "".
- `imaged`: what the images show, from {lst(IMAGED)}.
- `analysis`: one of {lst(ANALYSES)}; `method`: the method in a few words ("CNN (ResNet-50) classifier",
  "U-Net segmentation", "thresholding and edge detection"), including any crop or resize of the images.
- `use`: one of {lst(USES)}.
- `defects`: the defects or irregularities this camera's images were used to detect, short names.
- `issues`: problems or limitations the authors report with this camera or vision sensing in their set-up, a few
  words each, only what the paper says ("arc glare saturates the melt pool", "spatter hides the pool edge",
  "fumes blur the image", "only the surface is visible, not internal pores", "small dataset"); empty if none.
- `evidence`: one to four quotes copied word for word from the pages they cite (6 to 30 words, no "...", no joining
  two places), together covering the camera's name and its key settings. Pages are marked === PAGE n ===."""


def prepare(con, slug: str, vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(), f"Paper: {p['title']}\n\nPaper text:\n\n{ex.paper_text(slug)}"


def cost_of(usage, model_id: str) -> float:
    g = lambda k: getattr(usage, k, 0) or 0
    prompt = g("input_tokens") + g("cache_read_input_tokens") + g("cache_creation_input_tokens")
    pin, pout = HAIKU_LONG if model_id.startswith("claude-haiku") and prompt > 100_000 else \
        PRICES.get(model_id, PRICES["claude-opus-5-5"])
    return (g("input_tokens") * pin + g("output_tokens") * pout + g("cache_creation_input_tokens") * pin * 1.25
            + g("cache_read_input_tokens") * pin * 0.1) / 1e6


def estimate(slugs: list[str], model_id: str | None = None) -> tuple[int, float]:
    m = model_id or model()
    tokens = sum(len(ex.paper_text(s)) // 4 for s in slugs)
    if m.startswith("claude-haiku"):
        tokens = int(tokens * 1.3)
    pin, pout = PRICES.get(m, PRICES["claude-opus-5-5"])
    return tokens, tokens / 1e6 * pin + len(slugs) * 2000 / 1e6 * pout


def _claude_reply(system: str, user: str, slug: str, log, model_id: str | None = None, schema: dict | None = None):
    import anthropic
    from .triage import call_with_retry
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder."); return None
    m = model_id or model()

    def call():
        with ex.client().messages.stream(
            model=m, max_tokens=MAX_TOKENS,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": schema or SCHEMA}},
        ) as stream:
            return stream.get_final_message()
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
    if msg.stop_reason in ("refusal", "max_tokens"):
        log(f"{slug[:50]}: no answer ({msg.stop_reason}); not saved."); return None
    text = next((b.text for b in msg.content if b.type == "text"), "")
    cost = cost_of(msg.usage, msg.model)
    meta = {"extractor": f"{msg.model} via Claude API", "backend": "claude", "effort": EFFORT,
            "usage": msg.usage.to_dict() if hasattr(msg.usage, "to_dict") else {}, "cost_usd": round(cost, 5)}
    return text, meta, f"${cost:.3f}"


def _lmstudio_reply(system: str, user: str, slug: str, log, model_id: str | None = None, schema: dict | None = None):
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
        text, info = localllm.complete(m["id"], system, user, schema or local_schema())
    except RuntimeError as e:
        log(f"{slug[:50]}: {e}"); return None
    meta = {"extractor": f"{info['model']} via LM Studio (local)", "backend": "lmstudio",
            "usage": {k: info[k] for k in ("prompt_tokens", "completion_tokens")}, "seconds": info["seconds"],
            "cost_usd": 0.0}
    return text, meta, f"local, {info['seconds'] / 60:.1f} min"


# ---------------------------------------------------------------- checking

NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?![\d.])|\d+(?:[.,]\d+)?")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").replace("\u2009", " ")


def numbers_in(text: str) -> list[float]:
    """The numbers in a value as printed: "1,000 fps" -> [1000], "0,15 ms" -> [0.15], "1292 × 964" -> [1292, 964]."""
    out = []
    for m in NUM.finditer(_norm(text)):
        g = m.group()
        g = g.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", g) else g.replace(",", ".")
        out.append(float(g))
    return out


def paper_numbers(text: str) -> set[float]:
    """Every number printed in the paper, read both ways a comma allows ("1,200" as 1200 and as 1.2, never 200)."""
    t = _norm(text)
    t = t + "\n" + re.sub(r"(\d)\s+\.(\d)", r"\1.\2",                    # and "88 .65": read it as 88.65 too
                           re.sub(r"(\d)\s+,(\d{3})(?!\d)", r"\1,\2", t))  # PDF text breaks "20 ,000": read it as 20,000 too
    nums = set(numbers_in(t))
    nums |= {float(m.group().replace(",", ".")) for m in re.finditer(r"(?<![\d.,])\d+(?:[.,]\d+)?", t)}
    return nums


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-6, 0.005 * max(abs(a), abs(b)))


def _letters(text: str) -> str:
    """Letters and digits in any script (the usual check keeps only a-z and 0-9, which empties a Chinese quote)."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).lower())


def _check_any_script(pages: dict, page: int, quote: str, q):
    """For quotes mostly in a non-Latin script: look for them with every letter kept. At least 8 characters."""
    want = _letters(quote)
    if len(want) < 8:
        return q
    if want in _letters(pages.get(page, "")):
        q.result, q.found_page = "found", page
    else:
        for n, t in pages.items():
            if want in _letters(t):
                q.result, q.found_page = "wrong_page", n
                break
    if q.result != "not_found" and "words" in (q.note or ""):
        q.note = ""                                   # word counts mean little without spaces between words
    return q


def check(slug: str, cameras: list[dict]) -> list[dict]:
    """Each camera with status (verified | flagged), problems, and each quote's result."""
    from .equipment import _in_paper, company
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    compact_all = "".join(compact_pages.values())
    printed = paper_numbers("\n".join(pages.values()))
    out = []
    for cam in map(flatten, cameras):
        problems, quotes = [], []
        for ev in cam.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(ev.get("page") or 0), ev.get("quote") or "")
            if q.result == "not_found" and len(compact(ev.get("quote") or "")) < 10:
                q = _check_any_script(pages, int(ev.get("page") or 0), ev.get("quote") or "", q)
            quotes.append({"page": ev.get("page"), "quote": ev.get("quote"), "result": q.result,
                           "found_page": q.found_page, "note": q.note})
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        maker = cam.get("manufacturer")
        if maker and not (_in_paper(maker, compact_all) or _in_paper(company(maker) or "", compact_all)):
            problems.append(f"manufacturer \"{maker}\" isn't printed in the paper")
        if cam.get("model") and not _in_paper(cam["model"], compact_all):
            problems.append(f"model \"{cam['model']}\" isn't printed in the paper")
        # resolution: both numbers printed, and the width and height among them
        res = cam.get("resolution_printed")
        if res:
            missing = [n for n in numbers_in(res) if not any(_close(n, p) for p in printed)]
            if missing:
                problems.append(f"resolution \"{res}\" isn't printed in the paper")
            got = numbers_in(res)
            for k in ("width_px", "height_px"):
                if cam.get(k) is not None and not any(_close(cam[k], n) for n in got):
                    problems.append(f"{k.replace('_px', '')} {cam[k]} doesn't match \"{res}\"")
        elif cam.get("width_px") or cam.get("height_px"):
            problems.append("resolution given without the value as printed")
        for field, (num, _unit, converted) in NUMBERS.items():
            text, value = cam.get(field), cam.get(num)
            label = field.replace("_printed", "").replace("_", " ")
            if not text:
                if value is not None:
                    problems.append(f"{label} {value} given without the value as printed")
                continue
            got = numbers_in(text)
            if not got or any(not any(_close(n, p) for p in printed) for n in got):
                problems.append(f"{label} \"{text}\" isn't printed in the paper")
            elif value is not None and not any(_close(value, n) for n in got) \
                    and not re.search(converted, text, re.I):
                problems.append(f"{label} {value} doesn't match \"{text}\"")
        for q, text in cam.pop("_bare").items():
            if not any(_close(cam[q], p) for p in printed):
                problems.append(f"{q.replace('_', ' ')} {cam[q]} isn't printed in the paper")
        out.append(dict(cam, status="flagged" if problems else "verified", problems=problems, quotes=quotes))
    return out


# ---------------------------------------------------------------- saving

COLUMNS = ["role", "camera_type", "manufacturer", "model", "sensor_type", "colour", "bit_depth", "resolution_printed",
           "width_px", "height_px", "frame_rate_printed", "fps", "mounting", "mounting_detail", "distance_printed",
           "distance_mm", "distance_to", "view_position", "view_angle_printed", "view_angle_deg", "lens",
           "focal_length_printed", "focal_length_mm", "illumination", "illumination_detail", "exposure_printed",
           "exposure_ms", "triggering", "field_of_view", "spatial_resolution", "analysis", "method", "use",
           "dataset_images", "dataset_classes"]
LISTS = ["filters", "imaged", "defects", "issues"]


def ingest(con, slug: str) -> tuple[int, int]:
    """(verified, flagged): check data/vision/<slug>.json and replace this paper's rows in vision_cameras."""
    from .equipment import company
    data = json.loads((VISION_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("cameras") or [])
    meta = data.get("_meta") or {}
    cols = COLUMNS + LISTS + ["maker", "status", "problems", "evidence"]
    with con:
        con.execute("DELETE FROM vision_cameras WHERE paper_id = ?", (p["id"],))
        for i, cam in enumerate(checked, start=1):
            vals = [cam.get(c) for c in COLUMNS] + [json.dumps(cam.get(c) or [], ensure_ascii=False) for c in LISTS] \
                + [company(cam.get("manufacturer")), cam["status"], "; ".join(cam["problems"]) or None,
                   json.dumps(cam["quotes"], ensure_ascii=False)]
            con.execute(f"INSERT INTO vision_cameras (paper_id, position, {', '.join(cols)}) "
                        f"VALUES (?, ?, {', '.join('?' * len(cols))})", [p["id"], i] + vals)
        con.execute("UPDATE papers SET vision_by = ?, vision_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(c["status"] == "verified" for c in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print) -> bool:
    VISION_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (VISION_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/vision/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("cameras"), list):
        log(f"{slug[:50]}: reply isn't a camera list; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (VISION_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug)
    log(f"{slug[:50]}: {v + fl} camera(s); {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Read several papers for their cameras: several at once with the Claude API, one at a time locally."""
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
    model_id = model_id if model_id in MODELS else None
    reply = _claude_reply if backend == "claude" else _lmstudio_reply
    log(f"Reading {len(preps)} paper(s) for camera set-ups with "
        + ((model_id or model()) if backend == "claude" else "the local model"))

    def save(item, got):
        slug = item[0]
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        ok = bool(got) and save_reply(con, slug, *got, log=log)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    run = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log, model_id), save,
                       workers=WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                       item_timeout=900 if backend == "claude" else 3600)
    stats["stopped"] = run["stopped"]
    if stats["done"] and ex.has_credentials():          # put the new issues in categories (a fraction of a cent)
        from . import issues
        issues.group(con, ["vision"], log=log)
    log(f"Cameras: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
