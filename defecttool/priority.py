"""Which papers with no free copy to get by hand first.

A paper scores for each reason it's worth the effort, and the reasons are shown next to it:
  - cited by your papers: 3 points for each paper in the database that cites it (at most 30);
  - the sensors the database is short of: 10 points each for vision (cameras, imaging), arc current and voltage,
    and microphones / acoustic sensing (at most 20);
  - likely to hold defect examples: 6 for defect words, 4 for monitoring or detection words; a review loses 6
    (it reports other people's examples rather than its own);
  - its institutions: up to 12 points for the author institution with the most papers already in the database
    (2.5 x log2(1 + papers): 1 paper 2.5, 10 papers 8.6, 100+ papers 12).

Text is the title, the reference as printed and, when OpenAlex has one, the abstract; institutions come from
OpenAlex too. Only OpenAlex answers already in the cache are used (the free-copy check fetched them), so working
out the priority never goes online.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.parse

from .refs import CACHE_DIR, TOPICS, abstract_of

SENSORS = {
    # a camera watching the process, not ultrasonic "imaging" or image correlation of a strain field
    "vision": re.compile(r"camera|machine vision|computer vision|vision.based|visual (?:sensing|monitoring|sensor)|"
                         r"passive vision|active vision|\bccd\b|\bcmos\b|high.speed (?:imag|video|photograph)|video|"
                         r"(?:melt|molten|weld|welding) pool (?:image|imaging)|"
                         r"image (?:processing|recognition|segmentation|classification)(?! of (?:the )?(?:micro|fracture))", re.I),
    "arc current and voltage": re.compile(r"(?:arc|welding) (?:current|voltage)|current and voltage|voltage and current|"
                                          r"(?:current|voltage|electrical|arc) signal|(?:current|voltage) waveform|"
                                          r"electrical (?:sensing|monitoring|parameter)", re.I),
    # "sound" alone often means defect-free ("sound deposits"), so only sound as a signal counts
    "microphone / acoustic": re.compile(r"acoustic|microphone|audio|audible|(?:arc|welding) sound|"
                                        r"sound (?:signal|pressure|feature|emission|wave|spectr)|sound.based", re.I),
}
DEFECTS = re.compile(TOPICS["defects"], re.I)
DETECTION = re.compile(r"monitor|detect|identif|classif|recogni|diagnos|in.situ|in.process|real.time|on.?line|"
                       r"inspection|quality", re.I)
REVIEW = re.compile(r"\breview\b|state.of.the.art|\boverview\b|\bsurvey\b", re.I)

CITED_EACH, CITED_MAX = 3, 30
SENSOR_EACH, SENSOR_MAX = 10, 20
DEFECT_POINTS, DETECTION_POINTS, REVIEW_POINTS = 6, 4, -6
INST_MAX = 12
HIGH = 40                                # "start with these": priority this high or more

_WORKS: dict[str, dict] = {}            # doi -> {"abstract", "institutions"}, read once from the cache


def cached_work(doi: str | None) -> dict:
    """The abstract and institution ids OpenAlex gave for this DOI, from the cache only ({} if never fetched)."""
    if not doi:
        return {}
    if doi not in _WORKS:
        url = "https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(doi, safe="/")
        f = CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".json")
        try:
            w = json.loads(f.read_text()) if f.exists() else None
        except (OSError, json.JSONDecodeError):
            w = None
        w = w or {}
        insts = {}
        for a in w.get("authorships") or []:
            for i in a.get("institutions") or []:
                if i.get("id"):
                    insts[i["id"].rsplit("/", 1)[-1]] = i.get("display_name") or "?"
        _WORKS[doi] = {"abstract": abstract_of(w) if w else "", "institutions": insts}
    return _WORKS[doi]


def institution_papers(con) -> dict[str, tuple[str, int]]:
    """OpenAlex institution id -> (name, papers in the database with an author there)."""
    return {r["id"]: (r["name"], r["n"]) for r in con.execute(
        "SELECT i.id, i.name, count(DISTINCT x.paper_id) n FROM paper_author_institutions x "
        "JOIN institutions i ON i.id = x.institution_id GROUP BY i.id")}


def score(row: dict, inst_counts: dict[str, tuple[str, int]]) -> dict:
    """{"priority": points, "why": [(reason, points)], "sensors": [...], "institution": (name, papers) | None}."""
    work = cached_work(row.get("doi"))
    text = " ".join([row.get("title") or "", row.get("match_text") or "", work.get("abstract") or ""])
    title = row.get("title") or ""
    why = []
    n = len(row.get("cited") or json.loads(row.get("cited_by") or "[]"))
    if n:
        why.append((f"cited by {n} of your papers", min(CITED_MAX, CITED_EACH * n)))
    sensors = [k for k, pat in SENSORS.items() if pat.search(text)]
    if sensors:
        why.append((" + ".join(sensors), min(SENSOR_MAX, SENSOR_EACH * len(sensors))))
    if DEFECTS.search(text):
        why.append(("defects", DEFECT_POINTS))
    if DETECTION.search(text):
        why.append(("monitoring or detection", DETECTION_POINTS))
    if REVIEW.search(title):
        why.append(("a review", REVIEW_POINTS))
    best = max((inst_counts[i] for i in work.get("institutions", {}) if i in inst_counts), key=lambda t: t[1], default=None)
    if best:
        why.append((f"{best[0]} ({best[1]} paper{'' if best[1] == 1 else 's'} in the database)",
                    min(INST_MAX, round(2.5 * math.log2(1 + best[1]), 1))))
    scope = (row.get("rel") or json.loads(row.get("reasons") or "{}")).get("scope")
    if scope == "wire-laser or wire-EB":
        why.append(("wire-fed laser / electron beam", 0))
    return {"priority": round(sum(p for _, p in why), 1), "why": why, "sensors": sensors, "institution": best}


_SCORES: dict = {"inst": None, "by_row": {}}   # remembered scores, until a row or the institution data changes


def rank(con, rows: list[dict]) -> list[dict]:
    """The rows with their priority added, highest first (then the most-cited, then the newest). A row's score is
    remembered until its title, text, DOI, citations or topic check change, or new authors / institutions arrive."""
    sig = con.execute("SELECT count(*), coalesce(max(rowid), 0) FROM paper_author_institutions").fetchone()
    sig = tuple(sig)
    if _SCORES["inst"] != sig:
        _SCORES.update(inst=sig, by_row={}, counts=institution_papers(con))
    cache, inst = _SCORES["by_row"], _SCORES["counts"]
    for r in rows:
        key = (r.get("id"), r.get("doi"), r.get("title"), r.get("match_text"), r.get("cited_by"), r.get("reasons"))
        if key not in cache:
            cache[key] = score(r, inst)
        r.update(cache[key])
    year = lambda r: int(r["year"]) if str(r.get("year") or "").isdigit() else 0
    return sorted(rows, key=lambda r: (-r["priority"], -len(r.get("cited") or []), -year(r)))


# ---------------------------------------------------------------- papers waiting for extraction

HEAD_CHARS = 2500                        # with no abstract, the start of the paper text (title, abstract, keywords)
_HEADS: dict[str, tuple[float, str]] = {}


def _paper_head(slug: str) -> str:
    from . import TEXT_DIR
    f = TEXT_DIR / f"{slug}.txt"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return ""
    if _HEADS.get(slug, (None,))[0] != mtime:
        with f.open(errors="ignore") as fh:
            _HEADS[slug] = (mtime, fh.read(HEAD_CHARS))
    return _HEADS[slug][1]


def rank_papers(con, slugs: list[str]) -> list[dict]:
    """Papers in the database (e.g. waiting for extraction) scored like the no-free-copy list, highest first.
    Cited by: the papers in the database whose references list it (by DOI), or that it was found in (the pile);
    text: its OpenAlex abstract, else the start of its text; institutions: other papers from its authors' places."""
    if not slugs:
        return []
    marks = ",".join("?" * len(slugs))
    papers = {r["slug"]: dict(r) for r in con.execute(
        f"SELECT id, slug, title, doi, year, paper_type FROM papers WHERE slug IN ({marks})", slugs)}
    dois = {(p["doi"] or "").lower(): s for s, p in papers.items() if p["doi"]}
    citing: dict[str, set] = {s: set() for s in papers}
    if dois:
        for r in con.execute(f"SELECT lower(doi) d, paper_id FROM refs WHERE lower(doi) IN ({','.join('?' * len(dois))})",
                             list(dois)):
            citing[dois[r["d"]]].add(("paper", r["paper_id"]))
    for r in con.execute(f"SELECT paper_slug, cited_by FROM pile WHERE paper_slug IN ({marks})", slugs):
        citing[r["paper_slug"]] |= {("slug", c) for c in json.loads(r["cited_by"] or "[]")}
    inst = institution_papers(con)
    own = {}
    for r in con.execute(f"SELECT p.slug, x.institution_id FROM paper_author_institutions x JOIN papers p ON p.id = x.paper_id "
                         f"WHERE p.slug IN ({marks})", slugs):
        own.setdefault(r["slug"], set()).add(r["institution_id"])
    out = []
    for s in slugs:
        p = papers.get(s)
        if not p:
            continue
        work = cached_work(p["doi"])
        text = work.get("abstract") or _paper_head(s)
        # its own papers at an institution don't count towards the institution (it isn't in the database yet)
        counts = {i: (inst[i][0], inst[i][1] - 1) for i in own.get(s, ()) if i in inst and inst[i][1] > 1}
        row = {"title": p["title"], "match_text": text, "doi": None, "cited": sorted(map(str, citing[s])),
               "rel": {}, "year": p["year"]}
        sc = score(row, {})
        why = [w for w in sc["why"] if not w[0].startswith("a review")]
        if p["paper_type"] == "review" or REVIEW.search(p["title"] or ""):
            why.append(("a review", REVIEW_POINTS))
        best = max(counts.values(), key=lambda t: t[1], default=None)
        if best:
            why.append((f"{best[0]} ({best[1]} other paper{'' if best[1] == 1 else 's'} in the database)",
                        min(INST_MAX, round(2.5 * math.log2(1 + best[1]), 1))))
        out.append({"slug": s, "title": p["title"], "priority": round(sum(x for _, x in why), 1), "why": why,
                    "sensors": sc["sensors"]})
    year = {s: int(p["year"]) if str(p.get("year") or "").isdigit() else 0 for s, p in papers.items()}
    return sorted(out, key=lambda r: (-r["priority"], -year.get(r["slug"], 0)))
