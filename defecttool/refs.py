"""Reference lists: parse them out of each paper, find each one online, download open-access PDFs.

Only legal, open-access copies are downloaded: the PDF links OpenAlex lists for a DOI
(publisher open-access pages, institutional repositories, PubMed Central, arXiv, ...).
Paywalled references are recorded as 'closed' and skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import DATA, TEXT_DIR, polite
from .pdftext import PAGE_MARK

REFS_DIR = DATA / "refs"
CACHE_DIR = DATA / "cache"
USER_AGENT = "PaperDefectsTool/0.1 (research tool; open-access PDFs only)"
MAX_PDF_BYTES = 40 * 1024 * 1024
MAX_DOWNLOAD_SECONDS = 120   # a server trickling bytes never trips the per-read timeout; give up after this long
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>\]\[]+", re.I)
HEADING_RE = re.compile(r"(?im)^\s*(references( and (notes|footnotes))?|bibliography|literature cited)\s*:?\s*$")
INLINE_HEADING_RE = re.compile(r"(?i)\b(references|bibliography)\b\s*(?=\[1\]|1\s*\.\s)")


# ---------------------------------------------------------------- parsing

def _body(text_file: Path) -> str:
    """Paper text without page markers."""
    return PAGE_MARK.sub("", text_file.read_text())


def reference_section(text: str) -> str:
    """The text after the first 'References' heading in the back half of the paper
    (first, because theses repeat 'Bibliography' as a running page header)."""
    half = len(text) * 0.4
    heads = [m for m in HEADING_RE.finditer(text) if m.start() > half]
    if heads:
        return text[heads[0].end():]
    inline = [m for m in INLINE_HEADING_RE.finditer(text) if m.start() > half]
    return text[inline[-1].end() - 0:] if inline else ""


def _clean(entry: str) -> str:
    entry = re.sub(r"-\n(?=[a-z])", "", entry)          # re-join words hyphenated across lines
    return re.sub(r"\s+", " ", entry).strip(" .;")


def _sequential(matches, number_of):
    """(unused; kept for reference) Keep matches whose number is the next in sequence."""
    kept, expected = [], 1
    for m in matches:
        if number_of(m) == expected:
            kept.append(m)
            expected += 1
    return kept


def _walk(section: str, pattern_for, max_gap: int = 12000) -> list:
    """Find markers for 1, 2, 3, ... in order, each after the previous one, stopping at the first gap."""
    found, pos, n = [], 0, 1
    while True:
        m = re.compile(pattern_for(n), re.M).search(section, pos)
        if not m or (found and m.start() - pos > max_gap):
            return found
        found.append(m)
        pos, n = m.end(), n + 1


def _numbered_marker(n: int) -> str:
    """'12.' at a line start, allowing whitespace inside it: Springer PDFs give ' 1\\n2.' or ' 3\\n. K'."""
    digits = r"\s{0,3}".join(str(n))
    return rf"^[ \t]*{digits}\s{{0,3}}\.\s*(?=\S)"


def split_references(section: str) -> list[str]:
    """Split a reference section into entries. Handles '[1] ...', '1. ...' and author-year lists."""
    bracket = _walk(section, lambda n: rf"\[{n}\]")
    numbered = _walk(section, _numbered_marker)
    best = max([bracket, numbered], key=len)
    if len(best) >= 3:
        bounds = [m.start() for m in best] + [len(section)]
        entries = [section[best[i].end():bounds[i + 1]] for i in range(len(best))]
    else:
        # author-year: a new entry starts on a line like "Surname, A." after a line ending in "."
        starts = [0] + [m.start() for m in re.finditer(r"(?m)(?<=\.\n)(?=[A-Z][A-Za-z'\-]+,\s[A-Z]\.)", section)]
        bounds = starts + [len(section)]
        entries = [section[bounds[i]:bounds[i + 1]] for i in range(len(starts))]
    out = [_clean(e) for e in entries]
    return [e[:1500] for e in out if len(e) > 25]


def _despaced_tail(entry: str) -> str:
    """The DOI with the spaces PDF extraction put inside it removed ("10. 3390/ inven tions 80200 52",
    "1 0 . 1 0 8 8 / ...", "10.1016/j. jmapro..."), stopping at the first ordinary word ("The", "Publisher's",
    an author's name) or the next reference's number, so the text after the DOI isn't glued on."""
    m = re.search(r"1\s*0\s*\.\s*\d", entry)
    if not m:
        return ""
    tokens = entry[m.start():].split()
    keep = []
    for i, tok in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if keep and (re.match(r"\[?[A-Z][a-z]{2,}", tok) or re.match(r"(?i)\[?(crossref|google|pubmed|pmc?id)", tok)):
            break
        if keep and re.fullmatch(r"\d{1,3}\.", tok) and re.match(r"[A-Z]", nxt):
            break                                    # "50. Boutin T ..." starts the next reference
        keep.append(tok)
    return "".join(keep)


def find_doi(entry: str) -> str | None:
    """A DOI printed in the reference, tolerating spaces inserted by PDF extraction."""
    def clean(m):
        return m.group(0).rstrip(".,;)").split("[CrossRef]")[0].lower() if m else None
    m = DOI_RE.search(entry)
    plain = clean(m)
    joined = clean(DOI_RE.search(_despaced_tail(entry)))
    if not plain:
        return joined
    if joined and joined.startswith(plain) and len(joined) > len(plain):
        # A stray space may have cut the plain match short; but a complete DOI is often followed by an article
        # or page number ("10.1115/1.4023363 011016"), so only rejoin when the cut is visible.
        after = entry[m.end():].split()
        nxt = after[0] if after else ""
        looks_cut = m.group(0)[-1] in "/-._" or len(plain.split("/", 1)[1]) < 4
        continues = len(nxt) >= 3 and bool(re.search(r"[.\-/]", nxt)) and bool(re.fullmatch(r"[\w.\-/()]+", nxt)) \
            and not re.match(r"[A-Z][a-z]", nxt)
        if looks_cut or continues:
            return joined
    return plain


def parse(text_file: Path) -> list[str]:
    section = reference_section(_body(text_file))
    entries = split_references(section)
    if len(entries) <= 1:
        # OCR'd scans: superscript reference numbers come out as stray marks (' ? " > °), so no numbering is
        # found. Each reference is still its own paragraph ending in a year, so split on blank lines instead.
        paras = [_clean(p) for p in re.split(r"\n\s*\n", section) if len(p.strip()) > 25]
        if len(paras) >= 3 and sum(bool(re.search(r"(19|20)\d\d", p)) for p in paras) >= 0.7 * len(paras):
            entries = [re.sub(r"^[^\w(]{1,3}\s*|^\d{1,3}(?=[A-Z])", "", p) for p in paras]
    return entries


# ---------------------------------------------------------------- web lookups

class BudgetExhausted(RuntimeError):
    """OpenAlex refused the request because today's free budget is used up."""


def _with_key(url: str) -> str:
    """Add OPENALEX_API_KEY (from .env) to OpenAlex requests. The key never goes into the cache file name."""
    if "api.openalex.org" not in url:
        return url
    if "OPENALEX_API_KEY" not in os.environ:
        from .extract import load_dotenv
        load_dotenv()
    key = os.environ.get("OPENALEX_API_KEY")
    return url + ("&" if "?" in url else "?") + "api_key=" + urllib.parse.quote(key) if key else url


def _get_json(url: str, max_age: float | None = None) -> dict | None:
    """GET JSON with a file cache, so re-runs don't hit the APIs again.
    max_age (seconds): refetch cached answers older than this (web searches); None = keep forever."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".json")
    if cache.exists() and (max_age is None or time.time() - cache.stat().st_mtime < max_age):
        return json.loads(cache.read_text()) or None
    req = urllib.request.Request(_with_key(url), headers={"User-Agent": USER_AGENT})
    polite.wait(url)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429 and "openalex" in url:
            raise BudgetExhausted("OpenAlex's free daily budget is used up (it resets at midnight UTC). "
                                  "A free key raises it: get one at https://openalex.org/settings/api and put "
                                  "OPENALEX_API_KEY=... in .env")
        data = {} if e.code == 404 else None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        data = None
    if data is not None:
        write_cache(cache, json.dumps(data))
    return data or None


def write_cache(path: Path, text: str) -> None:
    """Write via a temporary file, so parallel lookups never see a half-written cache entry."""
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 3}


def crossref_lookup(entry: str) -> tuple[str | None, str]:
    """Best Crossref match for a reference string; only accepted if its title is in the reference."""
    url = "https://api.crossref.org/works?rows=1&query.bibliographic=" + urllib.parse.quote(entry[:600])
    data = _get_json(url)
    items = (data or {}).get("message", {}).get("items", [])
    if not items:
        return None, "no Crossref match"
    item = items[0]
    title = (item.get("title") or [""])[0]
    tw = _words(title)
    overlap = len(tw & _words(entry)) / len(tw) if tw else 0
    if overlap >= 0.8:
        return item["DOI"].lower(), f"Crossref match (title overlap {overlap:.0%})"
    return None, f"Crossref's best match didn't fit (title overlap {overlap:.0%}: {title[:60]})"


def openalex_lookup(doi: str) -> dict | None:
    return _get_json("https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(doi, safe="/"))


def pdf_candidates(work: dict) -> list[str]:
    """Open-access PDF links for a work, repository copies first (publishers often block scripts)."""
    locs = [work.get("best_oa_location") or {}] + list(work.get("oa_locations") or [])
    urls = []
    for loc in locs:
        u = loc.get("pdf_url")
        if u and u not in urls:
            urls.append(u)
    publisher_hosts = ("sciencedirect", "springer", "wiley", "tandfonline", "sagepub", "ieee")
    return sorted(urls, key=lambda u: any(h in u for h in publisher_hosts))


# ---------------------------------------------------------------- downloading

# Landing pages (publisher, repository) name their PDF in a meta tag that Google Scholar reads:
# <meta name="citation_pdf_url" content="https://.../paper.pdf">. Some use a <link type="application/pdf">.
PDF_META_TAG = re.compile(r"<meta\b[^>]*\b(?:name|property)\s*=\s*[\"']?(?:citation_pdf_url|bepress_citation_pdf_url|"
                          r"eprints\.document_url|wkhealth_pdf_url)\b[^>]*>", re.I)
PDF_LINK_TAG = re.compile(r"<link\b[^>]*\btype\s*=\s*[\"']?application/pdf\b[^>]*>", re.I)
ATTR = {"content": re.compile(r"\bcontent\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I),
        "href": re.compile(r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I)}


def clean_url(url: str) -> str:
    """A link as printed can contain spaces or other characters a URL may not ("/JST Vol. 32/23 JST.pdf"); Python
    refuses those outright. Percent-encode them, leaving what's already encoded alone."""
    return urllib.parse.quote(url.strip(), safe=":/?#[]@!$&'()*+,;=%~")


def pdf_link_in(html: str, base: str) -> str | None:
    """The PDF a landing page points to, as an absolute link, or None."""
    import html as htmlmod
    for tag_re, attr in ((PDF_META_TAG, "content"), (PDF_LINK_TAG, "href")):
        for tag in tag_re.findall(html):
            m = ATTR[attr].search(tag)
            link = htmlmod.unescape(next(g for g in m.groups() if g is not None)).strip() if m else ""
            if link:
                link = urllib.parse.urljoin(base, link)
                if link.startswith(("http://", "https://")):
                    return link
    return None


def download_pdf(url: str, dest: Path, follow: bool = True, headers: dict | None = None) -> tuple[bool, str]:
    """Download one PDF; reject anything that isn't actually a PDF or is too large. If the link gives a landing
    page instead, follow the PDF link the page names (citation_pdf_url), once."""
    url = clean_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/pdf"} | (headers or {}))
    polite.wait(url)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            chunks, size, start = [], 0, time.monotonic()
            while size <= MAX_PDF_BYTES:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if time.monotonic() - start > MAX_DOWNLOAD_SECONDS:
                    return False, f"too slow (gave up after {MAX_DOWNLOAD_SECONDS // 60} min)"
            data = b"".join(chunks)
            final = r.geturl() or url
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError) as e:
        return False, f"network error: {getattr(e, 'reason', e)}"
    except Exception as e:                  # a malformed reply (bad chunking, reset) shouldn't stop the batch
        return False, f"network error: {e.__class__.__name__}"
    if len(data) > MAX_PDF_BYTES:
        return False, "larger than 40 MB"
    if not data.startswith(b"%PDF"):
        link = pdf_link_in(data[:2_000_000].decode("utf-8", "replace"), final) if follow else None
        if link and link not in (url, final):
            ok, msg = download_pdf(link, dest, follow=False)
            if ok:
                return True, f"{msg}, from the PDF link on the landing page"
            return False, f"landing page; its PDF link gave {msg}"
        if follow:
            return False, "not a PDF, and the page names no PDF link (a bot check, or a page that needs a browser)"
        return False, "not a PDF"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True, f"{len(data) / 1e6:.1f} MB"


def safe_name(n: int, doi: str) -> str:
    return f"{n:03d}-" + re.sub(r"[^a-z0-9]+", "_", doi.lower())[:80] + ".pdf"


def text_file_for(slug: str) -> Path:
    return TEXT_DIR / f"{slug}.txt"


# ---------------------------------------------------------------- database steps

def _papers(con, slug: str | None):
    """One paper, or all of them for slug=None. An empty slug is a bug, not "all": it once re-parsed every paper's
    references (wiping their lookups) when a paper with a Russian title got an empty id."""
    if slug is not None:
        if not slug:
            raise ValueError("empty paper id")
        return con.execute("SELECT * FROM papers WHERE slug = ?", (slug,)).fetchall()
    return con.execute("SELECT * FROM papers ORDER BY slug").fetchall()


def extract(con, slug: str | None = None) -> list[tuple[str, int, int]]:
    """Parse reference lists into the refs table (replacing earlier ones). Returns (slug, refs, with DOI)."""
    out = []
    for p in _papers(con, slug):
        tf = text_file_for(p["slug"])
        if not tf.exists():
            continue
        entries = parse(tf)
        with con:
            con.execute("DELETE FROM refs WHERE paper_id = ?", (p["id"],))
            for n, entry in enumerate(entries, start=1):
                doi = find_doi(entry)
                con.execute("INSERT INTO refs (paper_id, n, text, doi, doi_source) VALUES (?, ?, ?, ?, ?)",
                            (p["id"], n, entry, doi, "text" if doi else None))
        out.append((p["slug"], len(entries), sum(1 for e in entries if find_doi(e))))
    return out


RESOLVE_WORKERS = 8   # references looked up at once; polite.py keeps each site at its own pace


def _look_up(r: dict) -> dict:
    """Network side of resolving one reference (no database): its DOI (printed, or matched on Crossref) and the
    open-access copies OpenAlex lists."""
    doi, source, note = r["doi"], r["doi_source"], None
    if not doi:
        doi, note = crossref_lookup(r["text"])
        source = "crossref" if doi else None
    if not doi:
        return {"status": "no_doi", "note": note}
    work = openalex_lookup(doi)
    if not work:
        return {"status": "closed", "doi": doi, "doi_source": source, "note": "DOI not found in OpenAlex"}
    urls = pdf_candidates(work)
    return {"status": "oa_found" if urls else "closed", "doi": doi, "doi_source": source, "title": work.get("title"),
            "year": work.get("publication_year"), "is_oa": int(bool((work.get("open_access") or {}).get("is_oa"))),
            "pdf_urls": json.dumps(urls), "note": note}


def resolve(con, slug: str | None = None, limit: int | None = None, log=print, slugs: list[str] | None = None,
            workers: int | None = None, progress=None, should_stop=None) -> dict:
    """Find a DOI for each reference (printed, or via Crossref), then its open-access copies (OpenAlex).

    Several references are looked up at once (network only, in threads); each result is saved here, one at a time,
    as it arrives, so Stop or a crash loses nothing already done. slug: one paper; slugs: several; neither: all."""
    where, params = ["r.status IN ('parsed', 'no_doi')"], []
    if slug:
        where.append("p.slug = ?"); params.append(slug)
    elif slugs is not None:
        if not slugs:
            return {}
        where.append(f"p.slug IN ({','.join('?' * len(slugs))})"); params += slugs
    rows = [dict(r) for r in con.execute(f"SELECT r.*, p.slug FROM refs r JOIN papers p ON p.id = r.paper_id "
                                         f"WHERE {' AND '.join(where)} ORDER BY p.slug, r.n", params)]
    rows = rows[:limit] if limit else rows
    stats = {"oa_found": 0, "closed": 0, "no_doi": 0, "error": 0, "stopped": 0}
    if not rows:
        log("No references left to look up for these papers.")
        return stats
    workers = max(1, min(workers or int(os.environ.get("RESOLVE_WORKERS", RESOLVE_WORKERS)), len(rows)))
    log(f"Looking up {len(rows):,} references, {workers} at a time")
    done = 0

    def save(r, res):
        nonlocal done
        done += 1
        tag = f"[{done}/{len(rows)}] {r['slug'][:30]} #{r['n']}"
        if isinstance(res, BudgetExhausted):
            log(f"{tag}: stopped: {res}")
            return "stop"
        if isinstance(res, Exception):                  # one odd reference shouldn't stop the rest
            stats["error"] += 1
            log(f"{tag}: not looked up ({res.__class__.__name__}: {res})")
            return None
        cols = [k for k in ("doi", "doi_source", "title", "year", "is_oa", "pdf_urls") if k in res]
        con.execute(f"UPDATE refs SET status = ?, note = ?{''.join(', ' + c + ' = ?' for c in cols)} WHERE id = ?",
                    (res["status"], res.get("note"), *[res[c] for c in cols], r["id"]))
        con.commit()
        stats[res["status"]] += 1
        if res["status"] == "no_doi":
            log(f"{tag}: no DOI ({res['note']})")
        else:
            n = len(json.loads(res.get("pdf_urls") or "[]"))
            log(f"{tag}: {res['status']} ({n} PDF link{'s' * (n != 1)}) {res['doi']}")
        if progress:
            progress(done, len(rows))

    from . import parallel
    run = parallel.run(rows, _look_up, save, workers=workers, log=log, should_stop=should_stop,
                       is_negative=lambda res: res["status"] in ("no_doi", "closed"))
    stats["stopped"] = run["stopped"]
    if run["stopped"]:
        log(f"Stopped: {stats['stopped']:,} references not looked up (they stay 'not looked up yet')")
    log("Done: " + ", ".join(f"{v:,} {k.replace('_', ' ')}" for k, v in stats.items() if v))
    return stats


def download(con, slug: str | None = None, limit: int | None = None, dry_run: bool = False, log=print) -> None:
    """Download open-access PDFs for resolved references into data/refs/<paper slug>/."""
    where = "r.status IN ('oa_found', 'download_failed')" + (" AND p.slug = ?" if slug else "")
    rows = con.execute(f"SELECT r.*, p.slug FROM refs r JOIN papers p ON p.id = r.paper_id WHERE {where} "
                       "ORDER BY p.slug, r.n", (slug,) if slug else ()).fetchall()
    rows = rows[:limit] if limit else rows
    for i, r in enumerate(rows, start=1):
        dest = REFS_DIR / r["slug"] / safe_name(r["n"], r["doi"])
        urls = json.loads(r["pdf_urls"] or "[]")
        if dry_run:
            log(f"[{i}/{len(rows)}] would try {len(urls)} link(s) for {r['doi']} -> {dest.relative_to(DATA.parent)}")
            continue
        reasons = []
        for url in urls:
            ok, msg = download_pdf(url, dest)  # download_pdf keeps to one request a second per host
            if ok:
                con.execute("UPDATE refs SET status = 'downloaded', pdf_file = ?, note = ? WHERE id = ?",
                            (str(dest.relative_to(DATA)), f"from {urllib.parse.urlparse(url).netloc} ({msg})", r["id"]))
                log(f"[{i}/{len(rows)}] downloaded {r['doi']} ({msg}) from {urllib.parse.urlparse(url).netloc}")
                break
            reasons.append(f"{urllib.parse.urlparse(url).netloc}: {msg}")
        else:
            con.execute("UPDATE refs SET status = 'download_failed', note = ? WHERE id = ?", ("; ".join(reasons), r["id"]))
            log(f"[{i}/{len(rows)}] failed {r['doi']}: {'; '.join(reasons)}")
        con.commit()


def status_counts(con):
    return con.execute(
        "SELECT p.slug, count(r.id) total, sum(r.doi IS NOT NULL) doi, sum(r.status = 'oa_found') oa, "
        "sum(r.status = 'downloaded') got, sum(r.status = 'closed') closed, sum(r.status = 'no_doi') nodoi, "
        "sum(r.status = 'download_failed') failed, sum(r.status = 'parsed') todo "
        "FROM papers p LEFT JOIN refs r ON r.paper_id = p.id GROUP BY p.id ORDER BY p.slug"
    ).fetchall()


# ---------------------------------------------------------------- relevance + adding references as papers

# A reference is suggested if it matches a CORE topic and at least one other group.
CORE = {"WAAM / arc AM": r"wire.{0,3}arc|waam|wire \+ arc|arc additive|arc.based additive|directed energy deposition|\bded\b",
        "wire-fed AM": r"wire.{0,20}(?:laser|electron.beam)|(?:laser|electron.beam).{0,30}\bwire|\bwlam\b|\bwl.?ded\b|"
                       r"\bebam\b|wire.?fe(?:e)?d|wire.?based (?:additive|directed|ded|deposition)",
        "arc process": r"gmaw|gtaw|gas metal arc|gas tungsten arc|\bmig\b|\bmag\b|\btig\b|cold metal transfer|\bcmt\b|"
                       r"plasma arc|\bpaw\b|metal transfer|droplet transfer",
        "welding": r"weld",
        "additive manufacturing": r"additive manufactur|3.?d print|metal printing"}
TOPICS = {"defects": r"defect|poros|pore|crack|lack.of.fusion|spatter|humping|distortion|residual stress|oxid|inclusion|anomal",
          "sensing / NDT": r"monitor|sensor|sensing|in.situ|in.process|camera|acoustic|ultrason|eddy|thermograph|infrared|pyromet|spectroscop|x.ray|tomograph|non.?destructive|\bndt\b|\bnde\b|inspection|"
                           r"measur|real.time|vision|imag(?:e|ing)|signal|detect|recogni|classif|machine learning|deep learning|neural|quality assess",
          "process": r"melt pool|molten pool|bead|deposition|arc\b|metal transfer|shielding|heat input|interlayer|cold metal transfer|\bcmt\b",
          "materials": r"alumin|titanium|ti.6al|steel|inconel|nickel|invar|magnesium|copper|bronze"}


def abstract_of(work: dict | None) -> str:
    """OpenAlex stores abstracts as an inverted index; rebuild the text."""
    inv = (work or {}).get("abstract_inverted_index") or {}
    words = sorted((pos, w) for w, positions in inv.items() for pos in positions)
    return " ".join(w for _, w in words)


def relevance(ref) -> dict:
    """Keyword relevance of a reference to WAAM defects and sensing, from its title, text and abstract."""
    work = openalex_lookup(ref["doi"]) if ref["doi"] else None  # served from the cache
    text = " ".join([ref["title"] or "", ref["text"] or "", abstract_of(work)])
    return screen(text) | {"has_abstract": bool(work and work.get("abstract_inverted_index"))}


def screen(text: str) -> dict:
    """The topic check on a piece of text (title, reference or abstract): no network."""
    text = (text or "").lower()
    core = [k for k, pat in CORE.items() if re.search(pat, text)]
    topics = [k for k, pat in TOPICS.items() if re.search(pat, text)]
    # WAAM itself needs one topic; general welding or AM needs two (keeps out e.g. polymer AM, laser cladding)
    # Arc welding with defects or sensing is enough on its own: weld monitoring carries straight over to WAAM.
    focus = {"defects", "sensing / NDT"} & set(topics)
    suggested = (bool({"WAAM / arc AM", "wire-fed AM"} & set(core)) and len(topics) >= 1) or \
                (bool(core) and len(topics) >= 2) or (bool({"welding", "arc process"} & set(core)) and bool(focus))
    # Scope: wire-fed processes. Wire-arc, or wire melted by a laser or electron beam (WLAM, wire EBAM);
    # powder, friction-stir and other non-wire work is out.
    from .scope import text_is_wire_arc, text_is_wire_beam
    arc, non_arc = text_is_wire_arc(text)
    beam = not arc and text_is_wire_beam(text)
    scope = "wire-arc" if arc else "wire-laser or wire-EB" if beam else (
        "non-arc process" if non_arc else "no arc process mentioned")
    return {"core": core, "topics": topics, "score": 2 * len(core) + len(topics),
            "suggested": suggested and (arc or beam), "scope": scope}


def candidates(con, slug: str | None = None):
    """Downloaded references that aren't papers in the database yet, one per DOI, with relevance."""
    sql = ("SELECT r.*, p.slug AS citing_slug, p.title AS citing_title FROM refs r JOIN papers p ON p.id = r.paper_id "
           "WHERE r.status = 'downloaded' AND r.doi IS NOT NULL "
           "AND lower(r.doi) NOT IN (SELECT lower(doi) FROM papers WHERE doi IS NOT NULL)")
    rows = con.execute(sql + (" AND p.slug = ?" if slug else "") + " ORDER BY r.id", (slug,) if slug else ()).fetchall()
    seen, out = {}, []
    for r in rows:
        key = r["doi"].lower()
        if key in seen:
            seen[key]["cited_by"].append(r["citing_slug"])
            continue
        item = {"ref": r, "rel": relevance(r), "cited_by": [r["citing_slug"]]}
        seen[key] = item
        out.append(item)
    return sorted(out, key=lambda c: (-c["rel"]["suggested"], -c["rel"]["score"], c["ref"]["title"] or ""))


PAPER_TYPES = {"review": "review", "proceedings-article": "conference", "dissertation": "thesis",
               "book-chapter": "other", "article": "other"}


def add_as_paper(con, ref_id: int, log=print) -> str | None:
    """Turn a downloaded reference into a paper: copy the PDF, extract text, fill metadata from OpenAlex,
    and parse its own reference list. Defect examples are left for the extraction step (extracted = 0)."""
    r = con.execute("SELECT * FROM refs WHERE id = ?", (ref_id,)).fetchone()
    if not r or r["status"] != "downloaded" or not r["doi"]:
        log(f"ref {ref_id}: not a downloaded reference with a DOI, skipped")
        return None
    existing = con.execute("SELECT slug FROM papers WHERE lower(doi) = lower(?)", (r["doi"],)).fetchone()
    if existing:
        log(f"{r['doi']}: already in the database as {existing['slug']}")
        return None
    return add_pdf(con, DATA / r["pdf_file"], r["doi"], r["title"] or r["text"][:150], r["year"],
                   "reference", r["paper_id"], log)


def free_pdf_name(con, name: str, doi: str | None) -> Path:
    """A path in the papers folder whose file name is free AND whose paper id (slug_for) isn't used by any paper
    or text file. Paper ids are cut at 80 characters, so two long titles that start alike, or the same paper
    dropped twice, would otherwise share an id, and the second would overwrite the first one's text."""
    from .pdftext import slug_for
    from . import PDF_DIR
    taken = {r[0] for r in con.execute("SELECT slug FROM papers")}

    def free(p: Path) -> bool:
        s = slug_for(p)
        return not p.exists() and s not in taken and not (TEXT_DIR / f"{s}.txt").exists()
    first = PDF_DIR / f"{name}.pdf"
    if free(first):
        return first
    tag = (doi or "").replace("/", "_") or str(int(time.time()))
    short = name[:60].rstrip()                     # short enough that the suffix survives the 80-character id
    for cand in [f"{short} {tag}"] + [f"{short} {i}" for i in range(2, 1000)]:
        p = PDF_DIR / f"{cand}.pdf"
        if free(p):
            return p
    raise RuntimeError(f"no free file name for {name!r}")


def add_pdf(con, pdf_file: Path, doi: str | None, fallback_title: str, fallback_year, added_via: str,
            added_from: int | None, log=print) -> str:
    """Copy a PDF into the papers folder, extract its text, fill metadata from OpenAlex and parse its
    references. Defect examples are left for the extraction step (extracted = 0)."""
    from .pdftext import extract as extract_text, slug_for
    from . import PDF_DIR
    import shutil

    work = (openalex_lookup(doi) if doi else None) or {}
    title = work.get("title") or fallback_title
    name = re.sub(r"[^\w\s\-+]", "", title)[:120].strip() or "paper " + (doi or str(int(time.time()))).replace("/", "_")
    pdf_dest = free_pdf_name(con, name, doi)
    slug = slug_for(pdf_dest)
    shutil.copy2(pdf_file, pdf_dest)
    try:
        extract_text(pdf_dest, log=log)
    except Exception:
        pdf_dest.unlink(missing_ok=True)          # don't leave a copy with no paper behind
        raise
    authors = [a.get("author", {}).get("display_name") for a in work.get("authorships") or []]
    try:
        with con:
            con.execute(
                "INSERT INTO papers (slug, title, authors, year, doi, pdf_file, paper_type, added_via, added_from, extracted) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                (slug, title, json.dumps([a for a in authors if a]), work.get("publication_year") or fallback_year,
                 doi.lower() if doi else None, pdf_dest.name, PAPER_TYPES.get(work.get("type"), "other"), added_via,
                 added_from),
            )
    except Exception:                             # undo the copy and its text, so nothing half-added is left
        pdf_dest.unlink(missing_ok=True)
        for f in (TEXT_DIR / f"{slug}.txt", TEXT_DIR / f"{slug}.ocr.json"):
            f.unlink(missing_ok=True)
        raise
    if work.get("authorships"):                   # authors and affiliations, for the Authors page
        from . import authors
        pid = con.execute("SELECT id FROM papers WHERE slug = ?", (slug,)).fetchone()[0]
        authors.save_work(con, pid, work)
    n = extract(con, slug)
    nrefs = n[0][1] if n else 0
    log(f"added {slug[:60]} ({nrefs} references parsed; defect examples not extracted yet)")
    return slug
