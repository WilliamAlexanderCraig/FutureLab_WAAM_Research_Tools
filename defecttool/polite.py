"""A shared, thread-safe pace for each web host, so parallel lookups stay polite.

Every request to the network calls wait(url) first. Requests to the same host are spaced at least that host's
interval apart, however many threads are running; requests to different hosts don't wait for each other.
So running in parallel helps mostly by overlapping work on different sites (OpenAlex lookups while a
repository download is in progress, and so on).
"""

from __future__ import annotations

import threading
import time
import urllib.parse

INTERVALS = {                       # seconds between requests to one host
    "api.openalex.org": 0.12,       # OpenAlex allows 10 a second
    "api.crossref.org": 0.25,       # Crossref's public pool: a few a second
    "api.semanticscholar.org": 1.1,  # Semantic Scholar without a key: about one a second, shared
    "export.arxiv.org": 3.0,        # arXiv asks for one every three seconds
    "api.elsevier.com": 0.25,       # Elsevier allows several a second per key
    "api.wiley.com": 0.4,           # Wiley TDM: at most 3 a second
    "api.core.ac.uk": 2.1,          # CORE's free tier: about 5 requests every 10 seconds
}
DEFAULT = 1.0                       # any other site (publisher, repository): one request a second

_lock = threading.Lock()
_next: dict[str, float] = {}


def wait(url: str) -> None:
    host = urllib.parse.urlparse(url).netloc.lower()
    interval = INTERVALS.get(host, DEFAULT)
    with _lock:
        now = time.monotonic()
        slot = max(now, _next.get(host, 0.0))
        if slot - now > 60:          # a reservation far ahead (a clock jump after sleep): start afresh
            slot = now
        _next[host] = slot + interval
    if slot > now:
        time.sleep(slot - now)
