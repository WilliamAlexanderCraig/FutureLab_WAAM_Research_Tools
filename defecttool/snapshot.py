"""Web pages shown inside the explorer: does a site let itself be framed, and a markable snapshot when it doesn't.

Many sites tell browsers never to show them inside another site's page, with an X-Frame-Options header (DENY or
SAMEORIGIN) or a Content-Security-Policy "frame-ancestors" rule. The browser then shows an error in the frame
(Firefox: "Firefox Can't Open This Page"; Chrome: a blank or "refused to connect" box). Nothing on this side can or
should change that, so frame_policy() reads those headers first and the page can say so, and offer to open the site
in a new window instead.

A snapshot is the other way to show a page: the tool fetches it once (politely, as the research tool it is, the same
way adjacent_fetch reads pages), keeps the HTML in data/adjacent/snapshots/<item id>.html, and serves it from the
explorer with every script removed. It then looks much like the page (its own styles and images still load from the
site), and because it comes from the explorer itself, the explorer's page can find, highlight and link to sentences
inside it. It is a copy for reading: no scripts, so menus, pop-ups and images that need JavaScript are missing.
Defence in depth for serving someone else's HTML from this origin: scripts, inline handlers, frames and plugins
are stripped here, the response forbids scripts (SNAPSHOT_CSP), and the page frames it with a sandbox that allows
no scripts. Paywalls and bot checks are never worked around: a page that refuses the tool simply has no snapshot.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from pathlib import Path

from . import DATA, polite
from . import refs as refsmod

SNAP_DIR = DATA / "adjacent" / "snapshots"
MAX_BYTES = 5_000_000
# Sent with every snapshot: the page's own styles, fonts and images may load from anywhere; nothing may run.
SNAPSHOT_CSP = ("default-src * data: blob:; style-src * 'unsafe-inline' data:; img-src * data: blob:; font-src * data:; "
                "script-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; form-action 'none'")

_policies: dict[str, dict] = {}


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(refsmod.clean_url(url), headers={"User-Agent": refsmod.USER_AGENT})


def policy_from_headers(xfo: str | None, csp: str | None) -> dict:
    """{"allowed": True | False, "why": ...} from a response's X-Frame-Options and Content-Security-Policy."""
    m = re.search(r"frame-ancestors\s+([^;]*)", csp or "", re.I)
    if m:                                         # where both are sent, browsers follow the CSP rule
        sources = m.group(1).split()
        if "*" in sources:
            return {"allowed": True, "why": "its Content-Security-Policy lets any site frame it"}
        return {"allowed": False, "why": "Content-Security-Policy: frame-ancestors " + (" ".join(sources) or "(none)")}
    x = (xfo or "").strip()
    if x.lower() in ("deny", "sameorigin") or x.lower().startswith("allow-from"):
        return {"allowed": False, "why": "X-Frame-Options: " + x.upper()}
    return {"allowed": True, "why": "the site sends no rule against being framed"}


def frame_policy(url: str) -> dict:
    """Will the browser show this page inside another site's page? Asks the site once (headers only) and remembers.
    "allowed" is None when the site couldn't be asked (it refused the tool, or the internet is down)."""
    if url in _policies:
        return _policies[url]
    polite.wait(url)
    try:
        with urllib.request.urlopen(_request(url), timeout=20) as r:
            got = policy_from_headers(r.headers.get("X-Frame-Options"),
                                      " ".join(r.headers.get_all("Content-Security-Policy") or []))
    except urllib.error.HTTPError as e:           # a refusal still carries the headers a browser would get
        got = policy_from_headers(e.headers.get("X-Frame-Options"), " ".join(e.headers.get_all("Content-Security-Policy") or []))
        if got["allowed"]:
            got = {"allowed": None, "why": f"the site answered the tool with HTTP {e.code}; a browser may still get it"}
    except Exception as e:                        # noqa: BLE001 (network errors of every kind)
        return {"allowed": None, "why": f"couldn't reach the site ({type(e).__name__})"}
    _policies[url] = got
    return got


_BLOCKS = re.compile(r"<(script|iframe|frame|frameset|object|embed|applet|portal)\b.*?</\1\s*>", re.I | re.S)
_SINGLE = re.compile(r"<(script|iframe|frame|object|embed|applet|base|portal)\b[^>]*>", re.I)
_HANDLER = re.compile(r"""\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_JS_URL = re.compile(r"""(\s(?:href|src|action|formaction|xlink:href)\s*=\s*["']?)\s*javascript:[^"'\s>]*""", re.I)
_META = re.compile(r"""<meta\b[^>]*http-equiv\s*=\s*["']?(?:refresh|content-security-policy)["']?[^>]*>""", re.I)
_LAZY = re.compile(r"""<img\b[^>]*>""", re.I)


def _lazy_images(tag: str) -> str:
    """Images that only appear once a script copies data-src into src: do that copying here."""
    m = re.search(r"""\sdata-(?:lazy-)?src\s*=\s*["']([^"']+)["']""", tag, re.I)
    if not m or re.search(r"""\ssrc\s*=\s*["'](?!data:)""", tag, re.I):
        return tag
    tag = re.sub(r"""\ssrc\s*=\s*["']data:[^"']*["']""", "", tag, flags=re.I)
    return tag[:4] + f' src="{m.group(1)}"' + tag[4:]


def clean(html: str, base_url: str) -> str:
    """The page with everything that could run taken out, and a <base> so its links, styles and images still point
    at the site."""
    for pattern in (_BLOCKS, _SINGLE, _META):
        html = pattern.sub("", html)
    html = _HANDLER.sub("", html)
    html = _JS_URL.sub(r"\1#", html)
    html = _LAZY.sub(lambda m: _lazy_images(m.group(0)), html)
    base = base_url.replace('"', "%22")
    head = (f'<base href="{base}"><meta name="referrer" content="no-referrer">'
            '<meta name="robots" content="noindex">')
    m = re.search(r"<head\b[^>]*>", html, re.I)
    return html[:m.end()] + head + html[m.end():] if m else head + html


def path_for(item_id: int) -> Path:
    return SNAP_DIR / f"{int(item_id)}.html"


def snapshot(item_id: int, url: str) -> tuple[Path | None, str]:
    """The snapshot file for an adjacent item, fetching the page the first time. (path, "") or (None, why not)."""
    path = path_for(item_id)
    if path.exists():
        return path, ""
    polite.wait(url)
    try:
        with urllib.request.urlopen(_request(url), timeout=30) as r:
            if "html" not in (r.headers.get("Content-Type") or "html"):
                return None, "the link isn't a web page (" + (r.headers.get("Content-Type") or "?") + ")"
            text = r.read(MAX_BYTES).decode(r.headers.get_content_charset() or "utf-8", "replace")
            final = r.geturl()
    except urllib.error.HTTPError as e:
        return None, f"the site refused the tool (HTTP {e.code}); open it in a new window instead"
    except Exception as e:                        # noqa: BLE001
        return None, f"couldn't fetch the page ({type(e).__name__})"
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(clean(text, final), encoding="utf-8")
    return path, ""
