"""Research adjacent fields: a separate store of material from fields next to WAAM defect detection (other metal
AM, inspection of conventional parts, welding, standards, patents, news), kept apart from the paper database.

Nothing here writes to papers, examples, facts, the suggestions pile or any other table the main pages read; the
items live only in adjacent_items and adjacent_lookups, and only the Adjacent fields tab shows them. They don't
carry the main database's tags (defect examples, verified quotes, relevance), so mixing them in would skew the
counts on every other page.

Items come in two ways:
- A lookup: a topic and a field. Claude searches the web (the Claude API's web search tool) and writes up what it
  finds; a second, structured call turns that write-up into items (title, link, kind, year, source, a summary, why
  it matters for detecting defects in WAAM, and the methods, defects, materials and processes it mentions). Every
  item's link is checked against the links the search actually returned, so a made-up link is flagged; the text
  the search cited for that link is kept as evidence.
- A local lookup: the same with a local LLM in LM Studio. The tool searches (OpenAlex for papers, DuckDuckGo for the
  rest) and the model picks and writes up results from that list only (adjlocal.py). Free.
- By hand: a link, title, kind, field and notes typed in on the page.

Automation: a lookup can be saved as a search that is due again every N days. Each re-run is told the titles it
has already found, so it looks for new items, and links already in the list are never added twice. Claude can
suggest search topics for each field. Due searches run on request, or by themselves while the explorer is open when
"automatic" is switched on (data/adjacent/settings.json), never spending more than the daily limit.
"""

from __future__ import annotations

import datetime
import json
import re
import threading
import urllib.parse
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path

from . import DATA
from . import adjlocal
from . import extract as ex
from . import vision as vis

FIELDS = ["Other metal AM", "Inspection of conventional parts", "Welding technology", "Standards", "Patents",
          "News and industry", "Other"]
FIELD_HELP = {
    "Other metal AM": "laser and electron-beam powder bed fusion, laser or electron-beam DED, binder jetting, cold "
                      "spray: their defects and how they are monitored and inspected",
    "Inspection of conventional parts": "non-destructive testing of cast, forged, machined and welded parts: methods, "
                                        "sensors, acceptance practice",
    "Welding technology": "arc, laser and hybrid welding: process monitoring, weld defects, weld inspection",
    "Standards": "ISO, ASTM, AWS, ASME, EN and other standards and specifications for AM, welding and inspection",
    "Patents": "patents on sensing, inspection or process control relevant to WAAM defects",
    "News and industry": "news, company and product announcements, industrial practice",
    "Other": "anything else relevant",
}
KINDS = ["paper", "patent", "standard", "news", "web page", "report or book"]
MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5"}
DEFAULT_MODEL = "claude-haiku-5-5"
MAX_SEARCHES = 8
SEARCH_COST = 0.01            # $10 per 1,000 searches
MAX_TOKENS = 16000
SETTINGS_FILE = DATA / "adjacent" / "settings.json"
DEFAULT_SETTINGS = {"auto": False, "daily_budget": 1.0, "explore": False, "topics_per_cycle": 3, "direction": "",
                    "download": True, "model": DEFAULT_MODEL,   # model: what the agent runs on (Claude or local)
                    "parallel": 1}                              # saved searches run at the same time
MAX_PARALLEL = 8
_SAVE_LOCK = threading.Lock()       # searches running side by side save one at a time (no link added twice)
EVERY_DAYS = [1, 3, 7, 14, 30]


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_list = {"type": "array", "items": {"type": "string"}}
SCHEMA = _obj({"items": {"type": "array", "items": _obj({
    "source_number": {"type": "integer"}, "title": {"type": "string"},
    "kind": {"type": "string", "enum": KINDS}, "year": {"type": "integer"}, "source": {"type": "string"},
    "summary": {"type": "string"}, "relevance": {"type": "string"},
    "methods": _list, "defects": _list, "materials": _list, "processes": _list})}})


# ---------------------------------------------------------------- step 1: search the web

def research_prompt(field: str, kind: str, n: int, exclude: list[str] | None = None) -> str:
    kinds = "any kind (papers, patents, standards, news, reports)" if kind == "any" else f"{kind}s"
    skip = ("\n\nThese are already in the project's list, so leave them out and find different ones:\n"
            + "\n".join(f"- {t}" for t in exclude[:40])) if exclude else ""
    return f"""You find material for a research project on DETECTING defects in wire-arc additive manufacturing (WAAM): which
defects occur (porosity, cracking, lack of fusion, residual stress, distortion, ...), what causes them, and how
sensors and inspection methods find them, during or after the build. The project looks for ideas in neighbouring
fields, so you search one field next to WAAM: {field} ({FIELD_HELP.get(field, '')}).

Search the web for {kinds} in that field that bear on the topic the user gives, and pick the {n} most useful items.
Prefer primary sources: the journal's or publisher's page for a paper, patents.google.com for a patent, the standards
body's page for a standard, the original outlet for news. Avoid duplicates and pages that merely list other pages.

Then write one short section per item: its title, its link exactly as the search returned it, what kind of item it
is, its year, who published it, two or three sentences on what it says, and one or two sentences on why it matters
for detecting defects in WAAM (or how it could carry over). Only include items you actually found in the search.{skip}"""


def _search_tool(model: str) -> dict:
    # Haiku takes the basic tool; the larger models filter results with code first (fewer tokens, better picks)
    kind = "web_search_20250305" if model.startswith("claude-haiku") else "web_search_20260209"
    return {"type": kind, "name": "web_search", "max_uses": MAX_SEARCHES}


def research(topic: str, field: str, kind: str, n: int, model: str, log=print, exclude: list[str] | None = None):
    """Ask Claude to search and write up what it finds. Returns (text, sources, cost, searches) where sources is
    [{url, title, page_age, cited: [text, ...]}] from the search results and citations."""
    client = ex.client()
    messages = [{"role": "user", "content": f"Topic: {topic}"}]
    texts, sources, cost, searches = [], {}, 0.0, 0
    for _ in range(4):                                   # a long search turn may pause; send it back to continue
        with client.messages.stream(model=model, max_tokens=MAX_TOKENS, system=research_prompt(field, kind, n, exclude),
                                    tools=[_search_tool(model)], messages=messages) as stream:
            msg = stream.get_final_message()
        cost += vis.cost_of(msg.usage, msg.model)
        st = getattr(getattr(msg.usage, "server_tool_use", None), "web_search_requests", 0) or 0
        searches += st
        for block in msg.content:
            if block.type == "web_search_tool_result" and isinstance(block.content, list):
                for r in block.content:
                    if getattr(r, "url", None):
                        sources.setdefault(r.url, {"url": r.url, "title": getattr(r, "title", "") or "",
                                                   "page_age": getattr(r, "page_age", None), "cited": []})
            elif block.type == "text":
                texts.append(block.text)
                for c in getattr(block, "citations", None) or []:
                    url = getattr(c, "url", None)
                    if url:
                        s = sources.setdefault(url, {"url": url, "title": getattr(c, "title", "") or "",
                                                     "page_age": None, "cited": []})
                        cited = (getattr(c, "cited_text", "") or "").strip()
                        if cited and cited not in s["cited"] and len(s["cited"]) < 3:
                            s["cited"].append(cited)
        if msg.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": msg.content})
    cost += searches * SEARCH_COST
    log(f"Searched the web {searches} time(s); {len(sources)} source(s) found.")
    return "".join(texts), list(sources.values()), cost, searches


# ---------------------------------------------------------------- step 2: turn the write-up into items

STRUCTURE_SYSTEM = f"""You turn a research write-up into a list of items. You get the write-up and a numbered list of the
sources its web search returned. For each item the write-up describes, give `source_number`: the number of the
source it describes, from the list (0 if none of them is that item); `title`; `kind` (one of {", ".join(KINDS)});
`year` (0 if unknown); `source` (publisher, journal, patent office, standards body or outlet; "" if unknown);
`summary` (two or three sentences on what it says); `relevance` (one or two sentences on why it matters for
detecting defects in wire-arc additive manufacturing); and short lists of the `methods` (sensing or inspection
methods), `defects`, `materials` and `processes` it mentions, each empty if none. Use only what the write-up and the
source list say."""


def structure(text: str, sources: list[dict], model: str, log=print):
    """Items from the write-up, via structured output. Returns (items, cost) or (None, cost)."""
    listing = "\n".join(f"{i}. {s['title']} | {s['url']}" + (f" | {s['page_age']}" if s.get("page_age") else "")
                        for i, s in enumerate(sources, start=1))
    user = f"Write-up:\n\n{text}\n\nSources the search returned:\n{listing or '(none)'}"
    got = vis._claude_reply(STRUCTURE_SYSTEM, user, "adjacent lookup", log, "claude-haiku-5-5", SCHEMA)
    if not got:
        return None, 0.0
    try:
        items = json.loads(got[0]).get("items") or []
    except (json.JSONDecodeError, AttributeError):
        log("The structured reply wasn't valid JSON."); return None, 0.0
    return items, float((got[1] or {}).get("cost_usd") or 0)


# ---------------------------------------------------------------- saving

def norm_url(url: str | None) -> str:
    """For spotting the same page twice: no scheme, no www, no trailing slash or tracking parameters."""
    if not url:
        return ""
    p = urllib.parse.urlsplit(url.strip())
    query = "&".join(q for q in p.query.split("&") if q and not q.lower().startswith(("utm_", "ref=", "src=")))
    host = p.netloc.lower().removeprefix("www.")
    return f"{host}{p.path.rstrip('/')}" + (f"?{query}" if query else "")


def kind_from_url(url: str, given: str) -> str:
    """Trust the link over the label for the obvious cases."""
    u = url.lower()
    if "patents.google." in u or "patft" in u or "uspto.gov" in u or "espacenet" in u or "/patent/" in u:
        return "patent"
    if re.search(r"(iso\.org/standard|astm\.org/(?!stp)|aws\.org|asme\.org/codes|standards\.)", u):
        return "standard"
    return given if given in KINDS else "web page"


def save_items(con, lookup_id: int | None, items: list[dict], sources: list[dict], field: str,
               added_by: str = "Claude web search") -> tuple[int, int, int]:
    """Store items; returns (added, already there, flagged). An item whose source number doesn't match a source the
    search returned is kept but flagged ("link not from the search")."""
    have = {norm_url(r[0]) for r in con.execute("SELECT url FROM adjacent_items")}
    added = dup = flagged = 0
    today = datetime.date.today().isoformat()
    with con:
        for it in items:
            n = it.get("source_number") or 0
            src = sources[n - 1] if 1 <= n <= len(sources) else None
            url = src["url"] if src else ""
            if url and norm_url(url) in have:
                dup += 1
                continue
            problems = [] if src else ["link not from the search"]
            flagged += bool(problems)
            tags = {k: [str(x)[:60] for x in (it.get(k) or [])][:8] for k in ("methods", "defects", "materials", "processes")}
            con.execute("INSERT INTO adjacent_items (lookup_id, field, kind, title, url, year, source, summary, relevance, "
                        "tags, evidence, status, problems, added_by, added_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (lookup_id, field, kind_from_url(url, it.get("kind")), (it.get("title") or (src or {}).get("title") or "").strip()[:300],
                         url or None, it.get("year") or None, (it.get("source") or "").strip()[:120] or None,
                         (it.get("summary") or "").strip() or None, (it.get("relevance") or "").strip() or None,
                         json.dumps(tags, ensure_ascii=False), json.dumps((src or {}).get("cited") or [], ensure_ascii=False),
                         "flagged" if problems else "verified", "; ".join(problems) or None, added_by, today))
            if url:
                have.add(norm_url(url))
            added += 1
    return added, dup, flagged


def add_by_hand(con, title: str, url: str, kind: str, field: str, year: int | None, notes: str) -> int:
    if not title.strip():
        raise ValueError("give a title")
    if url and norm_url(url) in {norm_url(r[0]) for r in con.execute("SELECT url FROM adjacent_items")}:
        raise ValueError("that link is already in the list")
    with con:
        return con.execute("INSERT INTO adjacent_items (field, kind, title, url, year, notes, tags, evidence, status, "
                           "added_by, added_on) VALUES (?, ?, ?, ?, ?, ?, '{}', '[]', 'verified', 'by hand', ?)",
                           (field if field in FIELDS else "Other", kind if kind in KINDS else "web page", title.strip()[:300],
                            url.strip() or None, year, notes.strip() or None, datetime.date.today().isoformat())).lastrowid


def estimate(n: int, model: str) -> float:
    """A rough cost for one lookup: the searches, the reading and the write-up, then the structuring call. A local
    model costs nothing."""
    if adjlocal.is_local(model):
        return 0.0
    pin, pout = vis.PRICES.get(model, vis.PRICES["claude-opus-5-5"])
    reading = MAX_SEARCHES * 6000 * (1.3 if model.startswith("claude-haiku") else 1)
    return MAX_SEARCHES * SEARCH_COST + reading / 1e6 * pin + (4000 + 250 * n) / 1e6 * pout + 0.004


def known_titles(con, topic: str, field: str, search_id: int | None = None) -> list[str]:
    """Titles already found for this search (or the same topic) and, after them, the field's newest items."""
    rows = con.execute("SELECT a.title FROM adjacent_items a LEFT JOIN adjacent_lookups l ON l.id = a.lookup_id "
                       "WHERE (l.search_id = ? AND ? IS NOT NULL) OR lower(l.topic) = lower(?) ORDER BY a.id DESC",
                       (search_id, search_id, topic)).fetchall()
    rows += con.execute("SELECT title FROM adjacent_items WHERE field = ? ORDER BY id DESC LIMIT 40", (field,)).fetchall()
    return list(dict.fromkeys(r[0] for r in rows))[:40]


def lookup(con, topic: str, field: str, kind: str = "any", n: int = 8, model: str = DEFAULT_MODEL, log=print,
           search_id: int | None = None) -> dict:
    """Search the web for a topic in an adjacent field and store what comes back. Returns the lookup's summary."""
    field = field if field in FIELDS else "Other"
    kind = kind if kind in KINDS or kind == "any" else "any"
    model = model if model in MODELS or adjlocal.is_local(model) else DEFAULT_MODEL
    n = max(3, min(int(n or 8), 15))
    if adjlocal.is_local(model):
        return _lookup_local(con, topic, field, kind, n, model, log, search_id)
    if not ex.has_credentials():
        log("No Claude API key set up. Add ANTHROPIC_API_KEY to the .env file in the tool folder.")
        return {"added": 0}
    log(f"Looking up “{topic}” in {field} ({'any kind' if kind == 'any' else kind}) with {MODELS[model]}.")
    exclude = known_titles(con, topic, field, search_id)
    text, sources, cost, searches = research(topic, field, kind, n, model, log=log, exclude=exclude)
    items, cost2 = structure(text, sources, model, log=log) if text.strip() else ([], 0.0)
    cost += cost2
    with _SAVE_LOCK:
        with con:
            lid = con.execute("INSERT INTO adjacent_lookups (topic, field, kind, model, searches, cost_usd, writeup, sources, "
                              "run_on, search_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              (topic, field, kind, model, searches, round(cost, 4), text,
                               json.dumps(sources, ensure_ascii=False), datetime.date.today().isoformat(), search_id)).lastrowid
        return _finish(con, lid, items or [], sources, field, search_id, cost, log)


def _finish(con, lid: int, items: list[dict], sources: list[dict], field: str, search_id: int | None, cost: float, log,
            added_by: str = "Claude web search") -> dict:
    added, dup, flagged = save_items(con, lid, items, sources, field, added_by)
    with con:
        con.execute("UPDATE adjacent_lookups SET added = ? WHERE id = ?", (added, lid))
        if search_id:
            con.execute("UPDATE adjacent_searches SET last_run = ?, runs = runs + 1, added_total = added_total + ? WHERE id = ?",
                        (datetime.date.today().isoformat(), added, search_id))
    log(f"Adjacent lookup: {added} item(s) added, {dup} already in the list, {flagged} flagged; ${cost:.3f}.")
    return {"lookup": lid, "added": added, "duplicates": dup, "flagged": flagged, "cost": cost}


def model_label(model: str) -> str:
    return MODELS.get(model) or (adjlocal.label(model) if adjlocal.is_local(model) else model)


def _lookup_local(con, topic: str, field: str, kind: str, n: int, model: str, log, search_id: int | None) -> dict:
    """The local-LLM lookup: the tool searches, the model picks from what came back (adjlocal.py)."""
    log(f"Looking up “{topic}” in {field} ({'any kind' if kind == 'any' else kind}) with {model_label(model)}.")
    if not adjlocal.ensure(model, log):
        return {"added": 0}
    exclude = known_titles(con, topic, field, search_id)
    known = {norm_url(r[0]) for r in con.execute("SELECT url FROM adjacent_items WHERE url IS NOT NULL")}
    text, sources, items, searches = adjlocal.research(topic, field, kind, n, model, KINDS, FIELD_HELP.get(field, ""),
                                                       known, norm_url, log=log, exclude=exclude)
    if items is None:                                      # the model failed: record nothing, so it can run again
        return {"added": 0}
    with _SAVE_LOCK:
        with con:
            lid = con.execute("INSERT INTO adjacent_lookups (topic, field, kind, model, searches, cost_usd, writeup, sources, "
                              "run_on, search_id) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
                              (topic, field, kind, model, searches, text, json.dumps(sources, ensure_ascii=False),
                               datetime.date.today().isoformat(), search_id)).lastrowid
        return _finish(con, lid, items, sources, field, search_id, 0.0, log,
                       added_by=f"local search ({model.split('/')[-1]})")


# ---------------------------------------------------------------- saved searches and automation

def load_settings() -> dict:
    try:
        return DEFAULT_SETTINGS | json.loads(SETTINGS_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_SETTINGS)


def save_settings(**changes) -> dict:
    st = load_settings()
    if "auto" in changes:
        st["auto"] = bool(changes["auto"])
    if changes.get("daily_budget") is not None:
        st["daily_budget"] = max(0.0, min(float(changes["daily_budget"]), 50.0))
    if "explore" in changes:
        st["explore"] = bool(changes["explore"])
    if "download" in changes:
        st["download"] = bool(changes["download"])
    if changes.get("topics_per_cycle") is not None:
        st["topics_per_cycle"] = max(1, min(int(changes["topics_per_cycle"]), 10))
    if changes.get("direction") is not None:
        st["direction"] = str(changes["direction"]).strip()[:4000]
    if changes.get("parallel") is not None:
        st["parallel"] = max(1, min(int(changes["parallel"]), MAX_PARALLEL))
    if changes.get("model"):
        m = str(changes["model"]).strip()
        if m not in MODELS and not adjlocal.is_local(m):
            raise ValueError("unknown model")
        st["model"] = m
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(st, indent=1))
    return st


def spent_today(con) -> float:
    return con.execute("SELECT coalesce(sum(cost_usd), 0) FROM adjacent_lookups WHERE run_on = ?",
                       (datetime.date.today().isoformat(),)).fetchone()[0]


def save_search(con, topic: str, field: str, kind: str = "any", count: int = 8, model: str = DEFAULT_MODEL,
                every_days: int = 7, origin: str = "by hand") -> int:
    topic = (topic or "").strip()
    if not topic:
        raise ValueError("give a topic")
    same = con.execute("SELECT id FROM adjacent_searches WHERE lower(topic) = lower(?) AND field = ?", (topic, field)).fetchone()
    if same:
        return same[0]
    with con:
        return con.execute("INSERT INTO adjacent_searches (topic, field, kind, count, model, every_days, origin, created_on) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (topic[:300], field if field in FIELDS else "Other", kind if kind in KINDS else "any",
                            max(3, min(int(count or 8), 15)), model if model in MODELS or adjlocal.is_local(model) else DEFAULT_MODEL,
                            every_days if every_days in EVERY_DAYS else 7, origin, datetime.date.today().isoformat())).lastrowid


def due_searches(con, today: datetime.date | None = None) -> list[dict]:
    """Active searches never run, or last run at least every_days ago."""
    today = today or datetime.date.today()
    out = []
    for r in con.execute("SELECT * FROM adjacent_searches WHERE active = 1 ORDER BY last_run IS NOT NULL, last_run, id"):
        last = datetime.date.fromisoformat(r["last_run"]) if r["last_run"] else None
        if last is None or (today - last).days >= r["every_days"]:
            out.append(dict(r))
    return out


def least_explored(s: dict) -> tuple:
    """Sort key, least explored first: switched-off searches last, then fewest runs, fewest items found, and the
    longest since it last ran (never run before anything that has)."""
    return (not s["active"], s["runs"] or 0, s["added_total"] or 0, s["last_run"] or "", s["id"])


def run_searches(con, ids: list[int] | None = None, budget: float | None = None, log=print, should_stop=None,
                 progress=None, model: str | None = None, parallel: int | None = None) -> dict:
    """Run saved searches (the given ones, or all that are due) on the agent's model (the setting, or `model`),
    stopping before one would take today's spending over `budget` (no limit when None). A local model is loaded
    once for the run and whatever was loaded before is put back at the end."""
    st = load_settings()
    model = model or st["model"]
    workers = max(1, min(int(parallel or st.get("parallel") or 1), MAX_PARALLEL))
    with adjlocal.holding(model, log):
        return _run_searches(con, ids, budget, log, should_stop, progress, model, workers)


def _worker_con(con):
    from . import db as dbmod
    return dbmod.own_connection(con)


def _run_searches(con, ids, budget, log, should_stop, progress, model, workers=1) -> dict:
    if ids:
        q = ",".join("?" * len(ids))
        todo = sorted((dict(r) for r in con.execute(f"SELECT * FROM adjacent_searches WHERE id IN ({q})", list(ids))),
                      key=least_explored)              # if the budget runs out, the least explored have had their turn
    else:
        todo = due_searches(con)
    stats = {"run": 0, "added": 0, "skipped": 0}
    if not todo:
        log("No saved searches are due."); return stats
    log(f"Running {len(todo)} saved search(es) with {model_label(model)}"
        + (f", within ${budget:.2f} for today" if budget is not None else "") + ".")
    if adjlocal.is_local(model) and not adjlocal.ensure(model, log):
        stats["skipped"] = len(todo); return stats
    workers = min(workers, len(todo))
    if workers > 1:
        slots = adjlocal.parallel_slots(model) if adjlocal.is_local(model) else None
        log(f"{workers} searches at a time" + (f" (LM Studio serves {slots} at once for this model; more wait their turn)"
                                                if slots and slots < workers else "") + ".")

    def one(i, s):
        c = _worker_con(con)
        tag = f"[{i}/{len(todo)}] " if workers > 1 else ""
        try:
            return lookup(c, s["topic"], s["field"], s["kind"] or "any", s["count"] or 8, model,
                          log=lambda m: log(tag + m), search_id=s["id"])
        finally:
            if c is not con:
                c.close()

    queue = list(enumerate(todo, start=1))               # least explored first: started in this order
    running, submitted, finished = {}, 0, 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while queue or running:
            while queue and len(running) < workers:
                if should_stop and should_stop():
                    log("Stopped."); queue.clear(); break
                i, s = queue[0]
                est = estimate(s["count"] or 8, model)
                if budget is not None and spent_today(con) + sum(running.values()) + est > budget:
                    log(f"Stopping: the next search could take today's spending over ${budget:.2f}; "
                        f"{len(queue)} left for later."); queue.clear(); break
                queue.pop(0)
                if workers == 1:                          # one at a time: right here, as before
                    f = Future()
                    try:
                        f.set_result(one(i, s))
                    except Exception as e:
                        f.set_exception(e)
                else:
                    f = pool.submit(one, i, s)
                running[f] = est
                submitted += 1
            if not running:
                break
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for f in done:
                running.pop(f)
                try:
                    got = f.result()
                except Exception as e:                    # one failed search doesn't stop the others
                    log(f"A search failed: {e!r}"); got = {}
                stats["run"] += 1
                stats["added"] += got.get("added", 0)
                finished += 1
                if progress:
                    progress(finished, len(todo))
    stats["skipped"] = len(todo) - submitted
    log(f"Saved searches: {stats['run']} run, {stats['added']} new item(s), {stats['skipped']} left for later.")
    return stats


PROJECT = """The project collects research on detecting defects in wire-arc additive manufacturing (WAAM). Its database
shows that easily seen defects (spatter, bead geometry, burn-through) are detected far more than the ones that matter
structurally. The hard, under-explored targets are cracking and what leads to it: residual and thermal stress, the
part's temperature history and cooling rate, and which pores are critical (large and near-surface pores start fatigue
cracks). Promising ideas include measuring stress or strain during the build, acoustic emission or ultrasound during
the pause between layers when the arc is off, magnetic methods (Barkhausen noise, magnetic memory) on steel walls,
eddy current, high-temperature non-contact ultrasound, and old expired patents from welding and pipe mills."""

SUGGEST_SCHEMA = _obj({"topics": {"type": "array", "items": _obj({
    "topic": {"type": "string"}, "field": {"type": "string", "enum": FIELDS},
    "kind": {"type": "string", "enum": ["any"] + KINDS}, "why": {"type": "string"}})}})


def steering(con) -> str:
    """What steers the topics: your research direction (or the project's standing summary), and the items you marked
    useful or hid as not useful."""
    direction = load_settings().get("direction") or PROJECT
    liked = [r[0] for r in con.execute("SELECT title FROM adjacent_items WHERE rating = 1 ORDER BY id DESC LIMIT 15")]
    hidden = [r[0] for r in con.execute("SELECT title FROM adjacent_items WHERE rating = -1 OR status = 'hidden' "
                                        "ORDER BY id DESC LIMIT 15")]
    out = "Research direction:\n" + direction
    if liked:
        out += "\n\nItems the researcher marked useful (find more like these):\n" + "\n".join(f"- {t}" for t in liked)
    if hidden:
        out += "\n\nItems the researcher marked not useful (steer away from these):\n" + "\n".join(f"- {t}" for t in hidden)
    return out


def suggest_topics(con, fields: list[str], per_field: int = 3, log=print) -> list[dict]:
    """Claude Haiku suggests web-search topics for the given fields, following the research direction and the items
    marked useful or not, and steering clear of saved and past topics."""
    fields = [f for f in fields if f in FIELDS] or FIELDS
    past = [r[0] for r in con.execute("SELECT topic FROM adjacent_searches UNION SELECT topic FROM adjacent_lookups")]
    system = ("You suggest web-search topics for a research project on detecting defects in wire-arc additive "
              "manufacturing (WAAM).\n\n" + steering(con) + "\n\nFor each field you are given, "
              f"suggest {per_field} specific search topics (one line each, the way you would type them into a search) that "
              "would find papers, patents, standards or news in that field useful for these goals. Make them concrete "
              "(name the method, defect or process), varied, and different from the topics already used. For each give "
              "the field, the kind of item it is best for ('any' if mixed), and in one sentence why it could help.")
    user = ("Fields:\n" + "\n".join(f"- {f}: {FIELD_HELP[f]}" for f in fields)
            + ("\n\nTopics already used:\n" + "\n".join(f"- {t}" for t in past[:60]) if past else ""))
    model = load_settings()["model"]
    if adjlocal.is_local(model):
        if not adjlocal.ensure(model, log):
            return []
        schema = json.loads(json.dumps(SUGGEST_SCHEMA))
        schema["properties"]["topics"]["maxItems"] = per_field * len(fields)
        got = adjlocal._ask(system, user, schema, model, log)
        topics = (got or {}).get("topics") or []
    else:
        got = vis._claude_reply(system, user, "adjacent topics", log, "claude-haiku-5-5", SUGGEST_SCHEMA)
        if not got:
            return []
        try:
            topics = json.loads(got[0]).get("topics") or []
        except (json.JSONDecodeError, AttributeError):
            return []
    seen = {t.lower() for t in past}
    return [t for t in topics if t.get("topic") and t["topic"].lower() not in seen and t.get("field") in fields]


def explore(con, budget: float | None, log=print, should_stop=None, progress=None) -> dict:
    """One exploring step of the research agent: ask for new topics that follow the direction, save them as searches
    (origin "agent"), and run them within the budget."""
    st = load_settings()
    n = st.get("topics_per_cycle", 3)
    with adjlocal.holding(st["model"], log):               # one load for the suggestions and the searches
        topics = suggest_topics(con, FIELDS, per_field=1, log=log)[:n]
        if not topics:
            log("No new topics suggested."); return {"run": 0, "added": 0, "skipped": 0}
        ids = [save_search(con, t["topic"], t["field"], t.get("kind") or "any", model=st["model"], origin="agent")
               for t in topics]
        log("New topics from the research direction: " + "; ".join(f"{t['topic']} ({t['field']})" for t in topics))
        return run_searches(con, ids=ids, budget=budget, log=log, should_stop=should_stop, progress=progress)
