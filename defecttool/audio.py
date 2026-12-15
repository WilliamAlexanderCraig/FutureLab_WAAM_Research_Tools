"""Microphone pass: a separate read of the papers that listen to the process (or the part) with a microphone, an
acoustic emission sensor or an accelerometer, listing each sensor's set-up so the set-ups can be compared across
papers: the sensor and its type, where it sits (tool head, fixed in the cell, on the part, on the table), its
frequency range and sample rate, distance and angle to the arc, in situ or post-process, the acquisition chain,
the analysis, the frequency bands that mattered, and the issues the authors ran into.

Like the camera pass (vision.py) it doesn't touch the defect extraction: its own replies (data/audio/<slug>.json),
its own table (audio_sensors), its own record of which papers have been done (papers.audio_by / audio_on).
Which papers: those with a detection by a sensor in the Acoustic group (vocab/groups.yaml), in situ or after the
build; papers that only mention microphones or acoustic emission can be added from the Microphones page.

The same checks as the camera pass: every sensor needs quotes found in the paper, its make and model must be
printed there, and every number "as printed" must be printed in the paper, with the number given for comparison
matching it after a unit change (kHz -> Hz, cm -> mm, V/Pa -> mV/Pa). A sensor failing a check is kept but flagged.
"""

from __future__ import annotations

import datetime
import json
import re

from . import DATA, TEXT_DIR
from . import extract as ex
from . import vision as vis
from .pdftext import read_pages

AUDIO_DIR = DATA / "audio"
MODELS = vis.MODELS

SENSOR_KINDS = ["Condenser or measurement microphone", "Dynamic microphone", "Electret or MEMS microphone",
                "Optical (membrane-free) microphone", "Microphone (type not stated)",
                "Contact acoustic emission sensor (piezoelectric)", "Accelerometer or vibration sensor",
                "Other acoustic sensor"]
PLACEMENTS = {"tool head": "On the tool head (moves with the torch: torch, robot flange, deposition head)",
              "fixed": "Fixed in the cell, not touching the part (stand, tripod, frame, enclosure wall)",
              "on the part": "In contact with the part, substrate or build plate",
              "on the table or fixture": "In contact with the table, clamps or fixture",
              "other": "Other (e.g. on its own robot, or on the wire feeder)", "not stated": "Not stated"}
POSITIONS = ["in front of the torch", "behind the torch", "beside the torch", "above the arc", "below the part",
             "other", "not stated"]
DIRECTIVITIES = ["omnidirectional", "cardioid or directional", "not stated"]
TIMINGS = ["in situ", "post-process", "both"]
DOMAINS = ["time domain (amplitude, RMS, energy)", "frequency (FFT, PSD)", "time-frequency (STFT, spectrogram)",
           "wavelet", "MFCC or other audio features", "AE hit features (counts, rise time, energy)",
           "raw waveform into a model", "other"]
ANALYSES = ["signal processing and thresholds", "machine learning", "both", "by ear or by eye", "not stated"]
USES = vis.USES

# quantity -> (the "as printed" column it fills or None, the factors a printed number may be multiplied by)
HZ = (1, 1e3, 1e6)
QUANTITIES = {
    "freq_low_hz": ("frequency_range_printed", HZ), "freq_high_hz": ("frequency_range_printed", HZ),
    "sample_rate_hz": ("sample_rate_printed", HZ),
    "distance_mm": ("distance_printed", (1, 10, 1000, 25.4)),
    "angle_deg": ("angle_printed", (1,)),
    "sensitivity_mv_pa": ("sensitivity_printed", (1, 1000)),
    "gain_db": ("gain_printed", (1,)),
    "bit_depth": (None, (1,)), "dataset_samples": (None, (1,)), "dataset_classes": (None, (1,)),
}
INTS = {"bit_depth", "dataset_samples", "dataset_classes"}
PRINTED = list(dict.fromkeys(col for col, _ in QUANTITIES.values() if col))
TEXTS = ["role", "manufacturer", "model", "daq", "amplifier", "placement_detail", "distance_to", "coupling",
         "filtering", "synchronisation", "noise_handling", "method"]

_obj, _enum = vis._obj, vis._enum
SENSOR = _obj({
    **{k: {"type": "string"} for k in TEXTS[:3]},
    "sensor_kind": _enum(SENSOR_KINDS),
    "directivity": _enum(DIRECTIVITIES),
    "timing": _enum(TIMINGS),
    "placement": _enum(PLACEMENTS), "placement_detail": {"type": "string"},
    "relative_position": _enum(POSITIONS),
    "distance_to": {"type": "string"},
    "coupling": {"type": "string"},
    "daq": {"type": "string"}, "amplifier": {"type": "string"},
    "filtering": {"type": "string"}, "synchronisation": {"type": "string"},
    "noise_handling": {"type": "string"},
    "fused_with": {"type": "array", "items": {"type": "string"}},
    "domains": {"type": "array", "items": _enum(DOMAINS)},
    "analysis": _enum(ANALYSES), "method": {"type": "string"},
    "use": _enum(USES),
    "useful_bands": {"type": "array", "items": {"type": "string"}},
    "defects": {"type": "array", "items": {"type": "string"}},
    "issues": {"type": "array", "items": {"type": "string"}},
    "measurements": {"type": "array", "items": _obj({"quantity": _enum(QUANTITIES), "printed": {"type": "string"},
                                                       "value": {"type": "number"}})},
    "evidence": vis.EVIDENCE,
})
SCHEMA = _obj({"sensors": {"type": "array", "items": SENSOR}})


def local_schema() -> dict:
    import copy
    s = copy.deepcopy(SCHEMA)
    s["properties"]["sensors"]["items"]["properties"]["evidence"] = {
        "type": "array", "minItems": 1, "maxItems": 4,
        "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 20, "maxLength": 220}})}
    return s


def flatten(sensor: dict) -> dict:
    """A sensor as the model wrote it -> one flat record: "" -> None, each measurement in its own field, with its
    "as printed" text (a range printed in two places keeps both)."""
    out = {k: v for k, v in sensor.items() if k != "measurements"}
    for k in TEXTS:
        out[k] = (sensor.get(k) or "").strip() or None
    out["_bare"] = {}
    for m in sensor.get("measurements") or []:
        q = m.get("quantity")
        if q not in QUANTITIES or m.get("value") is None or out.get(q) is not None:
            continue
        out[q] = int(round(m["value"])) if q in INTS else m["value"]
        col, text = QUANTITIES[q][0], (m.get("printed") or "").strip()
        if col and text and out.get(col) and text not in out[col]:
            out[col] = f"{out[col]}; {text}"
        elif col:
            out[col] = out.get(col) or text or None
        else:
            out["_bare"][q] = text
    return out


# ---------------------------------------------------------------- which papers

def candidates(con) -> list[str]:
    """Papers with at least one detection by an Acoustic-group sensor, in situ or after the build."""
    from .groups import Groups
    G = Groups.load()
    rows = con.execute(
        "SELECT DISTINCT p.slug, d.sensor, d.sensor_category FROM detection_overview d JOIN examples e ON e.id = d.example_id "
        "JOIN papers p ON p.id = e.paper_id WHERE d.purpose = 'detection' AND d.support <> 'unsupported'").fetchall()
    return sorted({r["slug"] for r in rows if G.of("sensor", r["sensor"], r["sensor_category"]) == "Acoustic"})


MENTION = ("microphone", "acoustic emission", "acoustic sensor", " ae sensor", "audible sound", "arc sound",
           "welding sound")
MIN_MENTIONS = 5
_MENTIONS: dict[str, tuple[float, int]] = {}     # slug -> (text file's mtime, mentions), so the page stays quick


def mention_count(slug: str) -> int:
    f = TEXT_DIR / f"{slug}.txt"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return 0
    if _MENTIONS.get(slug, (None,))[0] != mtime:
        t = f.read_text(errors="ignore").lower()
        _MENTIONS[slug] = (mtime, sum(t.count(w) for w in MENTION))
    return _MENTIONS[slug][1]


def mentions(con) -> list[str]:
    """Papers (not reviews) outside candidates() whose text mentions microphones or acoustic emission at least
    MIN_MENTIONS times: likely acoustic set-ups the defect extraction hasn't reached or didn't list."""
    cands = set(candidates(con))
    return [r["slug"] for r in con.execute("SELECT slug FROM papers WHERE coalesce(paper_type, '') <> 'review' ORDER BY slug")
            if r["slug"] not in cands and mention_count(r["slug"]) >= MIN_MENTIONS]


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT slug FROM papers WHERE audio_on IS NOT NULL")}


def to_do(con) -> list[str]:
    d = done(con)
    return [s for s in candidates(con) if s not in d]


# ---------------------------------------------------------------- the request

def build_prompt() -> str:
    lst = lambda xs: ", ".join(f'"{x}"' for x in xs)
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM) or arc welding and describe each
acoustic sensor the authors themselves used: airborne microphones, contact acoustic emission (AE) sensors and
accelerometers or vibration sensors, listening to the process while it ran (in situ) or to the part afterwards
(post-process, e.g. AE during a tensile or fatigue test). The descriptions are compared across papers, so be exact
and leave out anything the paper doesn't say.

What counts
- Sensors in THIS paper's own experiments. Not sensors in other people's work cited in the introduction or
  discussion, and not active ultrasonic testing (a transducer sending pulses into the part is NDT, not listening).
  If the authors used no acoustic sensor: an empty list.
- One entry per physical sensor. Two identical microphones in different places are two entries.

Each sensor
- `role`: what it was for, in a few words ("airborne arc sound for porosity detection").
- `sensor_kind`: one of {lst(SENSOR_KINDS)}. "Microphone (type not stated)" when the paper only says microphone;
  "Contact acoustic emission sensor (piezoelectric)" for any AE sensor on the part or specimen, even if its type
  isn't stated.
- `directivity`: one of {lst(DIRECTIVITIES)} (polar pattern of a microphone, only if stated).
- `timing` is about the build, not the test: "in situ" (listening while metal is deposited or welded),
  "post-process" (listening to a finished part or specimen, e.g. AE during a tensile, fatigue or bending test,
  even if the paper calls that test "in-situ"), or "both".
- Text fields: "" when the paper doesn't say. Enums have "not stated".
- `manufacturer`, `model`: exactly as printed ("G.R.A.S.", "40PH"; "Shure", "SM57"), else "". Never fill in from
  what you know.
- `measurements`: every number the paper gives for this sensor, one entry each, with `quantity`, `printed` (the
  value copied with its unit as printed: "20 Hz to 20 kHz", "48 kHz", "250 mm", "20°", "25 mV/Pa", "40 dB",
  "16-bit") and `value` (the number in the quantity's unit):
    freq_low_hz and freq_high_hz (the sensor's frequency range or response: two entries sharing the same
    `printed`), sample_rate_hz (the rate this sensor's signal was digitised at), distance_mm, angle_deg,
    sensitivity_mv_pa, gain_db (pre-amplifier gain), bit_depth, dataset_samples and dataset_classes (the number
    of recordings, clips or segments and of classes or labels if a model was trained or tested on this sensor).
  Convert only units (20 kHz -> 20000 Hz; 1.2 MHz -> 1200000 Hz; 25 cm -> 250 mm; 0.025 V/Pa -> 25 mV/Pa). Leave
  out what the paper doesn't give. Never estimate, never add numbers up (a dataset given as 1,200 training and 300
  test clips: give the total only if the paper prints it), never take a number from a figure you can't read, and
  never give a filter's cut-off or a band that was analysed as the sensor's frequency range.
- `placement`: "tool head" if it moves with the torch (on the torch, the robot flange, the deposition head),
  "fixed" if it stays in one place in the cell without touching the part (a stand, tripod, frame, enclosure),
  "on the part" if it touches the part, substrate or build plate (contact AE sensors, accelerometers),
  "on the table or fixture" if it touches the table, clamps or fixture, "other", or "not stated".
  `placement_detail`: how the paper describes it.
- Distance: the sensor's distance goes in `measurements`, and what it is measured to ("arc", "weld pool",
  "torch", "workpiece surface", "deposition start") in `distance_to`. Only a distance the paper gives.
- `relative_position`: one of {lst(POSITIONS)}; its angle goes in `measurements`; say in `placement_detail` what the angle
  is measured from ("20° to the substrate surface", "parallel to the torch").
- `coupling` (contact sensors): how it is attached ("couplant gel and magnetic holder", "waveguide", "clamped"),
  else "".
- `daq`: the data acquisition hardware as printed ("NI 9234"); `amplifier`: the pre-amplifier, signal conditioner
  or power supply ("Palmer PAN 48 phantom power", "40 dB pre-amplifier").
- `filtering`: hardware or software filtering as printed ("internal 30-500 kHz band-pass", "500 Hz high-pass").
- `synchronisation`: how the recording was started or synchronised with other signals ("trigger from the CNC
  controller"), else "".
- `noise_handling`: what was done about background noise (an enclosure, subtracting the shielding-gas noise,
  denoising), else "".
- `fused_with`: other signals analysed together with this one ("welding current", "arc voltage", "camera").
- `domains`: how the signal was analysed, from {lst(DOMAINS)}.
- `analysis`: one of {lst(ANALYSES)}; `method`: the method in a few words ("CNN on mel spectrograms",
  "SVM on wavelet energy", "RMS threshold"), including window length or overlap if given.
- `use`: one of {lst(USES)}.
- `useful_bands`: frequency bands the paper found linked to the process or the defects, as printed
  ("3.15-4 kHz", "around 80 kHz"); empty if none.
- `defects`: the defects or irregularities this sensor was used to detect, short names.
- `issues`: problems or limitations the authors report with this sensor or acoustic sensing in their set-up, a
  few words each, only what the paper says ("ambient noise in the cell", "shielding gas flow noise overlaps the
  process bands", "sound level depends on distance and angle", "sensor heating on the substrate"); empty if none.
- `evidence`: one to four quotes copied word for word from the pages they cite (6 to 30 words, no "...", no
  joining two places), together covering the sensor's name and its key settings. Pages are marked === PAGE n ===."""


def prepare(con, slug: str, vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(), f"Paper: {p['title']}\n\nPaper text:\n\n{ex.paper_text(slug)}"


# ---------------------------------------------------------------- checking

def _matches(value: float, numbers: list[float], factors) -> bool:
    return any(vis._close(abs(value), n * f) for n in numbers for f in factors)   # "−26 dB": the sign isn't read


def check(slug: str, sensors: list[dict]) -> list[dict]:
    """Each sensor with status (verified | flagged), problems, and each quote's result."""
    from .equipment import _in_paper, company
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    compact_all = "".join(compact_pages.values())
    printed = vis.paper_numbers("\n".join(pages.values()))
    in_paper = lambda n: any(vis._close(n, p) for p in printed)
    out = []
    for s in map(flatten, sensors):
        problems, quotes = [], []
        for ev in s.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(ev.get("page") or 0), ev.get("quote") or "")
            if q.result == "not_found" and len(compact(ev.get("quote") or "")) < 10:
                q = vis._check_any_script(pages, int(ev.get("page") or 0), ev.get("quote") or "", q)
            quotes.append({"page": ev.get("page"), "quote": ev.get("quote"), "result": q.result,
                           "found_page": q.found_page, "note": q.note})
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        maker = s.get("manufacturer")
        if maker and not (_in_paper(maker, compact_all) or _in_paper(company(maker) or "", compact_all)):
            problems.append(f"manufacturer \"{maker}\" isn't printed in the paper")
        if s.get("model") and not _in_paper(s["model"], compact_all):
            problems.append(f"model \"{s['model']}\" isn't printed in the paper")
        for col in PRINTED:
            text = s.get(col)
            label = col.replace("_printed", "").replace("_", " ")
            if text and (not vis.numbers_in(text) or not all(in_paper(n) for n in vis.numbers_in(text))):
                problems.append(f"{label} \"{text}\" isn't printed in the paper")
        for q, (col, factors) in QUANTITIES.items():
            if s.get(q) is None or not col:
                continue
            label = q.rsplit("_", 1)[0].replace("_", " ") if q != "sensitivity_mv_pa" else "sensitivity"
            if not s.get(col):
                problems.append(f"{label} {s[q]:g} given without the value as printed")
            elif not _matches(s[q], vis.numbers_in(s[col]), factors):
                problems.append(f"{label} {s[q]:g} doesn't match \"{s[col]}\"")
        for q in s.pop("_bare"):
            if not in_paper(s[q]):
                problems.append(f"{q.replace('_', ' ')} {s[q]} isn't printed in the paper")
        for band in s.get("useful_bands") or []:
            if not vis.numbers_in(band) or not all(in_paper(n) for n in vis.numbers_in(band)):
                problems.append(f"band \"{band}\" isn't printed in the paper")
        out.append(dict(s, status="flagged" if problems else "verified", problems=problems, quotes=quotes))
    return out


# ---------------------------------------------------------------- saving

COLUMNS = ["role", "sensor_kind", "manufacturer", "model", "directivity", "timing", "frequency_range_printed",
           "freq_low_hz", "freq_high_hz", "sample_rate_printed", "sample_rate_hz", "bit_depth", "sensitivity_printed",
           "sensitivity_mv_pa", "placement", "placement_detail", "relative_position", "distance_printed", "distance_mm",
           "distance_to", "angle_printed", "angle_deg", "coupling", "daq", "amplifier", "gain_printed", "gain_db",
           "filtering", "synchronisation", "noise_handling", "analysis", "method", "use", "dataset_samples",
           "dataset_classes"]
LISTS = ["fused_with", "domains", "useful_bands", "defects", "issues"]


def ingest(con, slug: str) -> tuple[int, int]:
    """(verified, flagged): check data/audio/<slug>.json and replace this paper's rows in audio_sensors."""
    from .equipment import company
    data = json.loads((AUDIO_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("sensors") or [])
    meta = data.get("_meta") or {}
    cols = COLUMNS + LISTS + ["maker", "status", "problems", "evidence"]
    with con:
        con.execute("DELETE FROM audio_sensors WHERE paper_id = ?", (p["id"],))
        for i, s in enumerate(checked, start=1):
            vals = [s.get(c) for c in COLUMNS] + [json.dumps(s.get(c) or [], ensure_ascii=False) for c in LISTS] \
                + [company(s.get("manufacturer")), s["status"], "; ".join(s["problems"]) or None,
                   json.dumps(s["quotes"], ensure_ascii=False)]
            con.execute(f"INSERT INTO audio_sensors (paper_id, position, {', '.join(cols)}) "
                        f"VALUES (?, ?, {', '.join('?' * len(cols))})", [p["id"], i] + vals)
        con.execute("UPDATE papers SET audio_by = ?, audio_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(s["status"] == "verified" for s in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print) -> bool:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (AUDIO_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/audio/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("sensors"), list):
        log(f"{slug[:50]}: reply isn't a sensor list; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (AUDIO_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug)
    log(f"{slug[:50]}: {v + fl} acoustic sensor(s); {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Read several papers for their acoustic sensors: several at once with the Claude API, one at a time locally."""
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
    schema = SCHEMA if backend == "claude" else local_schema()
    reply = vis._claude_reply if backend == "claude" else vis._lmstudio_reply
    log(f"Reading {len(preps)} paper(s) for microphones and acoustic sensors with "
        + ((model_id or vis.model()) if backend == "claude" else "the local model"))

    def save(item, got):
        slug = item[0]
        if isinstance(got, Exception):
            log(f"{slug[:50]}: error: {got!r}"); got = None
        ok = bool(got) and save_reply(con, slug, *got, log=log)
        stats["done" if ok else "failed"] += 1
        if progress:
            progress(stats["done"] + stats["failed"], len(preps))

    run = parallel.run(preps, lambda item: reply(item[1][1], item[1][2], item[0], log, model_id, schema), save,
                       workers=vis.WORKERS if backend == "claude" else 1, log=log, should_stop=should_stop,
                       item_timeout=900 if backend == "claude" else 3600)
    stats["stopped"] = run["stopped"]
    if stats["done"] and ex.has_credentials():          # put the new issues in categories (a fraction of a cent)
        from . import issues
        issues.group(con, ["audio"], log=log)
    log(f"Microphones: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
