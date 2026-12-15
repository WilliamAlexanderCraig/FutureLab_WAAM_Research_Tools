"""More ways to get a paper's PDF, beyond OpenAlex's open-access links.

Automatic, legal, free:
  semantic_scholar  Semantic Scholar's open-access PDF link for a DOI (sometimes a repository copy OpenAlex lacks)
  arxiv             an arXiv preprint with the same title
Most WAAM papers are paywalled, though, and no free copy exists. For those the route is a copy you can get
yourself (university library access, the author, interlibrary loan), then:
  attach            give a pile item your copy (the Upload button on the Suggested page)
  match_inbox       drop PDFs into data/inbox/ (and, if you set INBOX_DIR, e.g. your Downloads folder);
                    each is matched to a pile item by the DOI or title printed on its first pages.
  open_in_browser   free copies a site only gives to browsers (it blocks scripts): open a batch of them as tabs
                    in your own browser; you save each PDF, and match_inbox finds it in Downloads.
  match_zotero      papers you fetched with Zotero (its Find Full Text uses your university access): read
                    Zotero's database (a copy; Zotero itself is never changed) and copy in the PDFs that match.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from pypdf import PdfReader

from . import DATA, polite
from . import refs as refsmod

INBOX = DATA / "inbox"
USER_AGENT = refsmod.USER_AGENT


def _get_text(url: str) -> str | None:
    """GET with the shared file cache (forever: these answers rarely change)."""
    refsmod.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = refsmod.CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".txt")
    if cache.exists():
        return cache.read_text() or None
    polite.wait(url)
    try:
        with urllib.request.urlopen(urllib.request.Request(refsmod.clean_url(url), headers={"User-Agent": USER_AGENT}),
                                    timeout=30) as r:
            text = r.read(5_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        text = "" if e.code == 404 else None      # remember "not there"; retry rate limits and errors later
    except (urllib.error.URLError, TimeoutError):
        text = None
    if text is not None:
        refsmod.write_cache(cache, text)
    return text or None


def _s2_url(doi: str) -> str:
    return f"https://api.semanticscholar.org/graph/v1/paper/DOI:{urllib.parse.quote(doi, safe='/')}?fields=openAccessPdf"


def semantic_scholar_batch(dois: list[str]) -> int:
    """Look up many DOIs in one request (Semantic Scholar allows ~1 request a second, so one-by-one is the
    slow part of a big check). Answers go into the cache under each DOI's single-lookup address, so
    semantic_scholar() then needs no network. Returns how many were looked up."""
    todo = [d for d in dict.fromkeys(dois) if d and not
            (refsmod.CACHE_DIR / (hashlib.sha1(_s2_url(d).encode()).hexdigest() + ".txt")).exists()]
    done = 0
    for i in range(0, len(todo), 400):
        chunk = todo[i:i + 400]
        url = "https://api.semanticscholar.org/graph/v1/paper/batch?fields=openAccessPdf"
        req = urllib.request.Request(url, data=json.dumps({"ids": [f"DOI:{d}" for d in chunk]}).encode(),
                                     headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
        answers = None
        for attempt in range(3):                       # the free tier is shared: "too many requests" is common
            polite.wait(url)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    answers = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    break
                time.sleep(3 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                break
        if answers is None:
            continue                                   # fall back to single lookups for these
        refsmod.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for doi, ans in zip(chunk, answers):
            cache = refsmod.CACHE_DIR / (hashlib.sha1(_s2_url(doi).encode()).hexdigest() + ".txt")
            refsmod.write_cache(cache, json.dumps(ans) if ans else "")
            done += 1
    return done


def semantic_scholar(doi: str) -> list[str]:
    """Semantic Scholar's open-access PDF link, unless it's only the DOI page again."""
    text = _get_text(_s2_url(doi))
    try:
        url = ((json.loads(text) if text else {}).get("openAccessPdf") or {}).get("url") or ""
    except json.JSONDecodeError:
        return []
    return [url] if url and "doi.org/" not in url else []


def arxiv(title: str) -> list[str]:
    """PDF of an arXiv preprint whose title matches (nearly word for word)."""
    from .pile import shingles
    words = re.findall(r"[A-Za-z0-9]+", title or "")
    if len(words) < 5:
        return []
    query = "ti:" + urllib.parse.quote('"' + " ".join(words[:14]) + '"')
    text = _get_text(f"https://export.arxiv.org/api/query?search_query={query}&max_results=3")
    if not text:
        return []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    want = shingles(title)
    try:
        entries = ET.fromstring(text).findall("a:entry", ns)
    except ET.ParseError:
        return []
    for e in entries:
        got = shingles(e.findtext("a:title", "", ns))
        if want and got and len(want & got) / max(len(want), len(got)) >= 0.85:
            for link in e.findall("a:link", ns):
                if link.get("title") == "pdf":
                    return [link.get("href").replace("http://", "https://") + ".pdf"]
    return []


def extra_candidates(doi: str | None, title: str | None) -> list[tuple[str, str]]:
    """(source, url) pairs from the extra free sources."""
    out = []
    if doi:
        out += [("Semantic Scholar", u) for u in semantic_scholar(doi)]
    if title and os.environ.get("PILE_ARXIV") == "1":   # off by default: OpenAlex already lists arXiv copies,
        out += [("arXiv", u) for u in arxiv(title)]      # and arXiv allows one request every 3 seconds
    return out


# ---------------------------------------------------------------- your own copies

def first_pages_text(pdf: Path, pages: int = 3, log=print, ocr: bool = True) -> str:
    """Text of the first pages, for matching a PDF to its paper; read by OCR if it's a scan (and ocr is on)."""
    try:
        reader = PdfReader(str(pdf))
        text = "\n".join((p.extract_text() or "") for p in reader.pages[:pages])
    except Exception:
        return ""
    if len(text.strip()) < 50 and ocr:               # essentially no text layer: a scan
        from . import ocr
        text = "\n".join(ocr.ocr_pages(pdf, [1], log=log).values()) or text
    return text


def is_pdf(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(5) == b"%PDF-"


def attach(con, pile_id: int, pdf: Path, how: str, move: bool = False) -> str:
    """Give a pile item a PDF you got yourself. Returns where it was stored (relative to data/)."""
    from .pile import PILE_DIR
    item = con.execute("SELECT * FROM pile WHERE id = ?", (pile_id,)).fetchone()
    if not item:
        raise ValueError(f"no pile item #{pile_id}")
    if not is_pdf(pdf):
        raise ValueError(f"{pdf.name} isn't a PDF")
    PILE_DIR.mkdir(parents=True, exist_ok=True)
    dest = PILE_DIR / f"{pile_id:05d}-your-copy.pdf"
    (shutil.move if move else shutil.copy2)(str(pdf), dest)
    with con:
        con.execute("UPDATE pile SET status = 'downloaded', pdf_file = ?, note = ? WHERE id = ?",
                    (str(dest.relative_to(DATA)), f"your copy ({how})", pile_id))
    return str(dest.relative_to(DATA))


def _match(con, text: str, raw=None):
    """The pile item a PDF is: by the DOI printed on it, else by its title appearing on the first pages, else by
    the title inside a printed reference (one with no DOI) heading its first page. In that last case the row comes
    back as a dict with "found_title": the title as printed in the reference. raw: a pile.RawReferences, built once
    for many PDFs (built here if not given)."""
    from .pile import RawReferences, contains, shingles
    for doi in dict.fromkeys(d.lower().rstrip(".") for d in refsmod.DOI_RE.findall(text)):
        row = con.execute("SELECT * FROM pile WHERE doi = ?", (doi,)).fetchone()
        if row:
            return row, doi
    sh = shingles(text)
    for row in con.execute("SELECT * FROM pile WHERE status <> 'added' AND (doi IS NOT NULL OR source = 'web search')"):
        if contains(sh, shingles(row["title"])):
            return row, None
    found = refsmod.DOI_RE.search(text)
    hit = (raw if raw is not None else RawReferences(con)).find(text)
    if hit:
        return dict(hit[0]) | {"found_title": hit[1]}, found.group(0).lower().rstrip(".") if found else None
    return None, found.group(0).lower().rstrip(".") if found else None


TEXT_CACHE = DATA / "cache" / "inbox_text.json"


def _cached_first_text(pdf: Path, cache: dict, ocr: bool = True) -> str:
    """first_pages_text, remembered by file path, size and date, so a Downloads folder full of unrelated PDFs is
    read once, not on every check. (Only the matching is redone each time: a later pile item may match.)"""
    st = pdf.stat()
    key = f"{pdf}|{st.st_size}|{int(st.st_mtime)}"
    if key not in cache:
        cache[key] = first_pages_text(pdf, ocr=ocr)[:6000]
    return cache[key]


JUNK_TITLE = re.compile(r"(?i)template|microsoft word|untitled|^doi\b|^\s*\d+\s*$|\.(docx?|tex|pdf)\b|^paper\b|^manuscript\b")


def pdf_title(pdf: Path) -> str | None:
    """The title stored in the PDF, unless it's missing or a leftover ("Author template for journal articles",
    "Microsoft Word - draft3.docx", ...)."""
    try:
        t = (PdfReader(str(pdf)).metadata or {}).get("/Title")
    except Exception:
        return None
    t = str(t).strip() if t else ""
    return t if len(t) > 15 and not JUNK_TITLE.search(t) else None


def known_paper(con, pdf: Path, text: str, doi: str | None) -> str | None:
    """The slug of a paper already in the database that this PDF is: the same DOI, the very same file, or the
    paper's title printed on these first pages."""
    import hashlib
    from . import PDF_DIR
    from .pile import contains, shingles
    if doi:
        row = con.execute("SELECT slug FROM papers WHERE lower(doi) = ?", (doi,)).fetchone()
        if row:
            return row["slug"]
    size = pdf.stat().st_size
    digest = None
    for r in con.execute("SELECT slug, pdf_file FROM papers WHERE pdf_file IS NOT NULL"):
        other = PDF_DIR / r["pdf_file"]
        try:
            if other.stat().st_size != size:
                continue
        except OSError:
            continue
        digest = digest or hashlib.sha1(pdf.read_bytes()).hexdigest()
        if hashlib.sha1(other.read_bytes()).hexdigest() == digest:
            return r["slug"]
    sh = shingles(text)
    for r in con.execute("SELECT slug, title FROM papers"):
        if contains(sh, shingles(r["title"])):
            return r["slug"]
    return None


def inbox_dirs() -> list[tuple[Path, bool]]:
    """(folder, is_yours) pairs. data/inbox is the tool's own: files are moved out of it. INBOX_DIR (e.g. your
    Downloads folder) is only read: matching PDFs are copied, nothing there is moved, deleted or added unasked."""
    from .extract import load_dotenv
    load_dotenv()
    dirs = [(INBOX, True)]
    extra = os.environ.get("INBOX_DIR")
    if extra and Path(extra).expanduser().is_dir():
        dirs.append((Path(extra).expanduser(), False))
    return dirs


def match_inbox(con, add_unmatched: bool = True, log=print) -> dict:
    """Match the PDFs in the inbox folder(s) to pile items. PDFs in data/inbox that match nothing on the pile
    are added as new papers (they're papers you chose to drop in)."""
    INBOX.mkdir(parents=True, exist_ok=True)
    from .pile import RawReferences
    stats = {"matched": 0, "added": 0, "already": 0, "unmatched": 0}
    raw = RawReferences(con)
    try:
        cache = json.loads(TEXT_CACHE.read_text()) if TEXT_CACHE.exists() else {}
    except (OSError, json.JSONDecodeError):
        cache = {}
    for folder, own in inbox_dirs():
        pdfs = sorted(folder.glob("*.pdf")) if own else \
            [p for p in folder.glob("*.pdf") if time.time() - p.stat().st_mtime < 60 * 86400]  # last 60 days
        if not own:
            log(f"Reading {len(pdfs)} PDF(s) from the last 60 days in {folder} (read only)")
        for pdf in pdfs:
            try:
                if not is_pdf(pdf):
                    continue
                text = first_pages_text(pdf) if own else _cached_first_text(pdf, cache)
            except OSError:
                continue                                   # moved or still downloading

            try:
                _inbox_one(con, pdf, own, text, stats, add_unmatched, log, raw)
            except Exception as e:                         # one bad file shouldn't stop the rest
                stats["unmatched"] += 1
                log(f"{pdf.name}: couldn't add ({e.__class__.__name__}: {str(e)[:150]}); left in the inbox")
    if any(not own for _, own in inbox_dirs()):           # only a folder of yours (Downloads) uses the cache
        try:
            live = {k: v for k, v in cache.items() if Path(k.split("|")[0]).exists()}
            TEXT_CACHE.parent.mkdir(parents=True, exist_ok=True)
            refsmod.write_cache(TEXT_CACHE, json.dumps(live))
        except OSError:
            pass
    if zotero_dir():
        z = match_zotero(con, log=log)
        stats["matched"] += z["matched"]
    log(f"Inbox: {stats['matched']} matched to the pile, {stats['added']} added as new papers, "
        f"{stats['already']} already in the database, {stats['unmatched']} unmatched")
    return stats


def _inbox_one(con, pdf: Path, own: bool, text: str, stats: dict, add_unmatched: bool, log, raw=None) -> None:
    """One PDF from an inbox folder: attach it to its paper on the list, recognise it as already in the database,
    or (in the tool's own inbox) add it as a new paper."""
    row, doi = _match(con, text, raw)
    if row and row["status"] == "added":
        stats["already"] += 1
        if own:
            _file_away(pdf, "done")
        return
    if row and row["status"] == "downloaded" and not own:
        return                                         # already has a copy; leave the Downloads folder alone
    if row:
        attach(con, row["id"], pdf, f"inbox: {pdf.name}", move=own)
        _use_found_title(con, row)
        stats["matched"] += 1
        log(f"{pdf.name} -> pile #{row['id']}: {row['title'][:70]}")
        return
    if not own:
        return                                         # unrelated file in Downloads: not ours to touch
    existing = known_paper(con, pdf, text, doi)
    if existing:
        stats["already"] += 1
        log(f"{pdf.name}: already in the database as {existing}")
        _file_away(pdf, "done")
    elif add_unmatched:
        slug = refsmod.add_pdf(con, pdf, doi, pdf_title(pdf) or pdf.stem, None, "manual", None, log)
        _file_away(pdf, "done")
        stats["added"] += 1
        log(f"{pdf.name}: not on the pile, added as a new paper ({slug})")
    else:
        stats["unmatched"] += 1
        log(f"{pdf.name}: no pile item matches")


def _use_found_title(con, row) -> None:
    """A printed reference matched by its title: keep that title as the entry's title (the reference as printed
    stays in match_text), so the paper is added under its title, not "Almeida, P.S.; Williams, S. Innovative..."."""
    if isinstance(row, dict) and row.get("found_title"):
        with con:
            con.execute("UPDATE pile SET title = ?, match_text = coalesce(match_text, title) WHERE id = ?",
                        (row["found_title"], row["id"]))


def _file_away(pdf: Path, sub: str) -> None:
    dest = INBOX / sub
    dest.mkdir(parents=True, exist_ok=True)
    shutil.move(str(pdf), dest / pdf.name)


# ---------------------------------------------------------------- free copies that only open in a browser

BROWSER_BATCH = 20


def browser_candidates(rows: list[dict]) -> list[dict]:
    """The rows (in the order given) whose free copy the site refused to the tool but gives to a browser."""
    return [r for r in rows if r["status"] == "download_failed" and r["urls"]]


IMPORTANT_MIN_CITED = 3      # without a priority: "most important first" opens papers cited by 3+ of your papers
IMPORTANT_MIN_PRIORITY = 30  # with one (priority.py): papers with at least this priority


def important_first(rows: list[dict], min_cited: int = IMPORTANT_MIN_CITED,
                    min_priority: float = IMPORTANT_MIN_PRIORITY) -> list[dict]:
    """The most important rows first. Rows ranked by priority.py: those with at least `min_priority`, highest
    first. Otherwise: those cited by at least `min_cited` of your papers, most cited first, then about defects or
    sensing, then the closest topic match, then the newest."""
    if rows and all("priority" in r for r in rows):
        year = lambda r: int(r["year"]) if str(r.get("year") or "").isdigit() else 0
        return sorted((r for r in rows if r["priority"] >= min_priority),
                      key=lambda r: (-r["priority"], -len(r["cited"]), -year(r)))
    def key(r):
        topical = bool({"defects", "sensing / NDT"} & set((r.get("rel") or {}).get("topics", [])))
        year = int(r["year"]) if str(r.get("year") or "").isdigit() else 0
        return (-(r.get("priority") or 0), -len(r["cited"]), not topical, -(r.get("score") or 0), -year)
    return sorted((r for r in rows if len(r["cited"]) >= min_cited), key=key)


def open_in_browser(con, ids: list[int], opener=None) -> list[tuple[int, str]]:
    """Open each pile item's first free-copy link as a tab in your default browser, and note when.
    Returns (id, url) pairs opened. Only links the open-access indexes listed; nothing is downloaded here."""
    import subprocess
    import sys
    import webbrowser
    if opener is None:
        opener = (lambda u: subprocess.run(["open", u], check=False)) if sys.platform == "darwin" else webbrowser.open_new_tab
    opened = []
    for pid in ids:
        row = con.execute("SELECT pdf_urls FROM pile WHERE id = ?", (pid,)).fetchone()
        urls = json.loads(row["pdf_urls"] or "[]") if row else []
        if not urls or not urls[0].startswith(("http://", "https://")):
            continue
        url = refsmod.clean_url(urls[0])
        opener(url)
        opened.append((pid, url))
        with con:
            con.execute("UPDATE pile SET opened_at = datetime('now') WHERE id = ?", (pid,))
        time.sleep(0.3)                                    # so the browser takes them one at a time
    return opened


DOTENV = DATA.parent / ".env"


def set_env(key: str, value: str | None) -> None:
    """Set (or with None, remove) one KEY=value line in .env, leaving the others alone, and apply it now."""
    lines = DOTENV.read_text().splitlines() if DOTENV.exists() else []
    lines = [l for l in lines if not l.strip().startswith(f"{key}=")]
    if value:
        lines.append(f"{key}={value}")
        os.environ[key] = value
    else:
        os.environ.pop(key, None)
    DOTENV.write_text("\n".join(lines) + "\n")
    try:
        os.chmod(DOTENV, 0o600)
    except OSError:
        pass


def set_inbox_dir(folder: str | None) -> None:
    """Turn checking a folder of yours (e.g. ~/Downloads) on or off: writes INBOX_DIR in .env, and applies it now."""
    set_env("INBOX_DIR", folder)


# ---------------------------------------------------------------- Zotero

DEFAULT_ZOTERO = Path.home() / "Zotero"


def zotero_dir() -> Path | None:
    """Zotero's data folder (the one holding zotero.sqlite and storage/), if checking it is turned on."""
    from .extract import load_dotenv
    load_dotenv()
    d = os.environ.get("ZOTERO_DIR")
    if d and (Path(d).expanduser() / "zotero.sqlite").exists():
        return Path(d).expanduser()
    return None


def set_zotero_dir(folder: str | None) -> None:
    set_env("ZOTERO_DIR", folder)


_FIELD = ("(SELECT v.value FROM itemData d JOIN fields f ON f.fieldID = d.fieldID "
          "JOIN itemDataValues v ON v.valueID = d.valueID WHERE d.itemID = a.parentItemID AND f.fieldName = '{}')")


def _zotero_copy(zdir: Path, tmp: Path):
    """An open connection to a copy of Zotero's database in tmp. Zotero keeps its newest changes in
    zotero.sqlite-wal until it next tidies up, so that file is copied too (or recent additions would be missed)."""
    import sqlite3
    shutil.copy2(zdir / "zotero.sqlite", tmp / "zotero.sqlite")
    if (zdir / "zotero.sqlite-wal").exists():
        shutil.copy2(zdir / "zotero.sqlite-wal", tmp / "zotero.sqlite-wal")
    z = sqlite3.connect(tmp / "zotero.sqlite")     # our copy: SQLite may fold the -wal into it on opening
    z.row_factory = sqlite3.Row
    z.execute("SELECT count(*) FROM items").fetchone()
    return z


def zotero_library(zdir: Path) -> list[dict]:
    """Every item in the Zotero library (not attachments or notes, not in the bin):
    {"key", "title", "doi", "year", "type", "pdfs": [Path, ...]}."""
    import sqlite3
    import tempfile
    field = ("(SELECT v.value FROM itemData d JOIN fields f ON f.fieldID = d.fieldID JOIN itemDataValues v "
             "ON v.valueID = d.valueID WHERE d.itemID = i.itemID AND f.fieldName = '{}')")
    with tempfile.TemporaryDirectory() as tmp:
        z = _zotero_copy(zdir, Path(tmp))
        has_bin = z.execute("SELECT 1 FROM sqlite_master WHERE name = 'deletedItems'").fetchone()
        not_binned = "AND i.itemID NOT IN (SELECT itemID FROM deletedItems)" if has_bin else ""
        items = z.execute(
            f"SELECT i.itemID, i.key, t.typeName type, {field.format('title')} title, {field.format('DOI')} doi, "
            f"{field.format('extra')} extra, {field.format('date')} date FROM items i JOIN itemTypes t "
            f"ON t.itemTypeID = i.itemTypeID WHERE t.typeName NOT IN ('attachment', 'note', 'annotation') "
            f"{not_binned}").fetchall()
        atts = z.execute(
            f"SELECT a.parentItemID, i.key, a.path FROM itemAttachments a JOIN items i ON i.itemID = a.itemID "
            f"WHERE a.contentType = 'application/pdf' AND a.parentItemID IS NOT NULL {not_binned}").fetchall()
        z.close()
    pdfs: dict[int, list[Path]] = {}
    for a in atts:
        path = a["path"] or ""
        pdf = zdir / "storage" / a["key"] / path[len("storage:"):] if path.startswith("storage:") else \
            (Path(path) if path.startswith("/") else None)
        if pdf is not None and pdf.exists():
            pdfs.setdefault(a["parentItemID"], []).append(pdf)
    out = []
    for r in items:
        doi = r["doi"] or ""
        if not doi and r["extra"]:
            m = re.search(r"(?im)^\s*DOI:\s*(10\.\S+)", r["extra"])
            doi = m.group(1) if m else ""
        found = refsmod.DOI_RE.search(doi)
        year = re.search(r"\b(19|20)\d\d\b", r["date"] or "")
        out.append({"key": r["key"], "title": r["title"] or "(untitled)", "type": r["type"],
                    "doi": found.group(0).lower().rstrip(".") if found else None,
                    "year": int(year.group(0)) if year else None, "pdfs": pdfs.get(r["itemID"], [])})
    return out


ZOTERO_STATES = {
    "in_database": "in the database",
    "ready": "copied in, ready to add",
    "pdf_waiting": "has a PDF in Zotero, not copied in yet",
    "no_pdf": "no PDF in Zotero yet",
}


def zotero_status(con) -> dict | None:
    """How the Zotero library compares with the database: each item and where it stands. None if Zotero is off."""
    from .pile import same_work, shingles
    zdir = zotero_dir()
    if not zdir:
        return None
    items = zotero_library(zdir)
    papers = [dict(r) for r in con.execute("SELECT slug, title, lower(doi) doi FROM papers")]
    by_doi = {p["doi"]: p for p in papers if p["doi"]}
    titled = [(p, shingles(p["title"])) for p in papers]
    ready = {r["doi"]: r for r in con.execute(
        "SELECT id, lower(doi) doi, title FROM pile WHERE status = 'downloaded' AND doi IS NOT NULL")}
    counts = {k: 0 for k in ZOTERO_STATES}
    for it in items:
        paper = by_doi.get(it["doi"]) if it["doi"] else None
        if not paper:
            sh = shingles(it["title"])
            paper = next((p for p, psh in titled if same_work(sh, psh)), None)
        if paper:
            it["state"], it["slug"] = "in_database", paper["slug"]
        elif it["doi"] in ready:
            it["state"] = "ready"
        elif it["pdfs"]:
            it["state"] = "pdf_waiting"
        else:
            it["state"] = "no_pdf"
        counts[it["state"]] += 1
    order = list(ZOTERO_STATES)
    items.sort(key=lambda i: (order.index(i["state"]), i["title"].lower()))
    return {"dir": str(zdir), "items": items, "counts": counts, "total": len(items),
            "complete": counts["in_database"] == len(items)}


def zotero_states_by_doi(zstatus: dict | None) -> dict[str, str]:
    """{lower-case DOI: Zotero state} for the items in Zotero's library, from zotero_status(); {} if unavailable."""
    if not zstatus or not zstatus.get("items"):
        return {}
    return {it["doi"].strip().lower(): it["state"] for it in zstatus["items"] if it.get("doi")}


def sync_zotero(con, log=print) -> dict:
    """Bring the database up to date with Zotero: copy in the PDFs that match papers on the list, add those to the
    database, and add Zotero papers that aren't on the list at all as new papers. Zotero itself isn't changed."""
    from .pile import add_papers, same_work, shingles
    stats = {"matched": 0, "added": 0, "new": 0, "no_pdf": 0}
    zdir = zotero_dir()
    if not zdir:
        log("Zotero checking is off: tick 'Check my Zotero library' on Add by hand")
        return stats
    stats["matched"] = match_zotero(con, log=log)["matched"]
    ready = [r["id"] for r in con.execute(
        "SELECT id FROM pile WHERE status = 'downloaded' AND note LIKE 'your copy (Zotero%'")]
    if ready:
        stats["added"] = len(add_papers(con, ready, log=log))
    papers = [dict(r) for r in con.execute("SELECT title, lower(doi) doi FROM papers")]
    dois = {p["doi"] for p in papers if p["doi"]}
    # papers on the list that already have their copy (or were just added): never add them a second time
    dois |= {r[0] for r in con.execute("SELECT lower(doi) FROM pile WHERE status IN ('downloaded', 'added') AND doi IS NOT NULL")}
    titled = [shingles(p["title"]) for p in papers]
    for it in zotero_library(zdir):
        if (it["doi"] and it["doi"] in dois) or any(same_work(shingles(it["title"]), sh) for sh in titled):
            continue
        if not it["pdfs"]:
            stats["no_pdf"] += 1
            continue
        try:
            slug = refsmod.add_pdf(con, it["pdfs"][0], it["doi"], it["title"], it["year"], "zotero", None, log)
        except Exception as e:                     # one bad PDF shouldn't stop the rest
            log(f"Zotero: couldn't add {it['title'][:60]}: {e.__class__.__name__}: {str(e)[:120]}")
            continue
        stats["new"] += 1
        if it["doi"]:
            dois.add(it["doi"])
        titled.append(shingles(it["title"]))
        log(f"Zotero: added {slug} (wasn't on the list)")
    log(f"Zotero: {stats['matched']} PDF(s) matched to the list, {stats['added']} added to the database, "
        f"{stats['new']} more added that weren't on the list, {stats['no_pdf']} have no PDF in Zotero yet")
    return stats


def zotero_pdfs(zdir: Path) -> list[dict]:
    """Every PDF in a Zotero library, with its item's DOI and title: {"pdf": Path, "doi": str|None, "title": str|None}.
    Zotero keeps its database locked while it runs, so this reads a temporary copy; nothing of Zotero's is changed.
    If the database can't be read, falls back to the PDFs in storage/ (matched by their text instead)."""
    import sqlite3
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        try:
            z = _zotero_copy(zdir, Path(tmp))
            deleted = "AND a.itemID NOT IN (SELECT itemID FROM deletedItems)" if z.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'deletedItems'").fetchone() else ""
            rows = z.execute(
                f"SELECT i.key, a.path, a.linkMode, {_FIELD.format('DOI')} doi, {_FIELD.format('title')} title, "
                f"{_FIELD.format('extra')} extra FROM itemAttachments a JOIN items i ON i.itemID = a.itemID "
                f"WHERE a.contentType = 'application/pdf' {deleted}").fetchall()
            z.close()
        except (OSError, sqlite3.DatabaseError):
            return [{"pdf": p, "doi": None, "title": None} for p in sorted((zdir / "storage").glob("*/*.pdf"))]
    out = []
    for r in rows:
        path = r["path"] or ""
        if path.startswith("storage:"):
            pdf = zdir / "storage" / r["key"] / path[len("storage:"):]
        elif path.startswith("/"):                     # a linked file somewhere else on the Mac
            pdf = Path(path)
        else:
            continue
        doi = r["doi"] or ""
        if not doi and r["extra"]:                     # item types without a DOI field keep it in Extra
            m = re.search(r"(?im)^\s*DOI:\s*(10\.\S+)", r["extra"])
            doi = m.group(1) if m else ""
        found = refsmod.DOI_RE.search(doi)
        out.append({"pdf": pdf, "doi": found.group(0).lower().rstrip(".") if found else None, "title": r["title"]})
    return out


def match_zotero(con, log=print) -> dict:
    """Copy in the PDFs from your Zotero library that are papers on the list (by DOI, else by title, else by the
    text on their first pages). Only PDFs are read; Zotero's files and database are left exactly as they were."""
    from .pile import contains, same_work, shingles
    stats = {"matched": 0, "already": 0, "read": 0}
    zdir = zotero_dir()
    if not zdir:
        return stats
    items = zotero_pdfs(zdir)
    open_rows = [dict(r) for r in con.execute(
        "SELECT id, doi, title, source, status FROM pile WHERE status NOT IN ('added', 'downloaded')")]
    by_doi = {r["doi"]: r for r in open_rows if r["doi"]}
    have = {r[0] for r in con.execute("SELECT lower(doi) FROM papers WHERE doi IS NOT NULL")}
    titled = raw = None
    try:
        cache = json.loads(TEXT_CACHE.read_text()) if TEXT_CACHE.exists() else {}
    except (OSError, json.JSONDecodeError):
        cache = {}
    taken = set()
    log(f"Zotero: {len(items)} PDF(s) in {zdir}")
    for it in items:
        pdf, doi = it["pdf"], it["doi"]
        try:
            if not pdf.exists() or not is_pdf(pdf):
                continue
        except OSError:
            continue
        if doi and doi in have:
            stats["already"] += 1
            continue
        row = by_doi.get(doi) if doi else None
        if not row and it["title"]:
            if titled is None:                          # looked-up titles, and references as printed
                titled = [(r, shingles(r["title"]), bool(r["doi"]) or r["source"] == "web search") for r in open_rows]
            zt = shingles(it["title"])
            row = next((r for r, sh, clean in titled if r["id"] not in taken and
                        (same_work(zt, sh) if clean else contains(sh, zt))), None)
        if not row and not doi:                         # nothing to go on but the PDF itself
            stats["read"] += 1
            if raw is None:
                from .pile import RawReferences
                raw = RawReferences(con)
            found, _ = _match(con, _cached_first_text(pdf, cache, ocr=False), raw)
            row = dict(found) if found and found["status"] not in ("added", "downloaded") else None
        if row and row["id"] not in taken:
            attach(con, row["id"], pdf, f"Zotero: {pdf.name}", move=False)
            _use_found_title(con, row)
            taken.add(row["id"])
            stats["matched"] += 1
            log(f"Zotero: {pdf.name} -> pile #{row['id']}: {row['title'][:70]}")
    if stats["read"]:
        try:
            TEXT_CACHE.parent.mkdir(parents=True, exist_ok=True)
            refsmod.write_cache(TEXT_CACHE, json.dumps(cache))
        except OSError:
            pass
    log(f"Zotero: {stats['matched']} matched to the list, {stats['already']} already in the database")
    return stats


DOI_OK = re.compile(r"10\.\d{4,9}/[^\s]+")


def publisher_url(doi: str | None) -> str | None:
    """The paper's publisher page: through your library's proxy if LIBRARY_PROXY is set, else doi.org. None for a
    missing or garbled DOI (e.g. one with a second link stuck to it)."""
    from .extract import load_dotenv
    doi = (doi or "").strip()
    if not DOI_OK.fullmatch(doi) or "http" in doi.lower():
        return None
    load_dotenv()
    url = "https://doi.org/" + urllib.parse.quote(doi, safe="/:;()-._<>")
    proxy = os.environ.get("LIBRARY_PROXY")
    return proxy + urllib.parse.quote(url, safe=":/") if proxy else url


def open_publisher_pages(con, ids: list[int], opener=None) -> list[tuple[int, str]]:
    """Open each pile item's publisher page as a tab in your default browser, and note when. Returns (id, url) pairs
    opened. Nothing is downloaded here: on the university network or VPN the page usually offers the PDF."""
    import subprocess
    import sys
    import webbrowser
    if opener is None:
        opener = (lambda u: subprocess.run(["open", u], check=False)) if sys.platform == "darwin" else webbrowser.open_new_tab
    opened = []
    for pid in ids:
        row = con.execute("SELECT doi FROM pile WHERE id = ?", (pid,)).fetchone()
        url = publisher_url(row["doi"]) if row else None
        if not url:
            continue
        opener(url)
        opened.append((pid, url))
        with con:
            con.execute("UPDATE pile SET publisher_opened_at = datetime('now') WHERE id = ?", (pid,))
        time.sleep(0.3)
    return opened


def links(item: dict) -> list[tuple[str, str]]:
    """Where to look for a paper by hand: Google Scholar (author copies, repositories), the publisher, your library."""
    from .extract import load_dotenv
    load_dotenv()
    title = item.get("title") or ""
    out = [("Google Scholar", "https://scholar.google.com/scholar?q=" + urllib.parse.quote(
        f'"{title}"' if item.get("doi") or item.get("source") == "web search" else title[:250]))]
    proxy = os.environ.get("LIBRARY_PROXY")
    if item.get("doi") and proxy:
        out.append(("Library", proxy + urllib.parse.quote("https://doi.org/" + item["doi"], safe=":/")))
    return out
