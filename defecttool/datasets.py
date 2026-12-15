"""Dataset pass: for the papers that detect defects with neural networks or other machine learning, which training
data they used, whether it has been published, and where (a link to it).

Which papers: not reviews, with machine-learning words (neural network, deep learning, CNN, YOLO, SVM, ...) at least
MIN_MENTIONS times, or with "dataset" / "database" / "benchmark" in the title (data papers, e.g. in Scientific Data,
that publish data for machine learning without training a model themselves).

The whole text goes to the model, reference list included: a data statement often only cites a reference number
("available at the Constellation repository [42]") and the link or DOI is in the reference. Each dataset is described with its origin (the authors' own data or a public dataset by others),
kind (images, acoustic, ...), size, availability (public link / on request / not shared / not stated), the links to
it and to the code.

Checks, as in the other passes: quotes must be found in the paper; every link must be printed in the paper (PDF text
often breaks a link over two lines or turns "fi" into one character, so links are compared with spaces removed and
characters normalised); every number in the size must be printed. Then each link is opened once (a polite GET) to
see whether it still works: "works", "broken" (404 / 410 / no such host) or "unknown" (blocked or timed out).

Replies go to data/datasets/<slug>.json, results to dataset_entries, and papers.datasets_by / datasets_on.
"""

from __future__ import annotations

import datetime
import json
import re
import unicodedata
import urllib.error
import urllib.request

from . import DATA, TEXT_DIR
from . import extract as ex
from . import vision as vis
from .pdftext import read_pages

DATASETS_DIR = DATA / "datasets"
MODELS = vis.MODELS
MIN_MENTIONS = 5
ML = re.compile(r"\b(?:neural network|deep learning|machine learning|convolutional|cnn|lstm|transformer|yolo|"
                r"random forest|support vector|svm|autoencoder|u-net|resnet|gradient boosting|xgboost)\b")

ORIGINS = ["the authors' own data", "a public dataset by others", "both"]
KINDS = ["images or video", "acoustic or vibration signals", "electrical signals (current, voltage)",
         "thermal or infrared", "spectra", "3D scans or point clouds", "process parameters or tabular data",
         "several kinds (multimodal)", "other"]
AVAILABILITY = ["public link", "on request", "not shared", "not stated"]
HOSTS = ["GitHub", "Zenodo", "Figshare", "Mendeley Data", "Kaggle", "IEEE DataPort", "Hugging Face", "OSF",
         "university, national-lab or institutional repository", "journal supplementary material", "other website",
         "none"]
HOST_OF = [("github.com", "GitHub"), ("gitlab.com", "other website"), ("zenodo", "Zenodo"), ("10.5281/", "Zenodo"),
           ("figshare", "Figshare"), ("10.6084/", "Figshare"), ("mendeley", "Mendeley Data"), ("10.17632/", "Mendeley Data"),
           ("kaggle.com", "Kaggle"), ("dataport", "IEEE DataPort"), ("huggingface.co", "Hugging Face"), ("osf.io", "OSF"),
           ("10.13139/", "university, national-lab or institutional repository"),        # ORNL (Constellation)
           (".gov/", "university, national-lab or institutional repository"),
           ("dataverse", "university, national-lab or institutional repository"),
           ("10.5061/dryad", "other website")]
DATA_TITLE = re.compile(r"\bdata ?sets?\b|\bdatabase\b|\bbenchmark\b", re.I)

_obj, _enum = vis._obj, vis._enum
DATASET = _obj({
    "name": {"type": "string"},
    "origin": _enum(ORIGINS),
    "kind": _enum(KINDS),
    "description": {"type": "string"},
    "size": {"type": "string"},
    "availability": _enum(AVAILABILITY),
    "host": _enum(HOSTS),
    "links": {"type": "array", "items": {"type": "string"}},
    "code_links": {"type": "array", "items": {"type": "string"}},
    "statement": {"type": "string"},
    "evidence": vis.EVIDENCE,
})
SCHEMA = _obj({"uses_learning": {"type": "boolean"}, "datasets": {"type": "array", "items": DATASET}})


def local_schema() -> dict:
    import copy
    s = copy.deepcopy(SCHEMA)
    s["properties"]["datasets"]["items"]["properties"]["evidence"] = {
        "type": "array", "minItems": 1, "maxItems": 3,
        "items": _obj({"page": {"type": "integer"}, "quote": {"type": "string", "minLength": 20, "maxLength": 220}})}
    return s


# ---------------------------------------------------------------- which papers

_COUNTS: dict[str, tuple[float, int]] = {}


def ml_mentions(slug: str) -> int:
    f = TEXT_DIR / f"{slug}.txt"
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return 0
    if _COUNTS.get(slug, (None,))[0] != mtime:
        _COUNTS[slug] = (mtime, len(ML.findall(f.read_text(errors="ignore").lower())))
    return _COUNTS[slug][1]


def candidates(con) -> list[str]:
    """Papers (not reviews) that use machine-learning words at least MIN_MENTIONS times, or that are about a dataset
    (by their title)."""
    return [r[0] for r in con.execute("SELECT slug, title FROM papers WHERE coalesce(paper_type, '') <> 'review' "
                                      "ORDER BY slug") if ml_mentions(r[0]) >= MIN_MENTIONS or DATA_TITLE.search(r[1] or "")]


def done(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT slug FROM papers WHERE datasets_on IS NOT NULL")}


def to_do(con) -> list[str]:
    d = done(con)
    return [s for s in candidates(con) if s not in d]


# ---------------------------------------------------------------- the request

def build_prompt() -> str:
    lst = lambda xs: ", ".join(f'"{x}"' for x in xs)
    return f"""You read a research paper on wire-arc additive manufacturing (WAAM), welding or metal additive manufacturing
and report the data the authors used to train or test a neural network or other machine-learning model (for defect
detection, classification, segmentation, monitoring or prediction), and whether that data has been published.

- `uses_learning`: true if the authors themselves train or test a machine-learning model in this paper.
- `datasets`: one entry per dataset they trained or tested on, AND any dataset this paper itself publishes for others
  (a data paper, e.g. in Scientific Data, that releases sensor data or images even without training a model). Empty
  if neither. Not datasets only cited in the introduction or related work, and not a model's pre-training data (e.g.
  ImageNet weights) unless the authors trained on it themselves.

Each dataset
- `name`: its name if it has one ("WAAM-ViD", "MVTec AD"), else "".
- `origin`: one of {lst(ORIGINS)}.
- `kind`: one of {lst(KINDS)}.
- `description`: what it holds in a few words ("melt pool images from a coaxial camera, labelled normal / porosity").
- `size`: as printed ("12,000 images in 4 classes", "300 weld seams"), else "". Never add numbers up.
- `availability`: "public link" if the paper gives a link or DOI where the data can be downloaded; "on request" if
  it says the data are available from the authors on (reasonable) request; "not shared" if it says the data can't
  be shared (confidential, proprietary); "not stated" otherwise. A public dataset by others counts as "public link"
  only if the paper gives its link.
- `host`: where the link points, one of {lst(HOSTS)}; "none" without a link.
- `links`: every link or DOI to the DATA itself, copied exactly as printed (rejoin a link the page breaks over two
  lines; keep its exact characters). The paper text includes its reference list: when the data statement only cites
  a reference number ("available at the Constellation repository 42"), find that reference and copy its link or DOI. Not links to code, software, libraries or models: those go in `code_links`
  (the authors' own code only, not tools like PyTorch or Ultralytics). Never make up or complete a link.
- `statement`: the paper's data availability statement copied word for word if it has one, else "".
- `evidence`: one to three quotes copied word for word from the pages they cite (6 to 30 words, no "...", no
  joining two places) about the dataset and its availability. Pages are marked === PAGE n ==="""


def prepare(con, slug: str, vocab, log=print):
    got = ex.prepare(con, slug, vocab, log)
    if not got:
        return None
    p = got[0]
    full = (TEXT_DIR / f"{slug}.txt").read_text(errors="ignore")     # with the reference list: links are often there
    return p, build_prompt(), f"Paper: {p['title']}\n\nPaper text (reference list included):\n\n{full}"


# ---------------------------------------------------------------- checking

def _squash(text: str) -> str:
    """For finding a link in PDF text: NFKC ("ﬁ" -> "fi"), lower case, no spaces, no soft hyphens."""
    return re.sub(r"[\s­​]+", "", unicodedata.normalize("NFKC", text or "")).lower()


def clean_link(link: str) -> str:
    """A link as printed -> one that opens: no spaces, no trailing punctuation, a scheme, DOIs through doi.org."""
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", link or "")).rstrip(".,;:)]}>\"'")
    s = re.sub(r"^(?:doi:|https?://(?:dx\.)?doi\.org/)", "", s, flags=re.I) if re.match(
        r"^(?:doi:|https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/", s, re.I) else s
    if re.match(r"^10\.\d{4,9}/", s):
        return "https://doi.org/" + s
    return s if re.match(r"^https?://", s, re.I) else "https://" + s


def host_of(link: str, given: str) -> str:
    low = link.lower()
    return next((h for pat, h in HOST_OF if pat in low), given if given in HOSTS else "other website")


def link_in_paper(link: str, squashed_paper: str) -> bool:
    want = _squash(re.sub(r"^https?://(?:www\.)?", "", link.strip(), flags=re.I)).rstrip(".,;:)")
    want = re.sub(r"^(?:dx\.)?doi\.org/", "", want)
    return len(want) >= 8 and want in squashed_paper


def check(slug: str, datasets: list[dict]) -> list[dict]:
    from .verify import check_quote, compact
    pages = read_pages(TEXT_DIR / f"{slug}.txt")
    compact_pages = {n: compact(t) for n, t in pages.items()}
    squashed = _squash("\n".join(pages.values()))
    printed = vis.paper_numbers("\n".join(pages.values()))
    out = []
    for d in datasets:
        d = dict(d)
        problems, quotes = [], []
        for e in d.get("evidence") or []:
            q = check_quote(pages, compact_pages, int(e.get("page") or 0), e.get("quote") or "")
            if q.result == "not_found" and len(compact(e.get("quote") or "")) < 10:
                q = vis._check_any_script(pages, int(e.get("page") or 0), e.get("quote") or "", q)
            quotes.append({"page": e.get("page"), "quote": e.get("quote"), "result": q.result,
                           "found_page": q.found_page, "note": q.note})
        if not quotes:
            problems.append("no quote")
        elif not any(q["result"] in ("found", "wrong_page") for q in quotes):
            problems.append("no quote found in the paper")
        links, seen = [], set()
        for raw in d.get("links") or []:
            if not raw.strip() or clean_link(raw).lower() in seen:
                continue                               # blank, or the same link twice
            seen.add(clean_link(raw).lower())
            ok = link_in_paper(raw, squashed)
            if not ok:
                problems.append(f"link \"{raw}\" isn't printed in the paper")
            links.append({"printed": raw, "url": clean_link(raw), "in_paper": ok, "status": None})
        d["links"] = links
        d["code_links"] = [{"printed": c, "url": clean_link(c), "in_paper": link_in_paper(c, squashed)}
                           for c in d.get("code_links") or [] if c.strip()]
        if links:
            d["host"] = host_of(links[0]["url"], d.get("host"))
        if d.get("availability") == "public link" and not links:
            problems.append("marked public but no link given")
        size = (d.get("size") or "").strip()
        nums = vis.numbers_in(size)
        if nums and not all(any(vis._close(n, p) for p in printed) for n in nums):
            problems.append(f"size \"{size}\" isn't printed in the paper")
        out.append(dict(d, status="flagged" if problems else "verified", problems=problems, quotes=quotes))
    return out


SCRIPT_SHY = ("kaggle.com", "box.com", "mdpi.com")   # answer scripts with "not found" for pages that exist: "unknown"


def check_link(url: str, timeout: float = 20) -> str:
    """Open a link once: "works", "broken" or "unknown" (blocked, timed out, or a site that refuses scripts)."""
    from . import polite
    from .refs import USER_AGENT
    polite.wait(url)
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return "works" if r.status < 400 else "unknown"
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return "unknown" if any(h in url.lower() for h in SCRIPT_SHY) else "broken"
            if method == "HEAD" and e.code in (403, 405, 429, 501):
                continue                               # some sites refuse HEAD: try a GET
            return "unknown"
        except urllib.error.URLError as e:
            if "nodename nor servname" in str(e.reason) or "Name or service not known" in str(e.reason):
                return "broken"                        # no such host
            return "unknown"
        except Exception:
            return "unknown"
    return "unknown"


# ---------------------------------------------------------------- saving

COLUMNS = ["name", "origin", "kind", "description", "size", "availability", "host", "statement"]


def ingest(con, slug: str, check_links: bool = True) -> tuple[int, int]:
    """(verified, flagged): check data/datasets/<slug>.json and replace this paper's rows in dataset_entries."""
    data = json.loads((DATASETS_DIR / f"{slug}.json").read_text())
    p = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()
    checked = check(slug, data.get("datasets") or [])
    old = {}                                           # keep earlier link checks rather than opening links again
    for r in con.execute("SELECT links FROM dataset_entries WHERE paper_id = ?", (p["id"],)):
        old.update({l["url"]: l.get("status") for l in json.loads(r["links"] or "[]")})
    for d in checked:
        for l in d["links"]:
            l["status"] = old.get(l["url"]) or (check_link(l["url"]) if check_links else None)
    meta = data.get("_meta") or {}
    cols = COLUMNS + ["links", "code_links", "status", "problems", "evidence"]
    with con:
        con.execute("DELETE FROM dataset_entries WHERE paper_id = ?", (p["id"],))
        for i, d in enumerate(checked, start=1):
            vals = [(d.get(c) or "").strip() or None for c in COLUMNS] + [
                json.dumps(d["links"], ensure_ascii=False), json.dumps(d["code_links"], ensure_ascii=False),
                d["status"], "; ".join(d["problems"]) or None, json.dumps(d["quotes"], ensure_ascii=False)]
            con.execute(f"INSERT INTO dataset_entries (paper_id, position, {', '.join(cols)}) "
                        f"VALUES (?, ?, {', '.join('?' * len(cols))})", [p["id"], i] + vals)
        con.execute("UPDATE papers SET datasets_by = ?, datasets_on = ?, uses_learning = ? WHERE id = ?",
                    (meta.get("extractor") or "unknown", meta.get("date") or datetime.date.today().isoformat(),
                     int(bool(data.get("uses_learning"))), p["id"]))
    v = sum(d["status"] == "verified" for d in checked)
    return v, len(checked) - v


def save_reply(con, slug: str, text: str, meta: dict, summary: str, log=print) -> bool:
    DATASETS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        (DATASETS_DIR / f"{slug}.reply.txt").write_text(text)
        log(f"{slug[:50]}: reply wasn't valid JSON; kept as data/datasets/{slug}.reply.txt"); return False
    if not isinstance(data, dict) or not isinstance(data.get("datasets"), list):
        log(f"{slug[:50]}: reply isn't a dataset list; not saved."); return False
    data["_meta"] = {**meta, "date": datetime.date.today().isoformat()}
    (DATASETS_DIR / f"{slug}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    v, fl = ingest(con, slug)
    public = sum(1 for d in data["datasets"] if d.get("availability") == "public link")
    log(f"{slug[:50]}: {v + fl} dataset(s), {public} with a public link; {v} verified, {fl} flagged ({summary})")
    return True


def extract_many(con, slugs: list[str], vocab, log=print, backend: str = "claude", model_id: str | None = None,
                 progress=None, should_stop=None) -> dict:
    """Read several papers for their training data: several at once with the Claude API, one at a time locally."""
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
    log(f"Reading {len(preps)} paper(s) for their training data with "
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
    log(f"Datasets: {stats['done']} paper(s) read, {stats['failed']} failed"
        + (f", {stats['stopped']} not sent (still to do)" if stats["stopped"] else ""))
    return stats
