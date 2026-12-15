"""Accuracy pass: a separate read of the papers with detection examples, listing the performance each detection
method achieved as the paper reports it (accuracy, precision, recall, F1, AUC, mAP, IoU, error rates, ...), so
methods can be compared across papers: which model, on what task, evaluated how (held-out test set,
cross-validation, ...), on how much data, and with which caveats.

The model is given the paper's detection examples (from the defect extraction) as a numbered list, D1, D2, ...,
and ties each result to one of them, so a result is shown next to its defect and sensor.

Like the camera and microphone passes it doesn't touch the defect extraction: its own replies
(data/accuracy/<slug>.json), its own table (accuracy_results), its own record of which papers have been done
(papers.accuracy_by / accuracy_on). Checks: quotes found in the paper, every metric's number printed in the paper,
and the value given for comparison equal to it (0.95 and 95% are the same).
"""

from __future__ import annotations

import datetime
import json
import re

from . import DATA, TEXT_DIR
from . import extract as ex
from . import vision as vis
from .pdftext import read_pages

ACCURACY_DIR = DATA / "accuracy"
MODELS = vis.MODELS

ROLES = ["proposed method", "only method", "baseline or comparison"]
EVALUATIONS = ["held-out test set", "cross-validation", "validation set", "new builds or experiments",
               "training set", "not stated"]
# metric -> whether the value is a percentage (0.95 printed -> 95)
METRICS = {"accuracy": True, "precision": True, "recall (sensitivity, detection rate)": True, "specificity": True,
           "F1 score": True, "AUC": True, "mAP": True, "IoU or Dice": True,
           "false positive or false alarm rate": True, "false negative or miss rate": True,
           "error (RMSE, MAE, ...)": False, "R²": False, "other": False}
SHORT = {"accuracy": "accuracy", "precision": "precision", "recall (sensitivity, detection rate)": "recall",
         "F1 score": "f1", "AUC": "auc", "mAP": "map", "IoU or Dice": "iou"}   # metrics with their own column
MIN_MENTIONS = 3
WORDS = re.compile(r"\b(?:accuracy|precision|recall|f1|auc|map|iou|sensitivity|specificity|detection rate)\b")

_obj, _enum = vis._obj, vis._enum
TEXTS = ["method", "model", "task", "target", "dataset"]
RESULT = _obj({
    "detections": {"type": "array", "items": {"type": "integer"}},
    "method": {"type": "string"}, "model": {"type": "string"},
    "role": _enum(ROLES),
    "task": {"type": "string"}, "target": {"type": "string"},
    "evaluated_on": _enum(EVALUATIONS),
    "dataset": {"type": "string"},
    "metrics": {"type": "array", "items": _obj({"metric": _enum(METRICS), "name": {"type": "string"},
                                                  "printed": {"type": "string"}, "value": {"type": "number"}})},
    "caveats": {"type": "array", "items": {"type": "string"}},
    "evidence": vis.EVIDENCE,
})
SCHEMA = _obj({"results": {"type": "array", "items": RESULT}})


def local_schema() -> dict:
    import copy
    s = copy.deepcopy(SCHEMA)
    s["properties"]["results"]["items"]["properties"]["evidence"] = {
        "type": "array", "minItems": 1, "maxItems": 3,
        "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 20, "maxLength": 220}})}
    return s


# ---------------------------------------------------------------- which papers

def detections(con, slug: str) -> list:
    """The paper's detection examples, in a stable order (D1, D2, ... in the prompt)."""
    return con.execute(
        "SELECT f.fact_key, f.text, f.timing, f.result, s.name sensor, s.category sensor_category, d.name defect "
        "FROM facts f JOIN examples e ON e.id = f.example_id JOIN papers p ON p.id = e.paper_id "
        "JOIN terms d ON d.id = e.defect_id JOIN terms s ON s.id = f.sensor_id "
        "WHERE p.slug = ? AND f.kind = 'detection' AND f.purpose = 'detection' ORDER BY e.id, f.fact_key",
        (slug,)).fetchall()


def mention_count(slug: str) -> int:
    f = TEXT_DIR / f"{slug}.txt"
    return len(WORDS.findall(f.read_text(errors="ignore").lower())) if f.exists() else 0


_COUNTS: dict[str, tuple[float, int]] = {}


def _count(slug: str) -> int:
    f = TEXT_DIR / f"{slug}.txt"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return 0
    if _COUNTS.get(slug, (None,))[0] != mtime:
        _COUNTS[slug] = (mtime, mention_count(slug))
    return _COUNTS[slug][1]


def candidates(con) -> list[str]:
    """Papers with a detection example (purpose detection, not judged unsupported) whose text uses accuracy-type
    words (accuracy, precision, recall, F1, AUC, mAP, IoU, ...) at least MIN_MENTIONS times."""
    slugs = [r[0] for r in con.execute(
        "SELECT DISTINCT p.slug FROM facts f JOIN examples e ON e.id = f.example_id JOIN papers p ON p.id = e.paper_id "
        "WHERE f.kind = 'detection' AND f.purpose = 'detection' AND f.support <> 'unsupported' ORDER BY p.slug")]
    return [s for s in slugs if _count(s) >= MIN_MENTIONS]


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT slug FROM papers WHERE accuracy_on IS NOT NULL")}


def to_do(con) -> list[str]:
    d = done(con)
    return [s for s in candidates(con) if s not in d]


# ---------------------------------------------------------------- the request

def build_prompt() -> str:
    lst = lambda xs: ", ".join(f'"{x}"' for x in xs)
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM), arc welding or metal additive
manufacturing and list how well the authors' own defect or anomaly detection methods performed, as the paper
reports it. The results are compared across papers, so be exact and leave out anything the paper doesn't say.

You are given the paper's detection examples, numbered D1, D2, ... (defect, sensor, when, and what was seen),
then the paper text.

What counts
- Performance figures for detection, classification, segmentation or prediction methods the authors themselves
  built or tested in THIS paper: accuracy, precision, recall / sensitivity / detection rate, specificity, F1,
  AUC, mAP, IoU / Dice, false alarm or miss rates, prediction errors (RMSE, MAE) and R² when the method predicts
  a defect-related quantity (porosity fraction, bead width error, ...).
- Not figures quoted from other people's work (introduction, related work, discussion), not figures for
  public benchmark datasets unrelated to this paper's process (e.g. "58.5% mAP on VOC2007"), and not a
  machine's positioning accuracy or a sensor's measurement accuracy from its datasheet.
- If the paper gives no such figure, or only says "high accuracy" without a number: an empty list.

One entry per method and evaluation
- One entry for each method (model) evaluated on each task. When several models are compared, give the proposed
  one and at most three of the main baselines. When results are given per class, give the overall figures
  (`target` "overall") and, at most, the per-class figures for the defect classes in the D-list.
- `detections`: the numbers n of every detection example Dn the result covers (the same sensor, and a defect
  the method detects or a class it tells apart): a 3-class model telling pores and discontinuities from normal
  covers both examples. Empty if it matches none (e.g. a different sensor from those listed).
- `method`: the whole approach in a few words ("YOLOv5 on inter-layer bead images"); `model`: the algorithm or
  network as printed ("YOLOv5s", "ResNet-50", "SVM (RBF kernel)"), else "".
- `role`: one of {lst(ROLES)}.
- `task`: what is predicted ("porosity vs no porosity", "4 classes: normal, hump, spatter, pores",
  "bead width (mm)"); `target`: "overall" or the one class the figures are for.
- `evaluated_on`: one of {lst(EVALUATIONS)} - "held-out test set" only if the paper says the figures are on data
  not used for training; "training set" if they are on the training data; "new builds or experiments" if tested
  on separately printed parts or runs.
- `dataset`: the amount of data as printed ("1,200 images, 70/15/15 split", "5-fold, 300 signal segments"), else "".
- `metrics`: each figure, with `metric` one of {lst(METRICS)}, `name` as the paper calls it ("mAP@0.5",
  "macro F1", "detection rate", "RMSE"), `printed` (copied with its unit as printed: "96.35%", "0.79", "0.12 mm"),
  and `value`: percentage-type metrics (all but error, R² and other) as a percentage, so 0.79 -> 79 and 96.35% ->
  96.35; errors and R² as printed. Never compute a figure the paper doesn't print (no averaging, no 1 - accuracy).
- `caveats`: limits the authors themselves state about these figures, a few words each ("small dataset",
  "class imbalance", "lab conditions only", "risk of data leakage between frames"); empty if none.
- `evidence`: one to three quotes copied word for word from the pages they cite (6 to 30 words, no "...", no
  joining two places), covering the figures. Pages are marked === PAGE n ===. A figure printed only in a table:
  quote the table row as it appears in the text."""


def detection_list(rows) -> str:
    timing = {"in_situ": "in situ", "between_layers": "between layers", "post_print": "after the build"}
    return "\n".join(f"D{i}: {r['defect']} - {r['sensor']} ({timing.get(r['timing'], r['timing'])}, "
                     f"{r['result']}): {r['text']}" for i, r in enumerate(rows, start=1)) or "(none listed)"


def prepare(con, slug: str, vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    return p, build_prompt(), (f"Paper: {p['title']}\n\nDetection examples:\n{detection_list(detections(con, slug))}"
                               f"\n\nPaper text:\n\n{ex.paper_text(slug)}")


# ---------------------------------------------------------------- checking

def flatten(res: dict) -> dict:
    out = {k: v for k, v in res.items()}
    for k in TEXTS:
        out[k] = (res.get(k) or "").strip() or None
    out["metrics"] = [m for m in res.get("metrics") or [] if m.get("metric") in METRICS and m.get("value") is not None]
    for long, short in SHORT.items():
        out[short] = next((m["value"] for m in out["metrics"] if m["metric"] == long), None)
    return out


def check(slug: str, results: list[dict]) -> list[dict]:
    """Each result with status (verified | flagged), problems, and each quote's result."""
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    printed = vis.paper_numbers("\n".join(pages.values()))
    in_paper = lambda n: any(vis._close(n, p) for p in printed)
    out = []
    for r in map(flatten, results):
        problems, quotes = [], []
        for ev in r.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(ev.get("page") or 0), ev.get("quote") or "")
            if q.result == "not_found" and len(compact(ev.get("quote") or "")) < 10:
                q = vis._check_any_script(pages, int(ev.get("page") or 0), ev.get("quote") or "", q)
            quotes.append({"page": ev.get("page"), "quote": ev.get("quote"), "result": q.result,
                           "found_page": q.found_page, "note": q.note})
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        if not r["metrics"]:
            problems.append("no figures")
        for m in r["metrics"]:
            text, label = (m.get("printed") or "").strip(), m.get("name") or m["metric"]
            got = vis.numbers_in(text)
            pct = METRICS[m["metric"]] or m["metric"] == "other"
            found = lambda n: in_paper(n) or (pct and "%" in text and in_paper(n / 100))   # "48.36%" for 0.4836
            if not got or not all(found(n) for n in got):
                problems.append(f"{label} \"{text}\" isn't printed in the paper")
                continue
            factors = (1,) if m["metric"] in ("error (RMSE, MAE, ...)", "R²") else (1, 100)
            if not any(vis._close(abs(m["value"]), n * f) for n in got for f in factors):
                problems.append(f"{label} {m['value']:g} doesn't match \"{text}\"")
            elif METRICS[m["metric"]] and not 0 <= m["value"] <= 100:
                problems.append(f"{label} {m['value']:g} isn't a percentage")
        out.append(dict(r, status="flagged" if problems else "verified", problems=problems, quotes=quotes))
    return out


# ---------------------------------------------------------------- saving

COLUMNS = ["method", "model", "role", "task", "target", "evaluated_on", "dataset"] + list(SHORT.values())


def ingest(con, slug: str) -> tuple[int, int]:
    """(verified, flagged): check data/accuracy/<slug>.json and replace this paper's rows in accuracy_results."""
    data = json.loads((ACCURACY_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    dets = detections(con, slug)
    checked = [r for r in check(slug, data.get("results") or []) if r["metrics"]]   # a method with no figures: left out
    meta = data.get("_meta") or {}
    cols = COLUMNS + ["fact_key", "fact_keys", "metrics", "caveats", "status", "problems", "evidence"]
    with con:
        con.execute("DELETE FROM accuracy_results WHERE paper_id = ?", (p["id"],))
        for i, r in enumerate(checked, start=1):
            nums = r.get("detections") or ([r["detection"]] if r.get("detection") else [])   # older replies: one
            keys = list(dict.fromkeys(dets[n - 1]["fact_key"] for n in nums if isinstance(n, int) and 1 <= n <= len(dets)))
            vals = [r.get(c) for c in COLUMNS] + [keys[0] if keys else None, json.dumps(keys),
                                                  json.dumps(r["metrics"], ensure_ascii=False),
                                                  json.dumps(r.get("caveats") or [], ensure_ascii=False),
                                                  r["status"], "; ".join(r["problems"]) or None,
                                                  json.dumps(r["quotes"], ensure_ascii=False)]
            con.execute(f"INSERT INTO accuracy_results (paper_id, position, {', '.join(cols)}) "
                        f"VALUES (?, ?, {', '.join('?' * len(cols))})", [p["id"], i] + vals)
        con.execute("UPDATE papers SET accuracy_by = ?, accuracy_on = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(), p["id"]))
    v = sum(r["status"] == "verified" for r in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print) -> bool:
    ACCURACY_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (ACCURACY_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/accuracy/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        log(f"{slug[:50]}: reply isn't a list of results; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (ACCURACY_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug)
    log(f"{slug[:50]}: {v + fl} result(s); {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Read several papers for their reported accuracy: several at once with the Claude API, one at a time locally."""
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
    log(f"Reading {len(preps)} paper(s) for the accuracy of their detection methods with "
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
    log(f"Accuracy: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
