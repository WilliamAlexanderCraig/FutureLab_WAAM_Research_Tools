"""Issues the papers report with their cameras (vision.py) and microphones / acoustic sensors (audio.py), grouped
into a fixed set of categories per kind, so they can be counted and compared.

The categories were drawn up from the issues themselves; Claude Haiku puts each issue in one (a fraction of a cent
for all of them), and the result is kept in the issue_categories table, keyed by the issue's text, so an issue is
only grouped once. New issues are grouped when the camera or microphone pass finishes, or from the tab.
"""

from __future__ import annotations

import json

OTHER = "Other"
CATEGORIES = {
    "vision": {
        "Arc light and glare": "the arc's brightness saturates or overexposes the image, dynamic range, flicker",
        "Spatter, fumes and smoke": "spatter, fume, smoke or vapour blocking or blurring the view, spatter on the lens",
        "Lighting and reflections": "uneven or changing illumination, reflective or shiny surfaces, shadows, low contrast",
        "Viewing angle, occlusion and placement": "the torch, wire or nozzle hiding the area, field of view, angle, "
                                                  "distance, mounting, the camera moving or vibrating",
        "Camera hardware limits": "resolution, frame rate, exposure, filters, depth of field, heat, cost of the camera",
        "Only the surface is visible": "internal defects (pores, lack of fusion) can't be seen, only indirect signs, "
                                       "weak or ambiguous defect signatures",
        "Data, labelling and generalisation": "small or imbalanced dataset, manual labelling, overfitting, poor "
                                              "transfer to other materials, parameters or set-ups",
        "Processing speed and calibration": "computation time, real-time limits, calibration, measurement accuracy, "
                                            "synchronisation with other signals",
    },
    "audio": {
        "Ambient and machine noise": "background noise in the cell or factory: fans, fume extraction, motors, robots, "
                                     "reverberation, electromagnetic interference, vibration of fixtures or machines",
        "Process noise masking the signal": "noise from the process itself (shielding gas, spatter, arc chaos, "
                                            "welding energy) overlapping or masking the defect signal",
        "Distance, placement and mounting": "sound level depends on distance or angle, attenuation along the part, "
                                            "heat forcing a standoff, mounting or remounting the sensor, coupling",
        "Sensor and acquisition limits": "bandwidth, sampling rate, ADC quality, calibration, resonance, saturation or "
                                         "clipping, temperature sensitivity, number of channels",
        "Weak or ambiguous defect signatures": "defect signals weak, hard to see, no clear peaks or bands, can't tell "
                                               "the defect type, small cracks inconspicuous",
        "Variation between parts, materials and set-ups": "responses differ between specimens, materials, equipment "
                                                          "or welding types, thresholds need retuning, poor transfer",
        "Data, labelling and analysis methods": "small or imbalanced dataset, few defect samples, false positives, "
                                                "feature selection, limits of FFT or other analysis methods",
        "Synchronisation and data handling": "aligning recordings with other signals, start times, data volume, "
                                             "non-continuous output",
    },
}
LABEL = {"vision": "cameras", "audio": "microphones and acoustic sensors"}


def rows(con, kind: str, nobeam: bool = False) -> list[dict]:
    """Every reported issue: {issue, slug, title, sensor}, one per issue per camera or sensor."""
    if kind == "vision":
        sql = ("SELECT v.issues, p.slug, p.title, trim(coalesce(v.maker, '') || ' ' || coalesce(v.model, '')) name, "
               "v.camera_type kind FROM vision_cameras v JOIN papers p ON p.id = v.paper_id")
    else:
        sql = ("SELECT a.issues, p.slug, p.title, trim(coalesce(a.maker, '') || ' ' || coalesce(a.model, '')) name, "
               "a.sensor_kind kind FROM audio_sensors a JOIN papers p ON p.id = a.paper_id")
    out = []
    for r in con.execute(sql + (" WHERE p.wire_beam = 0" if nobeam else "")):
        for i in json.loads(r["issues"] or "[]"):
            if i and i.strip():
                out.append({"issue": i.strip(), "slug": r["slug"], "title": r["title"],
                            "sensor": r["name"] or r["kind"]})
    return out


def categories(con, kind: str) -> dict[str, str]:
    return {r[0]: r[1] for r in con.execute("SELECT issue, category FROM issue_categories WHERE kind = ?", (kind,))}


def ungrouped(con, kind: str) -> list[str]:
    done = categories(con, kind)
    return sorted({r["issue"] for r in rows(con, kind)} - set(done))


def summary(con, kind: str, nobeam: bool = False) -> dict:
    """Per category: issues, papers, and the issues themselves; plus how many are still ungrouped."""
    cat = categories(con, kind)
    order = list(CATEGORIES[kind]) + [OTHER]
    groups = {c: {"category": c, "description": CATEGORIES[kind].get(c, "anything else"), "items": [], "papers": set()}
              for c in order}
    waiting = 0
    for r in rows(con, kind, nobeam):
        c = cat.get(r["issue"])
        if c is None:
            waiting += 1
            continue
        g = groups.get(c) or groups[OTHER]
        g["items"].append(r)
        g["papers"].add(r["slug"])
    table = [g | {"n": len(g["items"]), "n_papers": len(g["papers"])} for g in groups.values() if g["items"]]
    table.sort(key=lambda g: (g["category"] == OTHER, -g["n"]))
    return {"table": table, "total": sum(g["n"] for g in table), "waiting": waiting, "order": order,
            "papers": len({r["slug"] for g in table for r in g["items"]})}


def build_prompt(kind: str) -> str:
    cats = "\n".join(f'- "{c}": {d}' for c, d in CATEGORIES[kind].items())
    return f"""You sort problems that research papers report with their {LABEL[kind]} (used to monitor arc welding or
wire-arc additive manufacturing) into categories. Each problem is a short phrase, numbered. Put each one in the single
category that fits it best:
{cats}
- "{OTHER}": only if none of the above fits.
Answer with every number exactly once."""


def schema(kind: str) -> dict:
    cats = list(CATEGORIES[kind]) + [OTHER]
    item = {"type": "object", "properties": {"n": {"type": "integer"}, "category": {"type": "string", "enum": cats}},
            "required": ["n", "category"], "additionalProperties": False}
    return {"type": "object", "properties": {"results": {"type": "array", "items": item}},
            "required": ["results"], "additionalProperties": False}


BATCH = 120


def group(con, kinds=("vision", "audio"), log=print, model_id: str | None = None) -> dict:
    """Put every ungrouped issue in a category with Claude (one request per 120 issues). Returns counts per kind."""
    from . import vision as vis
    stats = {}
    for kind in kinds:
        todo = ungrouped(con, kind)
        stats[kind] = 0
        if not todo:
            continue
        log(f"Grouping {len(todo)} {LABEL[kind]} issue(s) into categories")
        for start in range(0, len(todo), BATCH):
            chunk = todo[start:start + BATCH]
            user = "\n".join(f"{i}. {t}" for i, t in enumerate(chunk, start=1))
            got = vis._claude_reply(build_prompt(kind), user, f"issues-{kind}", log, model_id, schema(kind))
            if not got:
                log(f"{kind}: no answer; these issues stay ungrouped"); continue
            text, meta, cost = got
            try:
                answer = json.loads(text)["results"]
            except (json.JSONDecodeError, KeyError, TypeError):
                log(f"{kind}: the answer wasn't valid JSON; these issues stay ungrouped"); continue
            valid = set(CATEGORIES[kind]) | {OTHER}
            with con:
                for a in answer:
                    n = a.get("n")
                    if isinstance(n, int) and 1 <= n <= len(chunk) and a.get("category") in valid:
                        con.execute("INSERT OR REPLACE INTO issue_categories (kind, issue, category, grouped_by) "
                                    "VALUES (?, ?, ?, ?)", (kind, chunk[n - 1], a["category"], meta.get("extractor")))
                        stats[kind] += 1
            log(f"{kind}: {stats[kind]} grouped ({cost})")
    return stats
