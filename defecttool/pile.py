"""The suggested pile: papers that look like WAAM defect or sensing work and aren't in the database yet.

Two ways in:
  scan_references  every reference of every paper, checked on its title (no network, takes a second).
                   Most references were never looked up online, so the check reads the reference as
                   printed, with journal names taken out first: a paper in "Additive Manufacturing" or
                   "Welding in the World" isn't about WAAM just because of where it was published.
  search_web       a keyword search of OpenAlex (titles and abstracts of ~250M works); the results are
                   checked the same way, on title + abstract, and the ones you tick go on the pile.

From the pile: fetch finds a DOI (Crossref, if the reference didn't print one) and a legal open-access
PDF (OpenAlex), and add_papers turns downloaded PDFs into papers waiting for extraction.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import urllib.parse

from . import DATA
from . import refs as refsmod
from .refs import screen

PILE_DIR = DATA / "pile"
SEARCH_MAX_AGE = 24 * 3600   # repeat searches within a day are served from the cache

# Journal and conference names that contain topic words. Taken out of a reference before the topic check.
VENUES = re.compile(r"""(?ix)
    \b(?:progress\ in\ |3d\ printing\ and\ |international\ journal\ of\ )?additive\ manufactur\w*(?:\ letters)?
        (?=\s*[,.:;]?\s*(?:\d|\((?:19|20)\d\d\)|vol\b))     # "Additive Manufacturing 21 (2018)", not "... (WAAM)"
  | \badd(?:it)?\.?\s?manuf(?:actur)?\w*\.?(?:\s?lett\.?)? # Addit. Manuf., Add. Manufactur.
  | \bprog\.?\ addit\.?\ manuf\.?
  | \brapid\ prototyping\ j(?:ournal|\.)?
  | \bvirtual\ and\ physical\ prototyping
  | \bsolid\ freeform\ fabrication\ symposium[^,.;]*
  | \bweld(?:ing)?\.?\ (?:j(?:ournal)?|world|in\ the\ world|int(?:ernational)?|res(?:earch)?(?:\ supplement)?|cutt?(?:ing)?)\b\.?
  | \bweld(?:ing)?\ (?:and|&)\ cutting
  | \bsci(?:ence)?\.?\s?(?:and\ |&\ )?technol(?:ogy)?\.?\s?(?:of\ )?weld(?:ing)?\.?\s?(?:and\ |&\ )?join(?:ing)?\.?
  | \b(?:china|chinese|japan|japanese|american|australian)\ welding\ (?:society|institut\w*|journal)
  | \btrans(?:actions)?\.?\ (?:of\ the\ )?china\ weld(?:ing)?\.?\ inst\w*\.?
  | \bq\.?\ ?j\.?\ jpn\.?\ weld\.?\ soc\.?
  | \bsensors(?=\s*\d|\s*\(|\s*[,;]\s*\d)                    # MDPI "Sensors 2021, 21, ..."
  | \bsens(?:ors|\.)\ (?:and|&)\ actuators?\ ?[ab]?
  | \bieee\ sensors\ j(?:ournal|\.)?
  | \bndt\s?(?:&|and)?\s?e\.?\ int(?:ernational|\.)?
  | \bj(?:ournal|\.)?\ (?:of\ )?nondestruct(?:ive|\.)\ eval(?:uation|\.)?
  | \binsight\s?[-–]\s?non-?destructive\ testing\ and\ condition\ monitoring
  | \bmech(?:anical|\.)\ syst(?:ems|\.)\ (?:and\ )?signal\ process(?:ing|\.)?
  | \binfrared\ phys(?:ics|\.)\ (?:(?:and|&)\ )?technol(?:ogy|\.)?
  | \bopt(?:ics|\.)\ (?:(?:and|&)\ )?lasers?\ (?:in\ )?(?:eng(?:ineering|\.)?|technol(?:ogy|\.)?)
  | \bj(?:ournal|\.)?\ (?:of\ )?laser\ appl(?:ications|\.)?
  | \blasers\ in\ manufactur\w*
  | \bpowder\ (?:technol(?:ogy|\.)?|metall(?:urgy|\.)?)
  | \bmater(?:ials|\.)\ sci(?:ence|\.)?\ (?:(?:and|&)\ )?eng(?:ineering|\.)?\ ?a?
  | \bj(?:ournal|\.)?\ (?:of\ )?mater(?:ials|\.)\ process(?:ing|\.)\ technol(?:ogy|\.)?
  | \bj(?:ournal|\.)?\ (?:of\ )?manuf(?:acturing|\.)\ process(?:es|\.)?
""")
JUNK = re.compile(r"\[crossref\]|\[google scholar\]|\[pubmed\]|https?://\S+|\bdoi:?\s*10\.\S+|\b10\.\d{4,9}/\S+", re.I)


def match_text(text: str, title: str | None = None) -> str:
    """What the topic check reads: the looked-up title if there is one, else the reference minus venues and links."""
    if title:
        return title
    return re.sub(r"\s+", " ", VENUES.sub(" ", JUNK.sub(" ", text or ""))).strip()


def display_text(text: str) -> str:
    return re.sub(r"\s+", " ", JUNK.sub("", text or "")).strip()[:300]


def year_of(text: str) -> int | None:
    m = re.search(r"\((19[5-9]\d|20[0-3]\d)[a-z]?\)", text or "") or re.search(r"\b(19[5-9]\d|20[0-3]\d)\b(?![–-]\d)", text or "")
    return int(m.group(1)) if m else None


def shingles(s: str, k: int = 3) -> set[str]:
    """Runs of three consecutive words. Matching on runs, not single words, keeps word order: a short
    title like "Wire + Arc Additive Manufacturing" shares its words with half the reference lists."""
    t = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", s or "").lower())
    return {" ".join(t[i:i + k]) for i in range(len(t) - k + 1)}


def contains(text_sh: set[str], title_sh: set[str]) -> bool:
    """The title appears (nearly) whole in the text. Titles under six words never match: too generic."""
    return len(title_sh) >= 4 and len(title_sh & text_sh) / len(title_sh) >= 0.9


def same_work(a: set[str], b: set[str]) -> bool:
    """Two printings of the same reference (e.g. a looked-up title and a printed reference, or two citation
    styles): one is nearly contained in the other, or they share a long stretch (the title)."""
    small, shared = min(len(a), len(b)), len(a & b)
    return small >= 4 and (shared / small >= 0.9 or (shared >= 10 and shared / small >= 0.6))


class _Papers:
    """The papers already in the database, to keep them off the pile."""

    def __init__(self, con):
        rows = con.execute("SELECT slug, title, lower(doi) doi FROM papers").fetchall()
        self.by_doi = {r["doi"]: r["slug"] for r in rows if r["doi"]}
        self.titles = [(shingles(r["title"]), r["slug"]) for r in rows]

    def find(self, doi: str | None, text: str) -> str | None:
        if doi and doi.lower() in self.by_doi:
            return self.by_doi[doi.lower()]
        sh = shingles(text)
        for title_sh, slug in self.titles:
            if contains(sh, title_sh):
                return slug
        return None


def find_on_pile(con, doi: str | None, title: str):
    """The pile row for a work: by DOI, or a reference printed without a DOI whose text contains the title."""
    if doi:
        row = con.execute("SELECT * FROM pile WHERE doi = ?", (doi,)).fetchone()
        if row:
            return row
    tsh = shingles(title)
    for row in con.execute("SELECT * FROM pile WHERE doi IS NULL"):
        if contains(shingles(row["match_text"]), tsh):
            return row
    return None


class PileIndex:
    """find_on_pile for many titles at once: the pile is read and its texts cut into word runs only once."""

    def __init__(self, con):
        self.by_doi = {r["doi"]: r for r in con.execute("SELECT * FROM pile WHERE doi IS NOT NULL")}
        self.no_doi = [(shingles(r["match_text"]), r) for r in con.execute("SELECT * FROM pile WHERE doi IS NULL")]

    def find(self, doi: str | None, title: str):
        if doi and doi in self.by_doi:
            return self.by_doi[doi]
        tsh = shingles(title)
        return next((r for sh, r in self.no_doi if contains(sh, tsh)), None)


def _rel(row) -> dict:
    return json.loads(row["reasons"] or "{}")


# ---------------------------------------------------------------- 1. every paper's references

def scan_references(con, log=print) -> dict:
    """Check every reference of every paper on its title; put the WAAM-looking ones on the pile.
    Items already on the pile keep their status (a dismissed one stays dismissed)."""
    known = _Papers(con)
    rows = con.execute("SELECT r.*, p.slug FROM refs r JOIN papers p ON p.id = r.paper_id ORDER BY r.id").fetchall()
    groups: list[dict] = []
    by_doi: dict[str, dict] = {}
    stats = {"references": len(rows), "suggested_refs": 0, "already_papers": 0}
    for r in rows:
        mt = match_text(r["text"], r["title"])
        rel = screen(mt)
        if not rel["suggested"]:
            continue
        stats["suggested_refs"] += 1
        doi = (r["doi"] or "").lower() or None
        if known.find(doi, r["title"] or r["text"]):
            stats["already_papers"] += 1
            continue
        w = shingles(mt)
        g = by_doi.get(doi) if doi else None
        if g is None:
            g = next((x for x in groups if (not doi or not x["doi"]) and same_work(w, x["words"])), None)
        if g is None:
            g = {"doi": doi, "title": r["title"] or display_text(r["text"]), "year": r["year"] or year_of(r["text"]),
                 "words": w, "match": mt, "rel": rel, "cited_by": [], "ref_ids": []}
            groups.append(g)
        else:
            g["words"] |= w   # both printings, so later ones can match either
            if doi and not g["doi"]:
                g["doi"] = doi
        if r["title"] and g["title"] != r["title"]:
            g["title"], g["match"], g["rel"] = r["title"], mt, rel
        if g["doi"]:
            by_doi[g["doi"]] = g
        if r["slug"] not in g["cited_by"]:
            g["cited_by"].append(r["slug"])
        g["ref_ids"].append(r["id"])

    existing = con.execute("SELECT * FROM pile").fetchall()
    ex_doi = {e["doi"]: e for e in existing if e["doi"]}   # includes web-search finds: they gain "cited by"
    ex_words = [(shingles(e["match_text"]), e) for e in existing if e["source"] == "references"]
    new = updated = 0
    with con:
        for g in groups:
            e = ex_doi.get(g["doi"]) if g["doi"] else None
            e = e or next((x for ww, x in ex_words if same_work(g["words"], ww)), None)
            score = g["rel"]["score"] + 2 * (len(g["cited_by"]) - 1)
            if e:
                cited = sorted(set(json.loads(e["cited_by"] or "[]")) | set(g["cited_by"]))
                ids = sorted(set(json.loads(e["ref_ids"] or "[]")) | set(g["ref_ids"]))
                con.execute("UPDATE pile SET cited_by = ?, ref_ids = ?, score = ?, doi = coalesce(doi, ?) WHERE id = ?",
                            (json.dumps(cited), json.dumps(ids), score, _free_doi(con, g["doi"], e["id"]), e["id"]))
                updated += 1
            else:
                con.execute("INSERT INTO pile (doi, title, year, source, cited_by, ref_ids, match_text, reasons, score) "
                            "VALUES (?, ?, ?, 'references', ?, ?, ?, ?, ?)",
                            (_free_doi(con, g["doi"]), g["title"], g["year"], json.dumps(g["cited_by"]),
                             json.dumps(g["ref_ids"]), g["match"], json.dumps(g["rel"]), score))
                new += 1
    sync_added(con)
    stats |= {"distinct": len(groups), "new": new, "updated": updated}
    log(f"Checked {stats['references']} references: {stats['suggested_refs']} look like WAAM defect/sensing work, "
        f"{stats['already_papers']} of those are already papers; {stats['distinct']} distinct works "
        f"({new} new on the pile, {updated} already there)")
    return stats


def _free_doi(con, doi: str | None, own_id: int | None = None) -> str | None:
    """A DOI another pile row already has can't be stored twice (the search may have found it first)."""
    if not doi:
        return None
    row = con.execute("SELECT id FROM pile WHERE doi = ?", (doi,)).fetchone()
    return doi if not row or row["id"] == own_id else None


def sync_added(con) -> None:
    """Mark pile items whose DOI has become a paper (by any route) as added."""
    with con:
        con.execute("UPDATE pile SET status = 'added', paper_slug = (SELECT slug FROM papers WHERE lower(papers.doi) = pile.doi) "
                    "WHERE status <> 'added' AND doi IN (SELECT lower(doi) FROM papers WHERE doi IS NOT NULL)")


# ---------------------------------------------------------------- 2. web search

SORTS = {"relevance": None, "newest": "publication_date:desc", "most cited": "cited_by_count:desc"}
FIELDS = ("id,doi,title,publication_year,authorships,primary_location,open_access,best_oa_location,"
          "locations,abstract_inverted_index,type,cited_by_count")


MAX_RESULTS = 500
PER_REQUEST = 200        # OpenAlex returns at most 200 results per request; more means more pages


def search_web(con, query: str, limit: int = 25, from_year: int | None = None, oa_only: bool = False,
               sort: str = "relevance", hide_known: bool = False) -> dict:
    """Search OpenAlex for works matching the words; check each result's title + abstract for topic and scope.
    Up to 500 results, fetched in pages of 200 (each page is one request against the daily budget).
    hide_known leaves out results already in the database or on the pile (counted in "hidden")."""
    limit = max(1, min(int(limit), MAX_RESULTS))
    params = {"search": query, "per-page": min(limit, PER_REQUEST), "select": FIELDS}
    filters = []
    if from_year:
        filters.append(f"from_publication_date:{int(from_year)}-01-01")
    if oa_only:
        filters.append("open_access.is_oa:true")
    if filters:
        params["filter"] = ",".join(filters)
    if SORTS.get(sort):
        params["sort"] = SORTS[sort]
    works, total, page, requests = [], None, 1, 0
    while len(works) < limit:
        data = refsmod._get_json("https://api.openalex.org/works?" + urllib.parse.urlencode({**params, "page": page}),
                                 max_age=SEARCH_MAX_AGE)
        requests += 1
        if data is None:
            if works:                                   # keep what earlier pages gave
                break
            raise RuntimeError("OpenAlex didn't answer (network problem?)")
        total = (data.get("meta") or {}).get("count")
        batch = data.get("results") or []
        works += batch
        if len(batch) < params["per-page"]:             # no more results
            break
        page += 1
    known = _Papers(con)
    on_pile = PileIndex(con)
    results, hidden = [], 0
    for w in works[:limit]:
        # search can't return oa_locations; rebuild it from locations for pdf_candidates
        w.setdefault("oa_locations", [loc for loc in w.get("locations") or [] if loc.get("is_oa")])
        doi = (w.get("doi") or "").replace("https://doi.org/", "").lower() or None
        title = w.get("title") or ""
        abstract = refsmod.abstract_of(w)
        authors = [a.get("author", {}).get("display_name") for a in w.get("authorships") or []]
        venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
        p = on_pile.find(doi, title)
        in_db = known.find(doi, title)
        if hide_known and (in_db or p):
            hidden += 1
            continue
        results.append({
            "openalex": w.get("id"), "doi": doi, "title": title, "year": w.get("publication_year"),
            "authors": [a for a in authors if a], "venue": venue, "abstract": abstract,
            "cited_by_count": w.get("cited_by_count"), "is_oa": int(bool((w.get("open_access") or {}).get("is_oa"))),
            "pdf_urls": refsmod.pdf_candidates(w), "rel": screen(title + " " + abstract),
            "in_db": in_db, "pile_id": p["id"] if p else None, "pile_status": p["status"] if p else None,
        })
    return {"query": query, "total": total, "results": results, "hidden": hidden, "fetched": min(len(works), limit),
            "requests": requests}


def add_search_results(con, results: list[dict], query: str) -> tuple[int, int]:
    """Put chosen search results on the pile. Returns (added, already there or in the database)."""
    added = skipped = 0
    index = PileIndex(con)
    with con:
        for r in results:
            if r.get("in_db") or not r.get("title"):
                skipped += 1
                continue
            same = index.find(r["doi"], r["title"])
            if same:  # already there; a reference printed without a DOI gains the search's details
                if not same["doi"] and r["doi"]:
                    con.execute("UPDATE pile SET doi = ?, title = ?, year = coalesce(year, ?), authors = ?, venue = ?, "
                                "is_oa = ?, pdf_urls = ? WHERE id = ?",
                                (r["doi"], r["title"], r["year"], json.dumps(r["authors"][:20]), r["venue"], r["is_oa"],
                                 json.dumps(r["pdf_urls"]), same["id"]))
                    index.by_doi[r["doi"]] = same
                skipped += 1
                continue
            con.execute("INSERT INTO pile (doi, title, year, authors, venue, source, query, match_text, reasons, score, "
                        "is_oa, pdf_urls) VALUES (?, ?, ?, ?, ?, 'web search', ?, ?, ?, ?, ?, ?)",
                        (r["doi"], r["title"], r["year"], json.dumps(r["authors"][:20]), r["venue"], query,
                         r["title"], json.dumps(r["rel"]), r["rel"]["score"], r["is_oa"], json.dumps(r["pdf_urls"])))
            if r["doi"]:
                index.by_doi[r["doi"]] = {"doi": r["doi"]}   # the same work twice in one batch: add it once
            added += 1
    return added, skipped


# ---------------------------------------------------------------- 3. fetch PDFs and add as papers

WORKERS = 6   # parallel lookups; the per-site pace in polite.py keeps each service at a polite rate


def fetch(con, ids: list[int], log=print, workers: int | None = None, progress=None, should_stop=None) -> dict:
    """For each pile item: find its DOI if needed, look for a legal open-access copy, download it.

    The lookups and downloads run in parallel threads (network only, no database). Each result is saved
    here, on this thread, as it arrives, so there's still only one database writer and a stop or crash
    loses nothing already done.
    """
    import os
    from . import parallel

    workers = workers or int(os.environ.get("PILE_WORKERS", WORKERS))
    known = _Papers(con)
    rows = {r["id"]: dict(r) for r in con.execute(
        f"SELECT * FROM pile WHERE id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
    have = {r["doi"]: r["pdf_file"] for r in con.execute(
        "SELECT lower(doi) doi, pdf_file FROM refs WHERE status = 'downloaded' AND doi IS NOT NULL")}
    todo = []
    for pid in ids:
        item = rows.get(pid)
        if not item or item["status"] in ("downloaded", "added"):
            log(f"#{pid}: {'already ' + item['status'] if item else 'not on the pile'}")
            continue
        ref_ids = json.loads(item["ref_ids"] or "[]")
        row = con.execute("SELECT text FROM refs WHERE id = ?", (ref_ids[0],)).fetchone() if ref_ids else None
        item["ref_text"] = display_text(row["text"]) if row else None
        todo.append(item)
    stats = {"downloaded": 0, "closed": 0, "download_failed": 0, "added": 0, "merged": 0, "error": 0, "stopped": 0}
    if not todo:
        return stats
    log(f"Checking {len(todo)} paper(s) with {min(workers, len(todo))} parallel lookups")
    from .finders import semantic_scholar_batch
    with_doi = [i["doi"] for i in todo if i["doi"]]
    n = semantic_scholar_batch(with_doi)               # one request instead of one a second
    if n:
        log(f"Semantic Scholar: {n} DOIs looked up in one batch")
    elif with_doi:
        log("Semantic Scholar: batch lookup busy or already cached; any left are asked one at a time (slower)")
    done = 0

    def save(item, res):
        nonlocal done
        done += 1
        tag = f"[{done}/{len(todo)}] #{item['id']}"
        if isinstance(res, refsmod.BudgetExhausted):
            log(f"{tag}: stopped: {res}")
            return "stop"
        if isinstance(res, Exception):              # one bad paper (or a hung site) shouldn't stop the rest
            stats["error"] += 1
            log(f"{tag}: not checked ({res.__class__.__name__}: {res}); still under 'To check'")
            return None
        for msg in res["log"]:
            log(f"{tag}: {msg}")
        stats[_save(con, item, res, tag, log)] += 1
        if progress:
            progress(done, len(todo))

    run = parallel.run(todo, lambda item: _find_one(item, known, have), save, workers=min(workers, len(todo)),
                       log=log, should_stop=should_stop,
                       is_negative=lambda res: res["status"] in ("closed", "download_failed"))
    stats["stopped"] = run["stopped"]
    if run["stopped"]:
        log(f"Stopped: {stats['stopped']} paper(s) not checked (still under 'To check')")
    log("Done: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in stats.items() if v))
    return stats


def _find_one(item: dict, known: "_Papers", have: dict) -> dict:
    """Network side of fetch for one pile item. Touches no database; returns what to save."""
    res = {"doi": item["doi"], "log": [], "meta": None, "urls": None}
    pid = item["id"]
    doi = item["doi"]
    if not doi:
        doi, note = refsmod.crossref_lookup(item["ref_text"] or item["title"])
        if not doi:
            return res | {"status": "closed", "note": f"no DOI found: {note}", "log": [f"no DOI found ({note})"]}
        res["doi"] = doi
    slug = known.find(doi, "")
    if slug:
        return res | {"status": "added", "paper_slug": slug, "log": [f"already in the database as {slug}"]}
    if have.get(doi):  # downloaded earlier as some paper's reference
        return res | {"status": "downloaded", "pdf_file": have[doi], "note": "downloaded earlier as a reference",
                      "log": [f"already downloaded as a reference ({doi})"]}
    work = refsmod.openalex_lookup(doi) or {}
    if not work and item["source"] == "references" and item["doi"]:
        # a printed DOI OpenAlex doesn't know was probably misread from the PDF: look the reference up by its text
        better, _ = refsmod.crossref_lookup(item["ref_text"] or item["title"])
        if better and better != doi:
            res["log"].append(f"DOI {doi} not found; Crossref matched the reference to {better}")
            doi = res["doi"] = better
            work = refsmod.openalex_lookup(doi) or {}
    urls = json.loads(item["pdf_urls"] or "[]") or refsmod.pdf_candidates(work)
    if work:
        authors = [a.get("author", {}).get("display_name") for a in work.get("authorships") or []]
        res["meta"] = {"title": work.get("title"), "year": work.get("publication_year"),
                       "authors": json.dumps([a for a in authors if a][:20]),
                       "venue": ((work.get("primary_location") or {}).get("source") or {}).get("display_name"),
                       "is_oa": int(bool((work.get("open_access") or {}).get("is_oa")))}
        res["urls"] = urls
    dest = PILE_DIR / (f"{pid:05d}-" + re.sub(r"[^a-z0-9]+", "_", doi)[:80] + ".pdf")
    sources = [("OpenAlex", u) for u in urls]
    tried_extra, reasons = False, []
    while True:
        for source, url in sources:
            host = urllib.parse.urlparse(url).netloc
            ok, msg = refsmod.download_pdf(url, dest)   # paced per host by polite.wait
            if ok:
                return res | {"status": "downloaded", "pdf_file": str(dest.relative_to(DATA)),
                              "note": f"from {host} via {source} ({msg})",
                              "log": res["log"] + [f"downloaded {doi} ({msg}) from {host} via {source}"]}
            reasons.append(f"{host}: {msg}")
        if not tried_extra:  # OpenAlex had nothing that worked: ask Semantic Scholar and arXiv
            from .finders import extra_candidates
            tried_extra = True
            sources = [s for s in extra_candidates(doi, work.get("title") or item["title"]) if s[1] not in urls]
            if sources:  # keep them, so a link a site refuses to scripts can still be opened by hand
                res["urls"] = urls + [u for _, u in sources]
                continue
        break
    if reasons:
        return res | {"status": "download_failed", "note": "; ".join(reasons),
                      "log": res["log"] + [f"download failed for {doi}: {'; '.join(reasons)}"]}
    return res | {"status": "closed", "note": "no free copy (OpenAlex, Semantic Scholar, arXiv)",
                  "log": res["log"] + [f"no free copy found ({doi})"]}


def _save(con, item: dict, res: dict, tag: str, log) -> str:
    """Database side of fetch: store one result. Returns the stats key."""
    pid, doi = item["id"], res["doi"]
    if doi and doi != item["doi"]:
        other = con.execute("SELECT * FROM pile WHERE doi = ? AND id <> ?", (doi, pid)).fetchone()
        if other:  # the same work is on the pile twice (e.g. a reference and a search result): keep one
            if res["status"] == "downloaded" and other["status"] not in ("downloaded", "added"):
                con.execute("UPDATE pile SET status = 'downloaded', pdf_file = ?, note = ? WHERE id = ?",
                            (res["pdf_file"], res["note"], other["id"]))
            _merge(con, pid, other["id"])
            log(f"{tag}: same work as #{other['id']} ({doi}), merged")
            return "merged"
        con.execute("UPDATE pile SET doi = ? WHERE id = ?", (doi, pid))
    if res.get("meta"):
        m = res["meta"]
        con.execute("UPDATE pile SET title = coalesce(?, title), year = coalesce(?, year), authors = coalesce(authors, ?), "
                    "venue = coalesce(venue, ?), is_oa = ? WHERE id = ?",
                    (m["title"], m["year"], m["authors"], m["venue"], m["is_oa"], pid))
    if res.get("urls") is not None:
        con.execute("UPDATE pile SET pdf_urls = ? WHERE id = ?", (json.dumps(res["urls"]), pid))
    con.execute("UPDATE pile SET status = ?, note = ?, pdf_file = coalesce(?, pdf_file), paper_slug = coalesce(?, paper_slug) "
                "WHERE id = ?", (res["status"], res.get("note"), res.get("pdf_file"), res.get("paper_slug"), pid))
    con.commit()
    return res["status"]


def _merge(con, drop_id: int, keep_id: int) -> None:
    drop = con.execute("SELECT * FROM pile WHERE id = ?", (drop_id,)).fetchone()
    keep = con.execute("SELECT * FROM pile WHERE id = ?", (keep_id,)).fetchone()
    cited = sorted(set(json.loads(keep["cited_by"] or "[]")) | set(json.loads(drop["cited_by"] or "[]")))
    ids = sorted(set(json.loads(keep["ref_ids"] or "[]")) | set(json.loads(drop["ref_ids"] or "[]")))
    with con:
        con.execute("UPDATE pile SET cited_by = ?, ref_ids = ? WHERE id = ?", (json.dumps(cited), json.dumps(ids), keep_id))
        con.execute("DELETE FROM pile WHERE id = ?", (drop_id,))


def add_papers(con, ids: list[int], log=print) -> list[str]:
    """Turn downloaded pile items into papers (they then wait for the extraction step)."""
    slugs = []
    for pid in ids:
        item = con.execute("SELECT * FROM pile WHERE id = ?", (pid,)).fetchone()
        if not item or item["status"] != "downloaded":
            log(f"#{pid}: not downloaded yet, skipped (fetch it first)")
            continue
        cited = json.loads(item["cited_by"] or "[]")
        citing = con.execute("SELECT id FROM papers WHERE slug = ?", (cited[0],)).fetchone() if cited else None
        via = "reference" if item["source"] == "references" else "search"
        try:
            slug = refsmod.add_pdf(con, DATA / item["pdf_file"], item["doi"], item["title"], item["year"], via,
                                   citing["id"] if citing else None, log)
        except Exception as e:                    # one bad PDF shouldn't stop the rest
            log(f"#{pid}: couldn't add {item['title'][:60]}: {e.__class__.__name__}: {str(e)[:120]}")
            continue
        with con:
            con.execute("UPDATE pile SET status = 'added', paper_slug = ? WHERE id = ?", (slug, pid))
        slugs.append(slug)
    return slugs


def set_status(con, ids: list[int], status: str) -> int:
    """Dismiss items, or put dismissed ones back as suggested."""
    assert status in ("dismissed", "suggested")
    with con:
        cur = con.execute(f"UPDATE pile SET status = ? WHERE status IN ('suggested', 'dismissed', 'closed', 'download_failed') "
                          f"AND id IN ({','.join('?' * len(ids))})", (status, *ids))
    return cur.rowcount


def is_priority(row: dict) -> bool:
    """About defects or sensing, and cited by at least two of your papers: the ones most worth getting first."""
    return bool({"defects", "sensing / NDT"} & set(row["rel"].get("topics", []))) and len(row["cited"]) >= 2


def listing(con, status: str = "suggested", source: str | None = None, q: str | None = None, focus: bool = False,
            min_cited: int = 0):
    """Pile rows for the GUI. status: a pile status, 'nofree' (closed or download failed) or 'all'.
    focus: defect or sensing topics only; min_cited: cited by at least that many of your papers."""
    where, params = [], []
    if status == "nofree":
        where.append("status IN ('closed', 'download_failed')")
    elif status != "all":
        where.append("status = ?"); params.append(status)
    if source:
        where.append("source = ?"); params.append(source)
    if q:
        where.append("(title LIKE ? OR match_text LIKE ? OR coalesce(venue, '') LIKE ?)"); params += [f"%{q}%"] * 3
    sql = "SELECT * FROM pile" + (" WHERE " + " AND ".join(where) if where else "") + \
          " ORDER BY json_array_length(coalesce(cited_by, '[]')) DESC, score DESC, coalesce(year, 0) DESC"
    rows = [dict(r) | {"rel": _rel(r), "cited": json.loads(r["cited_by"] or "[]"),
                       "authors_list": json.loads(r["authors"] or "[]"), "urls": json.loads(r["pdf_urls"] or "[]")}
            for r in con.execute(sql, params)]
    if focus:
        rows = [r for r in rows if {"defects", "sensing / NDT"} & set(r["rel"].get("topics", []))]
    if min_cited:
        rows = [r for r in rows if len(r["cited"]) >= min_cited]
    return rows


def counts(con) -> dict:
    c = {r[0]: r[1] for r in con.execute("SELECT status, count(*) FROM pile GROUP BY status")}
    c["nofree"] = c.get("closed", 0) + c.get("download_failed", 0)
    c["all"] = sum(v for k, v in c.items() if k != "nofree")
    return c


# ---------------------------------------------------------------- tidy: merge duplicates, mark papers you have

DOI_OK = re.compile(r"^10\.\d{4,9}/(?!.*(?:https?:|doi\.org/))\S{5,}$")   # not one with a second link glued on
STATUS_RANK = {"added": 6, "downloaded": 5, "download_failed": 4, "suggested": 3, "closed": 2, "dismissed": 1}


def _is_raw(item) -> bool:
    """Still the reference as printed (never matched to a looked-up title)."""
    return item["source"] == "references" and not (item["doi"] and DOI_OK.match(item["doi"]))


TITLE_HEAD = 1500            # a paper's title is printed within the first characters of its first page
TITLE_MIN_WORDS = 8


def _words(s: str) -> list[tuple[str, int, int]]:
    return [(m.group().lower(), m.start(), m.end()) for m in re.finditer(r"[A-Za-z0-9]+", s)]


class RawReferences:
    """The printed references on the list (no usable DOI, not added yet), indexed by the first three words of each
    part, so a PDF's first page is checked against thousands of them quickly with title_in_reference."""

    def __init__(self, con):
        self.index = {}
        for r in con.execute("SELECT * FROM pile WHERE status <> 'added' AND source = 'references'"):
            if not _is_raw(r):
                continue
            for part in re.split(r"\.(?=\s)|[;‘’“”\"«»]", unicodedata.normalize("NFKC", r["title"] or "")):
                toks = [w for w, _, _ in _words(part)]
                if len(toks) >= TITLE_MIN_WORDS:
                    self.index.setdefault(" ".join(toks[:3]), {})[r["id"]] = r

    def find(self, text: str):
        """(pile row, the title as printed in it) for the reference whose title heads this text, or None."""
        head = [w for w, _, _ in _words(unicodedata.normalize("NFKC", text or "")[:TITLE_HEAD])]
        rows = {}
        for i in range(len(head) - 2):
            rows.update(self.index.get(" ".join(head[i:i + 3]), {}))
        best = None
        for r in rows.values():
            t = title_in_reference(r["title"], text)
            # the longest title; between printings of the same one, the tidiest ("Ti-6Al-4V", not "Ti– 6Al–4V")
            key = t and (len(_words(t)), -len(t), t.isascii())
            if t and (best is None or key > best[2]):
                best = (r, t, key)
        return best[:2] if best else None


BOILERPLATE = re.compile(r"(?i)open access|creative commons|licen[cs]e|copyright|all rights reserved|distributed under"
                         r"|downloaded from|terms and conditions|published by"
                         # the other things printed near the top of a first page: affiliations, journal names
                         r"|\buniversit|\binstitut|\bcent(?:re|er)\b|\bjournal\b|\bdepartment|\blaborator|\bschool of"
                         r"|\bcollege\b|\bbundesanstalt|\btransactions\b|\bproceedings\b")


def title_in_reference(ref: str, text: str) -> str | None:
    """The title of a printed reference, if that title is printed at the top of `text` (a PDF's first page).

    A reference is cut into parts at full stops, semicolons and quote marks ("Almeida, P.S.; Williams, S.
    Innovative process model of ... (CMT). In Proceedings ..."). A part counts as the title when its first 8 or more
    words are printed in the same order in the first 1,500 characters of the text, and the run reaches the end of the
    part or a comma (where the journal follows: "..., Comput. Mater. Sci."). Returned as printed in the reference;
    None otherwise. Used where a printed reference has no DOI to match on."""
    ref = unicodedata.normalize("NFKC", ref or "")
    head = [w for w, _, _ in _words(unicodedata.normalize("NFKC", text or "")[:TITLE_HEAD])]
    if len(head) < TITLE_MIN_WORDS:
        return None
    head_sh = {" ".join(head[i:i + 3]) for i in range(len(head) - 2)}
    starts = {}
    for j, w in enumerate(head):
        starts.setdefault(w, []).append(j)
    best = None
    for part in re.split(r"\.(?=\s)|[;‘’“”\"«»]", ref):
        ws = _words(part)
        if len(ws) < TITLE_MIN_WORDS:
            continue
        toks = [w for w, _, _ in ws]
        if " ".join(toks[:3]) not in head_sh:               # quick filter: the part's first words aren't there
            continue
        run = 0
        for j in starts.get(toks[0], ()):
            k = 0
            while k < len(toks) and j + k < len(head) and toks[k] == head[j + k]:
                k += 1
            run = max(run, k)
        if run < TITLE_MIN_WORDS:
            continue
        after = part[ws[run - 1][2]:].lstrip(") ")
        if run < len(toks) and not after.startswith(","):
            continue                                       # the run stops partway through a title
        title = part[ws[0][1]:ws[run - 1][2]]
        if title.count("(") > title.count(")") and part[ws[run - 1][2]:].startswith(")"):
            title += ")"
        if BOILERPLATE.search(title) or title.count(",") >= 3:   # 3+ commas: a list of authors, not a title
            continue
        if best is None or run > best[0]:
            best = (run, title.strip())
    return best[1] if best else None


def _year(item) -> int | None:
    return item["year"] or year_of(item["match_text"] or item["title"] or "")


def same_paper(a, b, sa: set, sb: set) -> bool:
    """Strict check that two pile entries are one paper. sa / sb: their word runs (title, plus printed text)."""
    da, db_ = (a["doi"] or "").lower(), (b["doi"] or "").lower()
    if da and db_:
        if da == db_:
            return True
        if DOI_OK.match(da) and DOI_OK.match(db_) and not (da.startswith(db_) or db_.startswith(da)):
            return False                                   # two different full DOIs: two papers
    ya, yb = _year(a), _year(b)
    if ya and yb and abs(ya - yb) > 1:
        return False
    ta, tb = shingles(a["title"]), shingles(b["title"])
    raw_a, raw_b = _is_raw(a), _is_raw(b)
    if not raw_a and not raw_b:                            # two real titles: near-identical
        small = min(len(ta), len(tb))
        return small >= 4 and len(ta & tb) / len(ta | tb) >= 0.9
    if raw_a and raw_b:                                    # two printings of a reference
        return same_work(sa, sb)
    title, text = (tb, sa) if raw_a else (ta, sb)          # a long title inside a printed reference
    return len(title) >= 6 and contains(text, title)


def _candidates(items: list, sh: list[set]):
    """Pairs that share at least three word runs (an index, so 5,000 entries don't mean 12 million comparisons)."""
    from collections import defaultdict
    index = defaultdict(list)
    for i, s in enumerate(sh):
        for g in s:
            index[g].append(i)
    for i, s in enumerate(sh):
        counts = defaultdict(int)
        for g in s:
            bucket = index[g]
            if len(bucket) > 200:                          # very common phrases ("wire arc additive") say nothing
                continue
            for j in bucket:
                if j > i:
                    counts[j] += 1
        for j, n in counts.items():
            if n >= 3:
                yield i, j


def tidy(con, log=print, dry_run: bool = False) -> dict:
    """Merge duplicate entries on the pile, then mark entries that are already papers as added."""
    items = [dict(r) for r in con.execute("SELECT * FROM pile")]
    sh = [shingles(r["title"]) | shingles(r["match_text"] or "") for r in items]
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    # each group's full DOIs: two groups only join if that wouldn't put two different DOIs in one (a printed
    # reference glued to its neighbours can contain two titles)
    dois = [{items[i]["doi"].lower()} if items[i]["doi"] and DOI_OK.match(items[i]["doi"]) else set()
            for i in range(len(items))]
    for i, j in _candidates(items, sh):
        if same_paper(items[i], items[j], sh[i], sh[j]):
            ri, rj = find(i), find(j)
            if ri != rj and len(dois[ri] | dois[rj]) <= 1:
                parent[ri] = rj
                dois[rj] |= dois[ri]
    groups = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(items[i])
    if dry_run:
        return {"groups": [g for g in groups.values() if len(g) > 1], "have": mark_papers_you_have(con, dry_run=True)}
    merged = 0
    with con:
        for members in groups.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: (STATUS_RANK.get(r["status"], 0), bool(r["doi"] and DOI_OK.match(r["doi"])),
                                        not _is_raw(r), -r["id"]), reverse=True)
            keep, rest = members[0], members[1:]
            cited = sorted({s for m in members for s in json.loads(m["cited_by"] or "[]")})
            ids = sorted({s for m in members for s in json.loads(m["ref_ids"] or "[]")})
            urls = list(dict.fromkeys(u for m in members for u in json.loads(m["pdf_urls"] or "[]")))
            doi = next((m["doi"] for m in members if m["doi"] and DOI_OK.match(m["doi"])), keep["doi"])
            title = keep["title"] if not _is_raw(keep) else next((m["title"] for m in members if not _is_raw(m)), keep["title"])
            status = keep["status"]
            if status in ("suggested", "closed", "download_failed") and any(m["status"] == "dismissed" for m in rest):
                status = "dismissed"                       # you dismissed one copy: the paper stays dismissed
            for m in rest:
                con.execute("DELETE FROM pile WHERE id = ?", (m["id"],))
            con.execute("UPDATE pile SET doi = ?, title = ?, cited_by = ?, ref_ids = ?, pdf_urls = ?, status = ?, "
                        "year = coalesce(year, ?) WHERE id = ?",
                        (doi, title, json.dumps(cited), json.dumps(ids), json.dumps(urls), status,
                         next((m["year"] for m in members if m["year"]), None), keep["id"]))
            merged += len(rest)
    have = mark_papers_you_have(con)
    log(f"Tidied the list: {merged} duplicate entr{'y' if merged == 1 else 'ies'} merged; "
        f"{have} entr{'y' if have == 1 else 'ies'} marked as already in the database")
    return {"merged": merged, "already_papers": have}


def mark_papers_you_have(con, dry_run: bool = False) -> int | list:
    """Pile entries that are papers in the database (by DOI, or by title with the same strict rules) -> added."""
    from collections import defaultdict
    if not dry_run:
        sync_added(con)
    papers = [dict(r) for r in con.execute("SELECT slug, title, lower(doi) doi, year FROM papers")]
    by_doi = {p["doi"]: p for p in papers if p["doi"]}
    psh = [shingles(p["title"]) for p in papers]
    index = defaultdict(list)
    for k, s in enumerate(psh):
        for g in s:
            index[g].append(k)
    found = []
    for r in con.execute("SELECT * FROM pile WHERE status <> 'added'").fetchall():
        hit = by_doi.get((r["doi"] or "").lower()) if r["doi"] else None
        if not hit:
            text, rsh, y = shingles(r["title"]) | shingles(r["match_text"] or ""), shingles(r["title"]), _year(r)
            counts = defaultdict(int)
            for g in text:
                for k in index.get(g, ()):
                    counts[k] += 1
            for k, c in sorted(counts.items(), key=lambda kv: -kv[1]):
                tsh, p = psh[k], papers[k]
                if c < 3 or len(tsh) < 4 or (y and p["year"] and abs(y - p["year"]) > 1):
                    continue
                ok = (len(tsh) >= 6 and contains(text, tsh)) if _is_raw(r) else \
                    (bool(rsh) and len(rsh & tsh) / len(rsh | tsh) >= 0.9)
                if ok:
                    hit = p
                    break
        if hit:
            found.append((dict(r), hit))
    # papers added from a PDF with no usable title (named after the file, e.g. "2010-03-Almeida"): look for a
    # printed reference whose title heads the paper's first page, and give the paper that title
    retitle = {}
    untitled = [p for p in papers if _untitled(p["title"])]
    if untitled:
        from . import TEXT_DIR
        raw = RawReferences(con)
        done = {r["id"] for r, _ in found}
        for p in untitled:
            f = TEXT_DIR / f"{p['slug']}.txt"
            text = f.read_text(errors="replace")[:6000] if f.exists() else ""
            hit = raw.find(re.sub(r"=== PAGE \d+ ===", "", text)) if text else None
            if not hit:
                continue
            retitle[p["slug"]] = hit[1]
            title_sh = shingles(hit[1])                    # every printing of that reference, not only the best one
            for rows in raw.index.values():
                for r in rows.values():
                    if r["id"] not in done and contains(shingles(r["title"]), title_sh):
                        found.append((dict(r), p)); done.add(r["id"])
    if dry_run:
        return found
    with con:
        for r, hit in found:
            con.execute("UPDATE pile SET status = 'added', paper_slug = ? WHERE id = ?", (hit["slug"], r["id"]))
        for slug, title in retitle.items():
            con.execute("UPDATE papers SET title = ? WHERE slug = ?", (title, slug))
    return len(found)


def _untitled(title: str | None) -> bool:
    """A paper title that's really a file name ("2010-03-Almeida", "s11665-020-04767-0", "main")."""
    t = (title or "").strip()
    return len(t.split()) < 3 and (bool(re.search(r"\d|_|-", t)) or len(t) < 12)
