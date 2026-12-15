"""Download free copies of Research adjacent fields items: open-access PDFs, and a text copy of web pages.

Files go to data/adjacent/files/, apart from the paper PDFs, and nothing here touches the paper database's tables.
Where a copy comes from, in order:
  1. a PDF the link points to (directly, or named on its landing page in a citation_pdf_url tag, which Google
     Patents and most journals and repositories have);
  2. for a paper with a DOI (in the link, or found on Crossref by title): OpenAlex's open-access locations, then
     Semantic Scholar's;
  3. for news, web pages, standards and reports with no PDF: the page's readable text, saved as a .txt file.
Paywalled copies are never fetched: only links that hand over a PDF to an ordinary request.
"""

from __future__ import annotations

import datetime
import html as htmlmod
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import DATA, polite
from . import refs as refsmod

FILES = DATA / "adjacent" / "files"
PAGE_KINDS = ("news", "web page", "standard", "report or book")   # a page's own text is worth keeping for these
MAX_TEXT_CHARS = 400_000


def doi_in(url: str | None) -> str | None:
    m = refsmod.DOI_RE.search(urllib.parse.unquote(url or ""))
    return m.group(0).rstrip(".,;)").lower() if m else None


def arxiv_pdf(url: str | None) -> str | None:
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([\w.\-/]+?)(?:v\d+)?(?:\.pdf)?$", url or "")
    return f"https://arxiv.org/pdf/{m.group(1)}" if m else None


def name_for(item: dict) -> str:
    words = re.sub(r"[^a-z0-9]+", "_", (item.get("title") or "item").lower()).strip("_")[:60]
    return f"{item['id']:05d}-{words or 'item'}"


def candidates(item: dict, log=print, state: dict | None = None) -> list[tuple[str, str]]:
    """(where it came from, url) pairs to try for one item, best first."""
    state = state if state is not None else {}
    url, out = item.get("url"), []
    if url:
        if a := arxiv_pdf(url):
            out.append(("arXiv", a))
        out.append(("the link", url))
    doi = doi_in(url)
    if not doi and item.get("kind") == "paper" and item.get("title"):
        doi, _ = refsmod.crossref_lookup(item["title"])
    if doi:
        if not state.get("openalex_out"):
            try:
                out += [("OpenAlex", u) for u in refsmod.pdf_candidates(refsmod.openalex_lookup(doi) or {})]
            except refsmod.BudgetExhausted:
                state["openalex_out"] = True
                log("OpenAlex's free daily budget is used up; going on without it.")
        from .finders import semantic_scholar
        out += [("Semantic Scholar", u) for u in semantic_scholar(doi)]
        if not url or "doi.org" not in url:
            out.append(("the DOI", "https://doi.org/" + doi))
    seen, uniq = set(), []
    for src, u in out:
        if u not in seen:
            seen.add(u); uniq.append((src, u))
    return uniq


def pdf_text(pdf: Path) -> tuple[str, int]:
    """The PDF's text layer (no OCR) and its page count."""
    from pypdf import PdfReader
    try:
        reader = PdfReader(str(pdf))
        pages = [(p.extract_text() or "") for p in reader.pages]
    except Exception:
        return "", 0
    return "\n\n".join(f"[page {i}]\n{t}" for i, t in enumerate(pages, start=1))[:MAX_TEXT_CHARS], len(pages)


def page_text(html: str) -> str:
    """Readable text of a web page: drop scripts, styles, navigation and markup."""
    html = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form)\b.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", html)
    text = htmlmod.unescape(re.sub(r"(?s)<[^>]+>", " ", html))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if len(ln) > 1)[:MAX_TEXT_CHARS]


def get_page(url: str) -> str | None:
    polite.wait(url)
    req = urllib.request.Request(refsmod.clean_url(url), headers={"User-Agent": refsmod.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return None
            return r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
    except Exception:
        return None


def fetch_one(item: dict, log=print, state: dict | None = None) -> dict:
    """Network side for one item: returns {status, file, note, pages}. status: pdf, page, none or failed."""
    FILES.mkdir(parents=True, exist_ok=True)
    base = FILES / name_for(item)
    reasons = []
    for src, u in candidates(item, log, state):
        ok, msg = refsmod.download_pdf(u, base.with_suffix(".pdf"))
        host = urllib.parse.urlparse(u).netloc
        if ok:
            text, pages = pdf_text(base.with_suffix(".pdf"))
            if text.strip():
                base.with_suffix(".txt").write_text(text)
            return {"status": "pdf", "file": str(base.with_suffix(".pdf").relative_to(DATA)), "pages": pages,
                    "note": f"PDF from {host} via {src} ({msg})" + ("" if text.strip() else "; no text layer (a scan)")}
        reasons.append(f"{host}: {msg}")
    if item.get("url") and item.get("kind") in PAGE_KINDS:
        html = get_page(item["url"])
        text = page_text(html) if html else ""
        if len(text) > 300:
            base.with_suffix(".txt").write_text(f"{item.get('title')}\n{item['url']}\n\n{text}")
            return {"status": "page", "file": str(base.with_suffix(".txt").relative_to(DATA)), "pages": None,
                    "note": f"text of the page ({len(text) // 1000 or 1}k characters)"}
        reasons.append("the page had no readable text")
    if not reasons:
        return {"status": "none", "file": None, "pages": None, "note": "no link or DOI to look for a copy"}
    blocked = all(("HTTP 40" in r or "not a PDF" in r or "bot check" in r) for r in reasons)
    return {"status": "none" if blocked else "failed", "file": None, "pages": None,
            "note": ("no free copy: " if blocked else "") + "; ".join(reasons)[:600]}


def pending(con, retry: bool = False) -> list[int]:
    """Items never tried (and, with retry, the ones whose download failed, e.g. the network was down), skipping hidden
    ones. Items with no free copy are only tried again one at a time, from the item."""
    q = "file_status IS NULL" + (" OR file_status = 'failed'" if retry else "")
    return [r[0] for r in con.execute(f"SELECT id FROM adjacent_items WHERE status <> 'hidden' AND ({q}) ORDER BY id")]


def fetch(con, ids: list[int] | None = None, log=print, should_stop=None, progress=None) -> dict:
    """Download copies for the given items (or every item not tried yet)."""
    ids = ids if ids else pending(con)
    stats = {"pdf": 0, "page": 0, "none": 0, "failed": 0}
    if not ids:
        log("Every item has been looked for already."); return stats
    log(f"Looking for free copies of {len(ids)} item(s).")
    state: dict = {}
    for i, iid in enumerate(ids, start=1):
        if should_stop and should_stop():
            log("Stopped."); break
        row = con.execute("SELECT * FROM adjacent_items WHERE id = ?", (iid,)).fetchone()
        if not row:
            continue
        item = dict(row)
        try:
            res = fetch_one(item, log, state)
        except Exception as e:                       # one odd site must not stop the rest
            res = {"status": "failed", "file": None, "pages": None, "note": f"error: {e.__class__.__name__}"}
        with con:
            con.execute("UPDATE adjacent_items SET file = ?, file_status = ?, file_note = ?, file_pages = ?, file_on = ? "
                        "WHERE id = ?", (res["file"], res["status"], res["note"], res["pages"],
                                         datetime.date.today().isoformat(), iid))
        stats[res["status"]] += 1
        log(f"#{iid} {item['title'][:70]}: {res['note']}")
        if progress:
            progress(i, len(ids))
    log(f"Copies: {stats['pdf']} PDF(s), {stats['page']} page text(s), {stats['none']} with no free copy, "
        f"{stats['failed']} failed (try again later).")
    return stats
