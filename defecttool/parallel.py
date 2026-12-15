"""Run network work in threads with a single database writer, and survive the internet dropping out.

Used by the reference lookups, the free-copy check and the publisher APIs. Compared with a plain thread pool:
  - Stop works within a second, even while a download hangs: hung threads are left behind and their results
    ignored, never waited for.
  - An item that runs longer than item_timeout (default 3 min) is given up on, and nothing is saved for it.
  - Losing the internet doesn't turn into wrong answers. Without a connection every lookup "fails" and would be
    saved as "no DOI" or "no free copy". So a negative result is only saved after a quick check that the internet
    is up; if it isn't, the item goes back in the queue and the run pauses ("Internet connection lost: waiting")
    until the connection returns, or Stop is pressed.
"""

from __future__ import annotations

import collections
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

PROBES = ("https://api.openalex.org/", "https://api.crossref.org/")
ITEM_TIMEOUT = 180
MAX_REQUEUES = 3          # an item put back this often (offline each time) is reported as an error instead

_online = {"at": 0.0, "up": True}
_online_lock = threading.Lock()


class NetworkDown(Exception):
    """The internet (or the service) couldn't be reached: the item wasn't really tried."""


def online(max_age: float = 10.0) -> bool:
    """Is the internet up? Any answer from either probe counts (even an error page); remembered for max_age s."""
    with _online_lock:
        if time.monotonic() - _online["at"] < max_age:
            return _online["up"]
    up = False
    for url in PROBES:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=8):
                up = True
        except urllib.error.HTTPError:
            up = True                     # the server answered: the connection works
        except Exception:
            continue
        if up:
            break
    with _online_lock:
        _online.update(at=time.monotonic(), up=up)
    return up


def _sleep(seconds: float, should_stop) -> bool:
    """Sleep, waking every second to check Stop. True if stopped."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if should_stop and should_stop():
            return True
        time.sleep(min(1.0, max(0.0, end - time.monotonic())))
    return bool(should_stop and should_stop())


def run(items: list, work, on_result, *, workers: int, log=print, should_stop=None, is_negative=None,
        item_timeout: float = ITEM_TIMEOUT, pause_after: int = 3, online_check=None) -> dict:
    """Call work(item) in up to `workers` threads, and on_result(item, result) on this thread for each one that
    finishes (result is the exception if work raised; a TimeoutError if it ran too long). on_result may return
    "stop" to end the run. is_negative(result): True for answers that a dropped connection would also produce.
    Returns {"stopped": items not done, "abandoned": items given up on}."""
    online_check = online_check or (lambda max_age=10.0: online(max_age))
    pending = collections.deque(items)
    running: dict = {}
    requeues: collections.Counter = collections.Counter()
    offline_in_a_row = 0
    stats = {"stopped": 0, "abandoned": 0}
    pool = ThreadPoolExecutor(max_workers=workers + 16)    # spare threads, in case some hang and are left behind
    stopped = False
    try:
        while pending or running:
            if should_stop and should_stop():
                stopped = True
                break
            while pending and len(running) < workers:
                item = pending.popleft()
                running[pool.submit(work, item)] = (item, time.monotonic())
            done, _ = wait(list(running), timeout=1.0, return_when=FIRST_COMPLETED)
            for fut in done:
                if stopped:
                    break                                    # left in `running`: counted as not done
                item, _ = running.pop(fut)
                try:
                    res = fut.result()
                    offline = res is not None and is_negative is not None and is_negative(res) and not online_check()
                except NetworkDown as e:
                    res, offline = e, True
                except Exception as e:                       # passed on; the caller logs it
                    res, offline = e, False
                if offline and requeues[id(item)] < MAX_REQUEUES:
                    requeues[id(item)] += 1
                    pending.appendleft(item)                 # not really tried: again once we're back online
                    offline_in_a_row += 1
                    continue
                if offline:
                    res = NetworkDown("couldn't reach the service (tried several times)")
                offline_in_a_row = 0
                if on_result(item, res) == "stop":
                    stopped = True
            if stopped:
                break
            now = time.monotonic()
            for fut, (item, started) in list(running.items()):
                if now - started > item_timeout:              # hung (a server that never answers): give up on it
                    running.pop(fut)
                    stats["abandoned"] += 1
                    if on_result(item, TimeoutError(f"no answer after {int(item_timeout)} s")) == "stop":
                        stopped = True
            if offline_in_a_row >= pause_after and not online_check(max_age=0):
                log("Internet connection lost: waiting for it to come back (press Stop to end; nothing is lost)")
                while not online_check(max_age=0):
                    if _sleep(15, should_stop):
                        stopped = True
                        break
                if stopped:
                    break
                log("Back online: carrying on")
            if offline_in_a_row >= pause_after:
                offline_in_a_row = 0
    finally:
        pool.shutdown(wait=False, cancel_futures=True)       # never wait for a hung thread
    if stopped:
        stats["stopped"] = len(pending) + len(running)
    return stats
