"""The Clipboard: a dumping ground for links that matter to the project but haven't earned proper notes yet.

Paste a URL and save it; the tool fetches the page's title and description once (politely, as the research tool it
is, the same way adjacent_fetch reads pages; nothing behind a paywall or a bot check is worked around), so the list
is readable. "Auto tag" then tags it in two ways:
  - vocabulary tags, free: every defect, sensor, material or process name (or alias) from vocab/*.yaml that the
    title, description, page text or your note mentions, under its canonical name;
  - Claude's tags: a few short topic tags for what the page is about, chosen to fit the project (it is shown the
    tags already used on the clipboard, so the same idea gets the same tag), plus the kind of page, how relevant it
    looks, and one line on why it might matter.
Tags you add yourself are kept when a link is tagged again; only the automatic ones are replaced.

Clips live only in the clips table and the Clipboard tab: like the adjacent fields, they never change the counts on
the other pages.
"""

from __future__ import annotations

import datetime
import io
import json
import re
import urllib.error
import urllib.request

from . import polite
from . import refs as refsmod

MODELS = {"claude-opus-5-5": "Claude Opus 5.5", "claude-haiku-5-5": "Claude Haiku 5.5"}
DEFAULT_MODEL = "claude-opus-5-5"
EFFORT = "low"                                    # a short labelling job: low effort is plenty
MAX_TOKENS = 8000
MAX_PAGE_BYTES = 15_000_000
EXCERPT = 3500                                    # characters of page text the model sees
KINDS = ["paper", "patent", "standard", "news or article", "company or product page", "dataset or code", "video",
         "thesis or report", "forum or Q&A", "other"]
RELEVANCE = ["directly relevant", "related", "background", "probably not relevant"]
MAX_TAGS = 6
STOP_ALIASES = {"ae", "ut", "ct", "rt", "ir", "led", "ded"}   # too short or common to trust as a whole word on a web page


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


SCHEMA = _obj({
    "tags": {"type": "array", "items": {"type": "string"}},
    "kind": {"type": "string", "enum": KINDS},
    "relevance": {"type": "string", "enum": RELEVANCE},
    "why": {"type": "string"},
})


# ---------------------------------------------------------------- storing

def connect_rw():
    from . import db
    return db.connect()


def norm(url: str) -> str:
    from .adjacent import norm_url
    return norm_url(url)


def clean_url(text: str) -> str | None:
    """A pasted link as a URL, or None if it isn't one. "example.com/page" gets https:// in front."""
    t = (text or "").strip().strip("<>\"'")
    if not t or " " in t:
        return None
    if not re.match(r"(?i)https?://", t):
        if not re.match(r"(?i)[a-z0-9-]+(\.[a-z0-9-]+)+(/|$)", t):
            return None
        t = "https://" + t
    return t


def _row(r) -> dict:
    d = dict(r)
    d["tags"] = json.loads(d.get("tags") or "[]")
    d["tag_note"] = json.loads(d.get("tag_note") or "{}")
    return d


def get(con, clip_id: int) -> dict | None:
    r = con.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone()
    return _row(r) if r else None


def listing(con) -> list[dict]:
    return [_row(r) for r in con.execute("SELECT * FROM clips ORDER BY id DESC")]


def add(con, text: str, note: str | None = None) -> dict:
    """Save every link in `text` (one per line, or separated by spaces). Returns {"added": [ids], "already": [ids],
    "not_links": [text]}. The same page saved twice (ignoring http/https, www, tracking parameters) isn't added again."""
    out = {"added": [], "already": [], "not_links": []}
    for piece in re.split(r"[\s,]+", text or ""):
        if not piece.strip():
            continue
        url = clean_url(piece)
        if not url:
            out["not_links"].append(piece[:100])
            continue
        n = norm(url)
        old = con.execute("SELECT id FROM clips WHERE norm = ?", (n,)).fetchone()
        if old:
            out["already"].append(old[0])
            continue
        with con:
            cur = con.execute("INSERT INTO clips (url, norm, note) VALUES (?, ?, ?)", (url, n, (note or "").strip()[:2000] or None))
        out["added"].append(cur.lastrowid)
    return out


def update(con, clip_id: int, note: str | None = None, tags: list[dict] | None = None) -> dict | None:
    with con:
        if note is not None:
            con.execute("UPDATE clips SET note = ? WHERE id = ?", (note.strip()[:2000] or None, clip_id))
        if tags is not None:
            seen, clean = set(), []
            for t in tags:
                name = re.sub(r"\s+", " ", str(t.get("name", ""))).strip()[:60]
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    clean.append({"name": name, "by": t.get("by") if t.get("by") in ("vocab", "claude", "you") else "you"})
            con.execute("UPDATE clips SET tags = ? WHERE id = ?", (json.dumps(clean, ensure_ascii=False), clip_id))
    return get(con, clip_id)


def delete(con, clip_id: int) -> None:
    with con:
        con.execute("DELETE FROM clips WHERE id = ?", (clip_id,))


def all_tags(con) -> list[tuple[str, int]]:
    from collections import Counter
    c = Counter()
    for r in con.execute("SELECT tags FROM clips WHERE tags IS NOT NULL"):
        for t in json.loads(r[0] or "[]"):
            c[t["name"]] += 1
    return c.most_common()


# ---------------------------------------------------------------- reading the page

def _meta(html: str, *names: str) -> str | None:
    for n in names:
        m = re.search(r"""<meta\b[^>]*(?:name|property)\s*=\s*["']%s["'][^>]*>""" % re.escape(n), html, re.I)
        if m:
            c = re.search(r"""content\s*=\s*(?:"([^"]*)"|'([^']*)')""", m.group(0), re.I)
            if c:
                import html as htmlmod
                v = htmlmod.unescape((c.group(1) or c.group(2) or "").strip())
                if v:
                    return v
    return None


def read_html(html: str) -> dict:
    import html as htmlmod
    from .adjacent_fetch import page_text
    t = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    title = _meta(html, "og:title", "citation_title", "twitter:title") or (htmlmod.unescape(re.sub(r"\s+", " ", t.group(1))).strip() if t else None)
    desc = _meta(html, "description", "og:description", "twitter:description", "citation_abstract")
    site = _meta(html, "og:site_name", "citation_journal_title", "citation_publisher")
    return {"title": (title or "")[:300] or None, "description": (desc or "")[:1500] or None, "site": (site or "")[:120] or None,
            "text": page_text(html)[:20000]}


def read_pdf(data: bytes) -> dict:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    text = "\n".join((p.extract_text() or "") for p in r.pages[:2])
    title = (r.metadata.title if r.metadata and r.metadata.title else None) or next((ln.strip() for ln in text.splitlines() if len(ln.strip()) > 15), None)
    return {"title": (title or "")[:300] or None, "description": None, "site": None, "text": text[:20000]}


def fetch_page(url: str) -> dict:
    """{"title", "description", "site", "text", "status"} for a link. status: "ok" or why not."""
    polite.wait(url)
    req = urllib.request.Request(refsmod.clean_url(url), headers={"User-Agent": refsmod.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            data = r.read(MAX_PAGE_BYTES)
            if "pdf" in ctype or data[:5] == b"%PDF-":
                got = read_pdf(data)
            elif "html" in ctype or not ctype:
                got = read_html(data.decode(r.headers.get_content_charset() or "utf-8", "replace"))
            else:
                return {"status": f"not a web page or PDF ({ctype.split(';')[0]})"}
    except urllib.error.HTTPError as e:
        return {"status": f"the site refused the tool (HTTP {e.code}); it may still open in your browser"}
    except Exception as e:                        # noqa: BLE001 (network errors of every kind, unreadable PDFs)
        return {"status": f"couldn't read it ({type(e).__name__})"}
    got["status"] = "ok"
    return got


def refresh(con, clip_id: int) -> dict | None:
    """Fetch the clip's page once more and store its title, description and an excerpt."""
    c = get(con, clip_id)
    if not c:
        return None
    got = fetch_page(c["url"])
    with con:
        con.execute("UPDATE clips SET title = coalesce(?, title), description = coalesce(?, description), "
                    "site = coalesce(?, site), excerpt = coalesce(?, excerpt), fetched = ?, fetched_on = ? WHERE id = ?",
                    (got.get("title"), got.get("description"), got.get("site"), (got.get("text") or "")[:EXCERPT * 2] or None,
                     got["status"], datetime.date.today().isoformat(), clip_id))
    return get(con, clip_id)


# ---------------------------------------------------------------- tagging

def vocab_tags(text: str, vocab=None) -> list[str]:
    """Canonical names of the vocabulary terms the text mentions (by name or alias, as whole words)."""
    from .vocab import Vocab
    vocab = vocab or Vocab.load()
    low = " " + re.sub(r"\s+", " ", (text or "").lower()) + " "
    found = []
    for t in vocab.terms:
        for w in [t.name, *t.aliases]:
            w = w.lower().strip()
            if len(w) < 3 or w in STOP_ALIASES:
                continue
            if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", low):
                found.append(t.name)
                break
    return list(dict.fromkeys(found))


def _system(existing: list[str]) -> str:
    from .adjacent import PROJECT
    return (
        "You label links saved to a research project's clipboard, so they can be found again later.\n\n"
        f"The project:\n{PROJECT}\n\n"
        f"Give at most {MAX_TAGS} short tags (1 to 3 words, lower case unless a name) saying what the page is about in "
        "terms that matter to this project: the method or sensor, the defect, the material or process, and the topic "
        "(e.g. in-situ monitoring, residual stress, machine learning, standards, supplier). Use the tags already in use "
        "when one fits, so the same idea always gets the same tag; make a new one only when none fits. The vocabulary "
        "matches already found are tagged separately: don't repeat them.\n"
        "Then say what kind of page it is, how relevant it looks to the project, and in one plain sentence why it "
        "might matter (or why not). Judge only from what you are given; say so if there is too little to tell.\n\n"
        "Tags already in use: " + (", ".join(existing[:150]) if existing else "none yet"))


def _user(c: dict, hits: list[str]) -> str:
    parts = [f"Link: {c['url']}"]
    for k, label in (("title", "Title"), ("site", "Site"), ("description", "Description")):
        if c.get(k):
            parts.append(f"{label}: {c[k]}")
    if c.get("note"):
        parts.append(f"The person's note: {c['note']}")
    if c.get("excerpt"):
        parts.append("Start of the page text:\n" + c["excerpt"][:EXCERPT])
    if c.get("fetched") and c["fetched"] != "ok":
        parts.append(f"(The page itself couldn't be read: {c['fetched']}.)")
    parts.append("Vocabulary matches already tagged: " + (", ".join(hits) if hits else "none"))
    return "\n\n".join(parts)


def ask_claude(system: str, user: str, model: str) -> tuple[dict | None, str, float]:
    """(answer, problem, cost in dollars). Structured output, so the answer always has the schema's shape."""
    import anthropic
    from . import extract, vision
    from .triage import call_with_retry
    extract.load_dotenv()
    if not extract.has_credentials():
        return None, "no Claude API key set up (ANTHROPIC_API_KEY in .env)", 0.0
    kwargs = dict(model=model, max_tokens=MAX_TOKENS,
                  system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                  messages=[{"role": "user", "content": user}],
                  output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}})
    if model == "claude-opus-5-5":
        # If a safety classifier declines, the API re-runs the request on a fallback model in the same call.
        kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")

    def call():
        with extract.client().beta.messages.stream(**kwargs) as stream:
            return stream.get_final_message()
    try:
        msg = call_with_retry(call, "clipboard", lambda *_: None)
    except anthropic.AuthenticationError:
        return None, "the Claude API key was refused (ANTHROPIC_API_KEY in .env)", 0.0
    except anthropic.RateLimitError:
        return None, "rate limited by the API; try again in a minute", 0.0
    except anthropic.APIStatusError as e:
        return None, f"API error {e.status_code}: {e.message}", 0.0
    except anthropic.APIConnectionError:
        return None, "couldn't reach the API (network)", 0.0
    cost = vision.cost_of(msg.usage, msg.model)
    if msg.stop_reason in ("refusal", "max_tokens"):
        return None, f"no answer ({msg.stop_reason})", cost
    text = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        return json.loads(text), "", cost
    except json.JSONDecodeError:
        return None, "the reply wasn't valid JSON", cost


def auto_tag(con, clip_id: int, model: str | None = None, vocab=None) -> dict:
    """Tag one clip: vocabulary matches (free) plus Claude's topic tags. Your own tags stay. Returns
    {"clip": ..., "problem": "" or why Claude's part didn't happen, "cost": dollars}."""
    c = get(con, clip_id)
    if not c:
        return {"clip": None, "problem": "no such link", "cost": 0.0}
    if not c.get("fetched"):
        c = refresh(con, clip_id)
    text = " ".join(filter(None, [c.get("title"), c.get("description"), c.get("note"), c.get("excerpt")]))
    hits = vocab_tags(text, vocab)
    model = model if model in MODELS else DEFAULT_MODEL
    existing = [t for t, _ in all_tags(con)]
    answer, problem, cost = ask_claude(_system(existing), _user(c, hits), model)
    mine = [t for t in c["tags"] if t["by"] == "you"]
    auto = [{"name": h, "by": "vocab"} for h in hits]
    note = dict(c["tag_note"])
    if answer:
        have = {t["name"].lower() for t in mine + auto}
        for t in (answer.get("tags") or [])[:MAX_TAGS]:
            name = re.sub(r"\s+", " ", str(t)).strip()[:60]
            if name and name.lower() not in have:
                have.add(name.lower())
                auto.append({"name": name, "by": "claude"})
        note = {"kind": answer.get("kind"), "relevance": answer.get("relevance"), "why": (answer.get("why") or "")[:400],
                "model": MODELS.get(model, model), "cost": round(cost, 5)}
    elif not hits and not mine:
        return {"clip": c, "problem": problem or "nothing to tag it with", "cost": cost}
    with con:
        con.execute("UPDATE clips SET tags = ?, tag_note = ?, tagged_on = ? WHERE id = ?",
                    (json.dumps(mine + auto, ensure_ascii=False), json.dumps(note, ensure_ascii=False),
                     datetime.date.today().isoformat(), clip_id))
    return {"clip": get(con, clip_id), "problem": problem, "cost": cost}


def estimate(n: int, model: str) -> float:
    """Dollars for tagging n links: about 2,500 tokens in (mostly the cached instructions) and 300 out each."""
    from .vision import PRICES
    pin, pout = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return n * (2500 * pin + 300 * pout) / 1e6
