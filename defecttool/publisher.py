"""Publisher and repository APIs: PDFs of papers your university subscribes to, fetched the way publishers allow
for text and data mining, plus repository copies CORE knows about. Each needs a free key of your own in .env:

  ELSEVIER_API_KEY    dev.elsevier.com (My API Key). The Article Retrieval API returns the PDF of any Elsevier paper
                      your university subscribes to, when asked from the university network (campus or VPN).
                      Off campus, ask the library for an institutional token: ELSEVIER_INSTTOKEN.
  WILEY_TDM_TOKEN     Wiley's text-and-data-mining token (accept Wiley's TDM licence with your ORCID). PDFs of
                      Wiley papers your university subscribes to.
  CORE_API_KEY        core.ac.uk/services/api (free). Finds repository copies (accepted manuscripts, theses) of any
                      paper. Copies on the original repository are downloaded; CORE's own copies sit behind a bot
                      check, so those are added as free-copy links for the browser batch on Add by hand.

Springer Nature isn't here: its subscription API gives XML only (no page numbers for the quote check) and costs
extra; its open-access papers already come through the free-copy step or Zotero.

Only papers with a DOI are tried, each at most once unless you ask again; a PDF that's just a first-page preview
(what Elsevier sends when there's no access) is thrown away.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from . import DATA, parallel, polite
from . import refs as refsmod

KEYS = {"elsevier": "ELSEVIER_API_KEY", "wiley": "WILEY_TDM_TOKEN", "core": "CORE_API_KEY"}
NAMES = {"elsevier": "Elsevier", "wiley": "Wiley", "core": "CORE"}
WORKERS = 4


def _env(name: str) -> str:
    from .extract import load_dotenv
    load_dotenv()
    return os.environ.get(name, "").strip()


def available() -> dict[str, bool]:
    return {k: bool(_env(v)) for k, v in KEYS.items()}


def routes(doi: str | None, have: dict | None = None) -> list[str]:
    """Which APIs could have this paper (and have a key)."""
    have = available() if have is None else have
    if not doi:
        return []
    out = []
    if have["elsevier"] and doi.startswith("10.1016/"):
        out.append("elsevier")
    if have["wiley"] and doi.split("/")[0] in ("10.1002", "10.1111"):
        out.append("wiley")
    if have["core"]:
        out.append("core")
    return out


def untried(doi: str | None, tried: str | None, have: dict | None = None) -> list[str]:
    """The routes for this paper that haven't been tried yet (each API is tried once per paper)."""
    done = set((tried or "").split(","))
    return [r for r in routes(doi, have) if r not in done]


def _pages(path) -> int:
    from pypdf import PdfReader
    try:
        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


def elsevier(doi: str, dest) -> tuple[bool, str]:
    headers = {"X-ELS-APIKey": _env("ELSEVIER_API_KEY")}
    if _env("ELSEVIER_INSTTOKEN"):
        headers["X-ELS-Insttoken"] = _env("ELSEVIER_INSTTOKEN")
    url = "https://api.elsevier.com/content/article/doi/" + urllib.parse.quote(doi, safe="/()-._;:")
    ok, msg = refsmod.download_pdf(url, dest, follow=False, headers=headers)
    if not ok:
        return False, {"HTTP 401": "key not accepted", "HTTP 403": "no access (on campus or VPN?)",
                       "HTTP 404": "not found"}.get(msg, msg)
    if _pages(dest) <= 1:                  # no subscription: Elsevier sends just the first page
        dest.unlink(missing_ok=True)
        return False, "only a first-page preview (no access: on campus or VPN?)"
    return True, msg


def wiley(doi: str, dest) -> tuple[bool, str]:
    url = "https://api.wiley.com/onlinelibrary/tdm/v1/articles/" + urllib.parse.quote(doi, safe="")
    ok, msg = refsmod.download_pdf(url, dest, follow=False, headers={"Wiley-TDM-Client-Token": _env("WILEY_TDM_TOKEN")})
    if not ok:
        return False, {"HTTP 400": "token missing",          # 403 also means the token works but this paper isn't covered
                       "HTTP 403": "no access to this paper (a journal your university doesn't subscribe to, or off campus)",
                       "HTTP 404": "no access (on campus or VPN?)"}.get(msg, msg)
    return True, msg


def core_links(doi: str) -> list[str]:
    """Download links CORE has for a DOI (repository copies)."""
    import time
    q = urllib.parse.urlencode({"q": f'doi:"{doi}"', "limit": 5})
    url = f"https://api.core.ac.uk/v3/search/works?{q}"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + _env("CORE_API_KEY"),
                                               "User-Agent": refsmod.USER_AGENT})
    for attempt in range(3):
        polite.wait(url)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read(5_000_000))
            break
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:      # over CORE's rate limit: wait for the window to reset
                time.sleep(30)
                continue
            if e.code >= 500 or e.code == 429:
                raise parallel.NetworkDown(f"CORE answered HTTP {e.code}")
            return []
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise parallel.NetworkDown(f"couldn't reach CORE ({getattr(e, 'reason', e)})")
        except ValueError:
            return []
    links = []
    for w in data.get("results") or []:
        if (w.get("doi") or "").lower() != doi:
            continue
        for u in [w.get("downloadUrl")] + list(w.get("sourceFulltextUrls") or []):
            if u and u.startswith("http") and u not in links:
                links.append(u)
    return links


def _is_core_host(u: str) -> bool:
    return urllib.parse.urlparse(u).netloc.lower().endswith("core.ac.uk")


def core(doi: str, dest) -> tuple[bool, str] | tuple[bool, str, list[str]]:
    """Download a repository copy CORE knows about. CORE's own copies (core.ac.uk/download/...) sit behind a bot
    check, so those aren't fetched: they're returned as links for you to open in your browser."""
    links = core_links(doi)
    if not links:
        return False, "no repository copy"
    reasons = []
    for u in [u for u in links if not _is_core_host(u)][:3]:
        ok, msg = refsmod.download_pdf(u, dest)
        if ok:
            return True, f"{msg} from {urllib.parse.urlparse(u).netloc}"
        reasons.append(f"{urllib.parse.urlparse(u).netloc}: {msg}")
    return False, "; ".join(reasons + ["CORE has a copy that opens in a browser"]), links


ELSEVIER_PROBE = "10.1016/j.rineng.2021.100330"   # an open-access Elsevier article: any entitled requester gets it


def elsevier_access() -> tuple[bool, str]:
    """Can this key fetch full text from here? Elsevier refuses full text (even open-access articles) unless the
    request comes from a subscribing university's network or carries its institutional token."""
    headers = {"X-ELS-APIKey": _env("ELSEVIER_API_KEY"), "Accept": "application/json", "User-Agent": refsmod.USER_AGENT}
    if _env("ELSEVIER_INSTTOKEN"):
        headers["X-ELS-Insttoken"] = _env("ELSEVIER_INSTTOKEN")
    url = f"https://api.elsevier.com/content/article/doi/{ELSEVIER_PROBE}?view=META"
    polite.wait(url)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30):
            return True, "full-text access"
    except urllib.error.HTTPError as e:
        body = e.read(2000).decode("utf-8", "replace")
        if e.code == 401 or "APIKEY_INVALID" in body or "INVALID_INPUT" in body:
            return False, "Elsevier didn't accept the API key (check ELSEVIER_API_KEY in .env)"
        if "AUTHENTICATION_ERROR" in body or e.code == 403:
            return False, ("the key works, but Elsevier doesn't see university access from here: connect to the "
                           "university network or VPN, or ask the library for an institutional token (ELSEVIER_INSTTOKEN)")
        return False, f"Elsevier answered HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, f"couldn't reach Elsevier ({getattr(e, 'reason', e)})"


FETCHERS = {"elsevier": elsevier, "wiley": wiley, "core": core}
NO_ACCESS = re.compile(r"no access|preview")


def _try(item: dict, have: dict) -> dict:
    """Network side for one paper: try each route in turn. Touches no database."""
    from .pile import PILE_DIR
    dest = PILE_DIR / f"{item['id']:05d}-api.pdf"
    tried, urls, concluded = [], [], []
    for name in untried(item["doi"], item.get("api_tried"), have):
        ok, msg, *extra = FETCHERS[name](item["doi"], dest)
        if ok:
            return {"ok": True, "pdf_file": str(dest.relative_to(DATA)), "note": f"via the {NAMES[name]} API ({msg})",
                    "concluded": concluded + [name]}
        tried.append(f"{NAMES[name]}: {msg}")
        urls += extra[0] if extra else []
        if not NO_ACCESS.search(msg):     # "no access" may change on another network: try it again then
            concluded.append(name)
    return {"ok": False, "note": "; ".join(tried) or "no API with a key covers it", "urls": urls, "concluded": concluded}


def fetch(con, ids: list[int], log=print, progress=None, should_stop=None, only: list[str] | None = None) -> dict:
    """Try the publisher and repository APIs for these pile items (parallel network, one database writer).
    only: just these APIs (e.g. ["wiley"])."""
    have = {k: v and (not only or k in only) for k, v in available().items()}
    if not any(have.values()):
        log("No API keys set: add ELSEVIER_API_KEY, WILEY_TDM_TOKEN or CORE_API_KEY to .env (see README)")
        return {"downloaded": 0, "failed": 0}
    if have["elsevier"]:
        ok, why = elsevier_access()
        if not ok:             # don't mark a thousand papers "tried" for an access problem that a VPN fixes
            log(f"Elsevier skipped: {why}")
            have["elsevier"] = False
    if not any(have.values()):
        log("Nothing to try: no API is usable right now")
        return {"downloaded": 0, "failed": 0, "stopped": 0}
    log("Using: " + ", ".join(NAMES[k] for k, v in have.items() if v))
    rows = [dict(r) for r in con.execute(
        f"SELECT id, doi, title, api_tried FROM pile WHERE status IN ('closed', 'download_failed', 'suggested') AND doi IS NOT NULL "
        f"AND id IN ({','.join('?' * len(ids))})", ids)] if ids else []
    order = {pid: i for i, pid in enumerate(ids)}           # keep the order given (highest priority first)
    rows.sort(key=lambda r: order.get(r["id"], len(order)))
    todo = [r for r in rows if untried(r["doi"], r["api_tried"], have)]
    stats = {"downloaded": 0, "failed": 0, "found": 0, "stopped": 0, "not tried": 0}
    log(f"Trying {len(todo)} paper(s)")
    done = 0

    def save(r, res):
        nonlocal done
        done += 1
        tag = f"[{done}/{len(todo)}] #{r['id']} {r['doi']}"
        if isinstance(res, Exception):            # timed out, offline, or a bug: nothing saved, tried again next run
            stats["not tried"] += 1
            log(f"{tag}: not tried ({res.__class__.__name__}: {res})")
            return
        with con:
            # read the row again: another job may have got this paper meanwhile; never undo its result
            now = con.execute("SELECT status, api_tried FROM pile WHERE id = ?", (r["id"],)).fetchone()
            done_routes = ",".join(sorted(set(filter(None, (now["api_tried"] or "").split(",")))
                                          | set(res.get("concluded", []))))
            con.execute("UPDATE pile SET api_tried = ? WHERE id = ?", (done_routes, r["id"]))
            if now["status"] in ("downloaded", "added"):
                res = {"ok": False, "note": "already got meanwhile"}
            elif res["ok"]:
                con.execute("UPDATE pile SET status = 'downloaded', pdf_file = ?, note = ?, api_at = datetime('now') "
                            "WHERE id = ?", (res["pdf_file"], res["note"], r["id"]))
            elif res.get("urls"):      # a free copy that opens in a browser: on to the browser batch
                old = json.loads(con.execute("SELECT pdf_urls FROM pile WHERE id = ?", (r["id"],)).fetchone()[0] or "[]")
                con.execute("UPDATE pile SET pdf_urls = ?, status = 'download_failed', note = ?, api_at = datetime('now') "
                            "WHERE id = ?", (json.dumps(old + [u for u in res["urls"] if u not in old]),
                                             res["note"], r["id"]))
                stats["found"] += 1
            else:
                con.execute("UPDATE pile SET api_at = datetime('now') WHERE id = ?", (r["id"],))
        stats["downloaded" if res["ok"] else "failed"] += 1
        log(f"{tag}: " + ("downloaded " if res["ok"] else "") + res["note"])
        if progress:
            progress(done, len(todo))

    run = parallel.run(todo, lambda r: _try(r, have), save, workers=max(1, min(WORKERS, len(todo))), log=log,
                       should_stop=should_stop, is_negative=lambda res: not res["ok"] and not res.get("urls"))
    stats["stopped"] = run["stopped"]
    if run["stopped"]:
        log(f"Stopped: {run['stopped']} paper(s) not tried (they will be next time)")
    log(f"Publisher APIs: {stats['downloaded']} downloaded; {stats['found']} more have a free copy that opens in "
        f"a browser (see 'Free copies that only open in a browser' on Add by hand); "
        f"{stats['failed'] - stats['found']} not available")
    return stats
