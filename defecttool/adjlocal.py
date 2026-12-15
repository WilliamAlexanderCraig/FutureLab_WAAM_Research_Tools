"""The research agent with a local LLM (LM Studio) instead of Claude.

A local model can't search the web, so the tool does the searching and the model does the reading:
1. The model turns the topic into a few search queries (for papers, and for the web).
2. The tool runs them: OpenAlex for papers (title, venue, year, abstract) and a web search for everything else
   (patents, standards, news, company pages): the Brave Search API when BRAVE_API_KEY is in .env, otherwise
   DuckDuckGo's plain results page (which often turns automated searches away).
3. The model gets the results as a numbered list and picks the most useful ones, writing each up the way a Claude
   lookup does. Its schema only allows the numbers on the list, so every item's link is one a search returned.

The model costs nothing; Brave's queries count against its monthly credit (counted in data/adjacent/brave_usage.json).
Like every adjacent-field lookup, the items go only to the Adjacent fields tab.
"""

from __future__ import annotations

import contextlib
import datetime
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import DATA, localllm, polite
from . import extract as ex
from . import refs as refsmod

DDG_URL = "https://html.duckduckgo.com/html/"
DDG_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
polite.INTERVALS.setdefault("html.duckduckgo.com", 4.0)     # gently: it's a results page for people, not an API
PER_QUERY = 8
MAX_SOURCES = 30
SNIPPET = 500
SITE_HINT = {"Patents": "site:patents.google.com"}
DDG_PAUSE = 3600            # after DuckDuckGo turns us away, leave it alone this long (seconds)
_ddg_blocked_until = 0.0
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
polite.INTERVALS.setdefault("api.search.brave.com", 1.1)   # the lowest plan allowed one a second
BRAVE_USAGE = DATA / "adjacent" / "brave_usage.json"
_brave_blocked_until = 0.0


def is_local(model: str | None) -> bool:
    return bool(model) and not model.startswith("claude-")


def label(model: str) -> str:
    return f"{model.split('/')[-1]} (local)"


def on_disk() -> list[dict]:
    try:
        return localllm.models_on_disk()
    except Exception:                                     # LM Studio's command-line tool missing or broken
        return []


# ---------------------------------------------------------------- searching

def openalex(query: str, n: int = PER_QUERY) -> list[dict]:
    params = {"search": query, "per-page": n, "select": "id,doi,title,publication_year,primary_location,abstract_inverted_index,type"}
    data = refsmod._get_json("https://api.openalex.org/works?" + urllib.parse.urlencode(params), max_age=7 * 86400) or {}
    out = []
    for w in data.get("results") or []:
        doi = (w.get("doi") or "").replace("https://doi.org/", "")
        loc = w.get("primary_location") or {}
        url = f"https://doi.org/{doi}" if doi else (loc.get("landing_page_url") or w.get("id"))
        if not w.get("title") or not url:
            continue
        out.append({"url": url, "title": w["title"], "page_age": str(w.get("publication_year") or "") or None,
                    "venue": (loc.get("source") or {}).get("display_name") or "",
                    "text": refsmod.abstract_of(w)[:SNIPPET], "via": "OpenAlex"})
    return out


_HREF = re.compile(r'^[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_SNIPPET = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


def _real_url(href: str) -> str:
    """DuckDuckGo sometimes links through its own redirect (/l/?uddg=<the real link>)."""
    href = html.unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
    return q["uddg"][0] if "uddg" in q else href


def parse_ddg(page: str, n: int = PER_QUERY) -> list[dict]:
    out = []
    for block in page.split('class="result__a"')[1:]:      # one block per result, from its title link on
        m = _HREF.match(block)
        if not m:
            continue
        href, title = m.groups()
        sn = _SNIPPET.search(block)
        snippet = sn.group(1) if sn else ""
        url = _real_url(href)
        if not url.startswith("http") or "duckduckgo.com" in url:
            continue                                      # adverts and DuckDuckGo's own links
        out.append({"url": url, "title": _clean(title), "page_age": None, "venue": urllib.parse.urlsplit(url).netloc,
                    "text": _clean(snippet)[:SNIPPET], "via": "DuckDuckGo"})
        if len(out) >= n:
            break
    return out


def duckduckgo(query: str, n: int = PER_QUERY, log=print) -> list[dict]:
    """Results from DuckDuckGo's plain page. If it answers with its check for automated use, that's respected: no
    more DuckDuckGo requests for an hour, and the lookups use OpenAlex alone meanwhile."""
    global _ddg_blocked_until
    if time.time() < _ddg_blocked_until:
        return []
    url = DDG_URL + "?" + urllib.parse.urlencode({"q": query})
    polite.wait(url)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": DDG_AGENT, "Accept-Language": "en"})
        with urllib.request.urlopen(req, timeout=30) as r:
            page = r.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError) as e:
        log(f"DuckDuckGo didn't answer for “{query}” ({getattr(e, 'reason', e)})."); return []
    got = parse_ddg(page, n)
    if not got and ("anomaly" in page.lower() or "captcha" in page.lower()):
        _ddg_blocked_until = time.time() + DDG_PAUSE
        log("DuckDuckGo turned the search away as automated use; leaving it alone for an hour (papers from OpenAlex only).")
    return got


def brave_key() -> str | None:
    ex.load_dotenv()
    return os.environ.get("BRAVE_API_KEY") or None


def web_source() -> str:
    return "Brave" if brave_key() else "DuckDuckGo"


def brave_usage() -> dict:
    """Brave queries sent, by month ("2026-12": 41)."""
    try:
        return json.loads(BRAVE_USAGE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def brave_this_month() -> int:
    return brave_usage().get(datetime.date.today().strftime("%Y-%m"), 0)


def _count_brave() -> None:
    u = brave_usage()
    month = datetime.date.today().strftime("%Y-%m")
    u[month] = u.get(month, 0) + 1
    BRAVE_USAGE.parent.mkdir(parents=True, exist_ok=True)
    BRAVE_USAGE.write_text(json.dumps(u, indent=1))


def brave(query: str, n: int = PER_QUERY, log=print) -> list[dict]:
    """Results from the Brave Search API. A rejected key or a used-up quota pauses Brave (for the hour, or until
    the reset time Brave gives) and the lookups go on with OpenAlex alone."""
    global _brave_blocked_until
    key = brave_key()
    if not key or time.time() < _brave_blocked_until:
        return []
    url = BRAVE_URL + "?" + urllib.parse.urlencode({"q": query, "count": n})
    polite.wait(url)
    req = urllib.request.Request(url, headers={"X-Subscription-Token": key, "Accept": "application/json",
                                               "User-Agent": refsmod.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            _brave_blocked_until = time.time() + DDG_PAUSE
            log("Brave rejected the API key (BRAVE_API_KEY in .env); web results skipped for an hour.")
        elif e.code == 429:
            reset = (e.headers.get("X-RateLimit-Reset") or "").split(",")[-1].strip()
            wait = int(reset) if reset.isdigit() else 60
            _brave_blocked_until = time.time() + min(max(wait, 1), 86400)
            log(f"Brave says the limit is reached (per second or for the month); web results paused for {wait} s.")
        else:
            log(f"Brave answered HTTP {e.code} for “{query}”.")
        return []
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        log(f"Brave didn't answer for “{query}” ({getattr(e, 'reason', e)})."); return []
    _count_brave()
    out = []
    for r in ((data.get("web") or {}).get("results") or [])[:n]:
        if not r.get("url", "").startswith("http"):
            continue
        out.append({"url": r["url"], "title": _clean(r.get("title")), "page_age": (r.get("page_age") or "")[:10] or None,
                    "venue": (r.get("profile") or {}).get("name") or urllib.parse.urlsplit(r["url"]).netloc,
                    "text": _clean(r.get("description"))[:SNIPPET], "via": "Brave"})
    return out


def web(query: str, log=print) -> list[dict]:
    """The web search: Brave when there's a key, otherwise DuckDuckGo."""
    return brave(query, log=log) if brave_key() else duckduckgo(query, log=log)


# ---------------------------------------------------------------- the model's two steps

def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _strings(lo: int, hi: int, maxlen: int = 120) -> dict:
    return {"type": "array", "minItems": lo, "maxItems": hi, "items": {"type": "string", "minLength": 3, "maxLength": maxlen}}


QUERY_SYSTEM = """You write search queries for a research project on DETECTING defects in wire-arc additive manufacturing
(WAAM). It looks for ideas in a field next to WAAM: {field} ({help}). Given a topic, write:
- `paper_queries`: 2 or 3 short keyword queries for a scholarly search engine (no quotes or operators, 3 to 8 words);
- `web_queries`: 2 or 3 queries for a general web search that would find {kinds} on the topic.
Make each query different (other words, a narrower or wider angle) and keep them on the topic."""


def queries(topic: str, field: str, kind: str, model: str, field_help: str, log=print) -> dict | None:
    kinds = "patents, standards, news, reports or company pages" if kind == "any" else f"{kind}s"
    system = QUERY_SYSTEM.format(field=field, help=field_help, kinds=kinds)
    schema = _obj({"paper_queries": _strings(2, 3), "web_queries": _strings(2, 3)})
    return _ask(system, f"Topic: {topic}", schema, model, log)


PICK_SYSTEM = """You pick material for a research project on DETECTING defects in wire-arc additive manufacturing (WAAM): which
defects occur (porosity, cracking, lack of fusion, residual stress, distortion, ...), what causes them, and how sensors
and inspection methods find them, during or after the build. The project looks for ideas in a field next to WAAM:
{field} ({help}).

You get a topic and a numbered list of search results (title, link, where it is from, year, and some of its text).
Pick up to {n} results that are most useful for the topic and the project; fewer is fine, and pick none if none fits.
Prefer primary sources (the paper, the patent, the standard, the original news story) over pages that list others.
{kind_rule}For each pick give `source_number` (its number on the list), `title`, `kind` (one of {kinds}), `year` (0 if
not shown), `source` (journal, publisher, patent office, standards body or outlet; "" if not shown), `summary` (two
or three sentences on what it says, from its text), `relevance` (one or two sentences on why it matters for
detecting defects in WAAM or how it could carry over), and short lists of the `methods` (sensing or inspection),
`defects`, `materials` and `processes` it mentions, each empty if none. Use only what the list says about each result."""


def pick(topic: str, field: str, kind: str, n: int, sources: list[dict], model: str, kinds: list[str], field_help: str,
         exclude: list[str] | None = None, log=print) -> list[dict] | None:
    listing = "\n\n".join(f"{i}. {s['title']}\n   {s['url']}\n   {s.get('venue') or s['via']}"
                          + (f", {s['page_age']}" if s.get("page_age") else "") + (f"\n   {s['text']}" if s.get("text") else "")
                          for i, s in enumerate(sources, start=1))
    skip = ("\n\nAlready in the project's list (don't pick these again):\n" + "\n".join(f"- {t}" for t in exclude[:30])) if exclude else ""
    kind_rule = "" if kind == "any" else f"Only pick {kind}s. "
    system = PICK_SYSTEM.format(field=field, help=field_help, n=n, kind_rule=kind_rule, kinds=", ".join(kinds))
    item = _obj({"source_number": {"type": "integer", "enum": list(range(1, len(sources) + 1))},
                 "title": {"type": "string", "maxLength": 300}, "kind": {"type": "string", "enum": kinds},
                 "year": {"type": "integer"}, "source": {"type": "string", "maxLength": 120},
                 "summary": {"type": "string", "maxLength": 600}, "relevance": {"type": "string", "maxLength": 400},
                 **{k: {"type": "array", "maxItems": 6, "items": {"type": "string", "maxLength": 60}}
                    for k in ("methods", "defects", "materials", "processes")}})
    schema = _obj({"items": {"type": "array", "maxItems": n, "items": item}})
    got = _ask(system, f"Topic: {topic}\n\nSearch results:\n\n{listing}{skip}", schema, model, log)
    if got is None:
        return None
    seen, out = set(), []
    for it in got.get("items") or []:                      # one item per result
        if it.get("source_number") not in seen:
            seen.add(it.get("source_number")); out.append(it)
    return out


def _ask(system: str, user: str, schema: dict, model: str, log) -> dict | None:
    try:
        text, _ = localllm.complete(model, system, user, schema)
        return json.loads(text)
    except localllm.OutputLimit:
        log("The local model's reply ran into the output limit (it was probably repeating itself).")
    except RuntimeError as e:
        log(f"The local model failed: {e}")
    except json.JSONDecodeError:
        log("The local model's reply wasn't valid JSON.")
    return None


# ---------------------------------------------------------------- one lookup

def research(topic: str, field: str, kind: str, n: int, model: str, kinds: list[str], field_help: str,
             known_urls: set[str], norm_url, log=print, exclude: list[str] | None = None):
    """Returns (write-up, sources, items, searches). `items` follow the Claude lookup's structure, with
    `source_number` pointing into `sources`; None if the model failed."""
    q = queries(topic, field, kind, model, field_help, log)
    if q is None:
        return "", [], None, 0
    paper_q = [] if field in ("Patents", "News and industry") or kind in ("patent", "standard", "news") else q["paper_queries"]
    web_q = [] if kind == "paper" else [f"{w} {SITE_HINT[field]}" if field in SITE_HINT else w for w in q["web_queries"]]
    found, searches = [], 0
    for query in paper_q:
        try:
            found += openalex(query)
        except refsmod.BudgetExhausted as e:
            log(str(e)); break
        searches += 1
    for query in web_q:
        found += web(query, log=log)
        searches += 1
    sources, seen, old = [], set(), {t.lower() for t in exclude or []}
    for s in found:
        key = norm_url(s["url"])
        if key in seen or key in known_urls or s["title"].lower() in old:
            continue
        seen.add(key); sources.append(s)
    sources = sources[:MAX_SOURCES]
    log(f"Searched {searches} time(s) ({len(paper_q)} OpenAlex, {len(web_q)} {web_source()}); {len(sources)} new result(s).")
    writeup = ("Local search by " + model + ".\nPaper queries: " + "; ".join(paper_q or ["(none)"])
               + f"\nWeb queries ({web_source()}): " + "; ".join(web_q or ["(none)"]))
    if not sources:
        return writeup, [], [], searches
    items = pick(topic, field, kind, n, sources, model, kinds, field_help, exclude, log)
    if items is not None:
        writeup += f"\nPicked {len(items)} of {len(sources)} result(s)."
    shaped = [{"url": s["url"], "title": s["title"], "page_age": s.get("page_age"),
               "cited": [s["text"]] if s.get("text") else []} for s in sources]
    return writeup, shaped, items, searches


# ---------------------------------------------------------------- the model being loaded

def parallel_slots(model: str) -> int | None:
    """How many requests LM Studio answers at once for this loaded model (its "parallel" setting), if it says."""
    ok, out = localllm._lms("ps", "--json", timeout=30)
    if not ok:
        return None
    try:
        return next((int(m["parallel"]) for m in json.loads(out) if m.get("identifier") == model or m.get("modelKey") == model
                     if m.get("parallel")), None)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def ensure(model: str, log=print) -> bool:
    """Is `model` loaded in LM Studio (loading it, alone, if not)?"""
    if any(m["id"] == model for m in localllm.status()["loaded"]):
        return True
    return localllm.use_model(model, log) is not None


@contextlib.contextmanager
def holding(model: str | None, log=print):
    """For a run of lookups: load the local model once and put back what was loaded before at the end."""
    if not is_local(model):
        yield; return
    previous = localllm.status()["loaded"]
    loaded_before = any(m["id"] == model for m in previous)
    try:
        yield
    finally:
        if not loaded_before:
            localllm.restore(previous, log)
