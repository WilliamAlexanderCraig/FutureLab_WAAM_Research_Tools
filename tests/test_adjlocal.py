"""The research agent on a local LLM: reading DuckDuckGo's results page, which searches run for which field, that
picks can only point at search results, saving a local lookup, and loading the model once per run. Nothing is
sent to LM Studio, OpenAlex or DuckDuckGo: those calls are faked."""

import json
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from defecttool import adjacent as adj, adjlocal as al, db
from defecttool.vocab import Vocab

MODEL = "qwen/qwen4-35b-a3b"

DDG_PAGE = """<div class="result"><h2><a rel="nofollow" class="result__a" href="https://patents.google.com/patent/US1A/en">Weld &amp; <b>eddy</b> probe</a></h2>
<a class="result__snippet" href="https://patents.google.com/patent/US1A/en">Detects <b>cracks</b> in welds.</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.iso.org%2Fstandard%2F1.html&amp;rut=x">ISO 1</a>
<a class="result__snippet" href="#">A standard.</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">An advert</a></div>"""


def paper(i):
    return {"url": f"https://doi.org/10.1/p{i}", "title": f"Paper {i}", "page_age": "2024", "venue": "J", "text": f"abstract {i}",
            "via": "OpenAlex"}


def web(i):
    return {"url": f"https://example.org/w{i}", "title": f"Page {i}", "page_age": None, "venue": "example.org", "text": "",
            "via": "DuckDuckGo"}


class FakeLLM:
    """Answers the query step, then picks results 2 and 1 (and 2 again, which is dropped)."""
    def __init__(self):
        self.calls = []

    def __call__(self, model, system, user, schema):
        self.calls.append({"system": system, "user": user, "schema": schema})
        if "paper_queries" in schema["properties"]:
            return json.dumps({"paper_queries": ["eddy current weld"], "web_queries": ["eddy current weld patent"]}), {}
        it = lambda n: {"source_number": n, "title": f"T{n}", "kind": "paper", "year": 2024, "source": "J", "summary": "S",
                        "relevance": "R", "methods": ["eddy current"], "defects": [], "materials": [], "processes": []}
        return json.dumps({"items": [it(2), it(1), it(2)]}), {}


class Searching(unittest.TestCase):
    def test_reads_duckduckgo_results(self):
        got = al.parse_ddg(DDG_PAGE)
        self.assertEqual([g["url"] for g in got], ["https://patents.google.com/patent/US1A/en", "https://www.iso.org/standard/1.html"])
        self.assertEqual(got[0]["title"], "Weld & eddy probe")                    # tags and entities gone
        self.assertEqual(got[0]["text"], "Detects cracks in welds.")

    def test_a_refusal_pauses_duckduckgo(self):
        class Page:
            def __init__(self, text): self.text = text
            def read(self): return self.text.encode()
            def __enter__(self): return self
            def __exit__(self, *a): pass
        opened = []
        def urlopen(req, timeout=None):
            opened.append(req.full_url); return Page("<html>anomaly detected</html>")
        with mock.patch.object(al.urllib.request, "urlopen", side_effect=urlopen), mock.patch.object(al.polite, "wait"), \
                mock.patch.object(al, "_ddg_blocked_until", 0.0):
            self.assertEqual(al.duckduckgo("a", log=lambda *_: None), [])
            self.assertEqual(al.duckduckgo("b", log=lambda *_: None), [])
        self.assertEqual(len(opened), 1)                                           # the second never asked

    def test_brave_results_and_a_used_up_quota(self):
        body = {"web": {"results": [{"title": "Weld <strong>eddy</strong> probe", "url": "https://patents.google.com/patent/US1A/en",
                                     "description": "Detects <strong>cracks</strong>.", "page_age": "2019-05-01T00:00:00",
                                     "profile": {"name": "Google Patents"}}, {"title": "x", "url": "ftp://nope"}]}}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, *a): return json.dumps(body).encode()
        sent = []
        def ok(req, timeout=None):
            sent.append(req); return Resp()
        def limited(req, timeout=None):
            sent.append(req)
            raise al.urllib.error.HTTPError(req.full_url, 429, "limit", {"X-RateLimit-Reset": "1, 3600"}, None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(al, "BRAVE_USAGE", pathlib.Path(d) / "u.json"), \
                mock.patch.object(al, "brave_key", return_value="k" * 20), mock.patch.object(al.polite, "wait"), \
                mock.patch.object(al, "_brave_blocked_until", 0.0):
            with mock.patch.object(al.urllib.request, "urlopen", side_effect=ok):
                got = al.web("eddy", log=lambda *_: None)
            self.assertEqual(sent[0].get_header("X-subscription-token"), "k" * 20)
            self.assertEqual([(g["title"], g["text"], g["page_age"], g["venue"]) for g in got],
                             [("Weld eddy probe", "Detects cracks.", "2019-05-01", "Google Patents")])
            self.assertEqual(al.brave_this_month(), 1)
            with mock.patch.object(al.urllib.request, "urlopen", side_effect=limited):
                self.assertEqual(al.brave("a", log=lambda *_: None), [])
                self.assertEqual(al.brave("b", log=lambda *_: None), [])         # paused: not asked again
            self.assertEqual(len(sent), 2)
            self.assertEqual(al.brave_this_month(), 1)                            # refused queries aren't counted

    def test_without_a_key_the_web_is_duckduckgo(self):
        with mock.patch.object(al, "brave_key", return_value=None), \
                mock.patch.object(al, "duckduckgo", return_value=["d"]) as d, mock.patch.object(al, "brave") as b:
            self.assertEqual(al.web("q"), ["d"])
        b.assert_not_called()

    def test_is_local(self):
        self.assertTrue(al.is_local(MODEL))
        self.assertFalse(al.is_local("claude-haiku-5-5"))
        self.assertFalse(al.is_local(None))
        self.assertEqual(adj.estimate(8, MODEL), 0.0)

    def run_research(self, field, kind="any", known=(), exclude=None):
        llm = FakeLLM()
        oa = mock.patch.object(al, "openalex", side_effect=lambda q: [paper(1), paper(2)])
        dd = mock.patch.object(al, "web", side_effect=lambda q, log=None: [web(1), paper(1)])
        with mock.patch.object(al.localllm, "complete", side_effect=llm), oa as o, dd as d:
            out = al.research("eddy current", field, kind, 5, MODEL, adj.KINDS, "help", set(known), adj.norm_url,
                              log=lambda *_: None, exclude=exclude)
        return out, llm, o, d

    def test_picks_point_only_at_results(self):
        (text, sources, items, searches), llm, o, d = self.run_research("Welding technology")
        self.assertEqual([s["url"] for s in sources], ["https://doi.org/10.1/p1", "https://doi.org/10.1/p2",
                                                       "https://example.org/w1"])          # the same paper twice: once
        enum = llm.calls[1]["schema"]["properties"]["items"]["items"]["properties"]["source_number"]["enum"]
        self.assertEqual(enum, [1, 2, 3])                                           # only numbers on the list
        self.assertEqual([i["source_number"] for i in items], [2, 1])               # a repeated pick counts once
        self.assertEqual(sources[0]["cited"], ["abstract 1"])
        self.assertEqual(searches, 2)
        self.assertIn("eddy current weld", text)

    def test_patents_skip_openalex_and_stay_on_google_patents(self):
        _, _, o, d = self.run_research("Patents")
        o.assert_not_called()
        self.assertEqual(d.call_args[0][0], "eddy current weld patent site:patents.google.com")

    def test_papers_only_skip_the_web(self):
        _, _, o, d = self.run_research("Welding technology", kind="paper")
        d.assert_not_called()

    def test_known_links_and_titles_are_left_out(self):
        (_, sources, _, _), _, _, _ = self.run_research("Welding technology", known={"doi.org/10.1/p1"}, exclude=["Page 1"])
        self.assertEqual([s["title"] for s in sources], ["Paper 2"])


class LocalLookup(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.tmp = tempfile.TemporaryDirectory()
        for target, value in ((adj, "SETTINGS_FILE"), ):
            p = mock.patch.object(target, value, pathlib.Path(self.tmp.name) / "settings.json"); p.start(); self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.loaded = ["prism-ml/bonsai-27b"]
        self.events = []

        def status():
            return {"reachable": True, "loaded": [{"id": m, "context": 65536} for m in self.loaded], "available": []}

        def use(model_id, log=print, context=None):
            self.events.append(f"load {model_id}"); self.loaded[:] = [model_id]; return {"id": model_id, "context": 65536}
        for name, fn in (("status", status), ("use_model", use)):
            p = mock.patch.object(al.localllm, name, side_effect=fn); p.start(); self.addCleanup(p.stop)

    def fake_research(self, items=None):
        sources = [{"url": "https://doi.org/10.1/p1", "title": "Paper 1", "page_age": "2024", "cited": ["abstract"]}]
        items = [{"source_number": 1, "title": "Paper 1", "kind": "paper", "year": 2024, "source": "J", "summary": "S",
                  "relevance": "R", "methods": ["eddy current"], "defects": [], "materials": [], "processes": []}] if items is None else items
        return mock.patch.object(al, "research", return_value=("Local search", sources, items, 2))

    def test_lookup_saves_free_items_from_the_search(self):
        sid = adj.save_search(self.con, "eddy current", "Welding technology", model=MODEL)
        with self.fake_research():
            got = adj.lookup(self.con, "eddy current", "Welding technology", model=MODEL, log=lambda *_: None, search_id=sid)
        self.assertEqual((got["added"], got["cost"]), (1, 0.0))
        row = self.con.execute("SELECT * FROM adjacent_items").fetchone()
        self.assertEqual((row["status"], row["added_by"], row["url"]), ("verified", "local search (qwen4-35b-a3b)", "https://doi.org/10.1/p1"))
        lk = self.con.execute("SELECT * FROM adjacent_lookups").fetchone()
        self.assertEqual((lk["model"], lk["cost_usd"], lk["searches"]), (MODEL, 0, 2))
        self.assertEqual(self.con.execute("SELECT runs FROM adjacent_searches").fetchone()[0], 1)

    def test_a_failed_model_records_nothing(self):
        sid = adj.save_search(self.con, "eddy current", "Welding technology")
        with mock.patch.object(al, "research", return_value=("", [], None, 1)):
            adj.lookup(self.con, "eddy current", "Welding technology", model=MODEL, log=lambda *_: None, search_id=sid)
        self.assertEqual(self.con.execute("SELECT count(*) FROM adjacent_lookups").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT runs FROM adjacent_searches").fetchone()[0], 0)   # still least explored

    def test_a_run_loads_the_model_once_and_puts_back_the_old_one(self):
        adj.save_settings(model=MODEL)
        for i in range(3):
            adj.save_search(self.con, f"topic {i}", "Welding technology")
        with self.fake_research(), mock.patch.object(al.localllm, "restore",
                                                      side_effect=lambda prev, log=print: self.events.append(f"restore {prev[0]['id']}")):
            got = adj.run_searches(self.con, budget=0.0, log=lambda *_: None)    # free, so a $0 limit doesn't stop it
        self.assertEqual(got["run"], 3)
        self.assertEqual(self.events, [f"load {MODEL}", "restore prism-ml/bonsai-27b"])

    def test_settings_take_local_models_only_by_name(self):
        self.assertEqual(adj.save_settings(model=MODEL)["model"], MODEL)
        self.assertEqual(adj.save_settings(model="claude-sonnet-5-5")["model"], "claude-sonnet-5-5")
        with self.assertRaises(ValueError):
            adj.save_settings(model="claude-made-up")


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Page(unittest.TestCase):
    def test_page_with_a_local_agent(self):
        from defecttool.web import app
        with tempfile.TemporaryDirectory() as d, mock.patch.object(adj, "SETTINGS_FILE", pathlib.Path(d) / "s.json"), \
                mock.patch.object(al, "on_disk", return_value=[{"id": MODEL, "gb": 37.0, "loaded": True}]), \
                mock.patch.object(al, "parallel_slots", return_value=4):
            adj.save_settings(model=MODEL)
            page = app.test_client().get("/adjacent").get_data(as_text=True)
        self.assertIn("free, local", page)
        self.assertIn(f'<option value="{MODEL}" selected>', page)
        self.assertIn('const cost = "Free with qwen4-35b-a3b (local)."', page)
        self.assertIn("Searches at once", page)

    def test_saving_the_brave_key(self):
        from defecttool import finders
        from defecttool.web import app
        c = app.test_client()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(adj, "SETTINGS_FILE", pathlib.Path(d) / "s.json"), \
                mock.patch.object(finders, "set_env") as set_env:
            self.assertEqual(c.post("/adjacent/settings", data={"brave_key": "BSA" + "x" * 20}).status_code, 200)
            set_env.assert_called_once_with("BRAVE_API_KEY", "BSA" + "x" * 20)
            self.assertEqual(c.post("/adjacent/settings", data={"brave_key": "not a key!"}).status_code, 400)
            c.post("/adjacent/settings", data={"brave_remove": "1"})
            self.assertEqual(set_env.call_args[0], ("BRAVE_API_KEY", None))


if __name__ == "__main__":
    unittest.main()


class Parallel(unittest.TestCase):
    """Saved searches several at a time, on a database file (each search gets its own connection)."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = pathlib.Path(self.tmp.name)
        self.con = db.connect(d / "t.db")
        db.init(self.con, Vocab.load())
        p = mock.patch.object(adj, "SETTINGS_FILE", d / "settings.json"); p.start(); self.addCleanup(p.stop)

    def test_several_at_a_time_in_least_explored_order(self):
        import threading, time
        ids = [adj.save_search(self.con, f"topic {i}", "Welding technology") for i in range(5)]
        self.con.execute("UPDATE adjacent_searches SET runs = 1 WHERE id = ?", (ids[0],)); self.con.commit()
        lock, now, peak, started = threading.Lock(), [0], [0], []

        def fake(con, topic, field, kind, n, model, log, search_id):
            with lock:
                started.append(topic); now[0] += 1; peak[0] = max(peak[0], now[0])
            time.sleep(0.15)
            self.assertIsNot(con, self.con)                                     # a connection of its own
            con.execute("UPDATE adjacent_searches SET runs = runs + 1 WHERE id = ?", (search_id,)); con.commit()
            with lock:
                now[0] -= 1
            return {"added": 2}
        with mock.patch.object(adj, "lookup", side_effect=fake):
            got = adj.run_searches(self.con, ids=ids, log=lambda *_: None, model="claude-haiku-5-5", parallel=3)
        self.assertEqual((got["run"], got["added"], got["skipped"]), (5, 10, 0))
        self.assertEqual(peak[0], 3)
        self.assertEqual(set(started[:3]), {"topic 1", "topic 2", "topic 3"})   # started together; the one run before waits
        self.assertEqual(started[-1], "topic 0")

    def test_the_daily_limit_counts_searches_still_running(self):
        ids = [adj.save_search(self.con, f"topic {i}", "Patents") for i in range(4)]
        e = adj.estimate(8, "claude-haiku-5-5")
        with mock.patch.object(adj, "lookup", return_value={"added": 0}) as lk:
            got = adj.run_searches(self.con, ids=ids, budget=e * 2.5, log=lambda *_: None, model="claude-haiku-5-5", parallel=4)
        self.assertEqual((lk.call_count, got["skipped"]), (2, 2))

    def test_the_same_link_from_two_searches_is_saved_once(self):
        ids = [adj.save_search(self.con, f"topic {i}", "Welding technology") for i in range(2)]
        sources = [{"url": "https://doi.org/10.1/same", "title": "Same", "page_age": None, "cited": []}]
        items = [{"source_number": 1, "title": "Same", "kind": "paper", "year": 0, "source": "", "summary": "",
                  "relevance": "", "methods": [], "defects": [], "materials": [], "processes": []}]
        with mock.patch.object(al, "research", return_value=("w", sources, items, 1)), \
                mock.patch.object(al, "ensure", return_value=True), mock.patch.object(al, "holding", return_value=__import__("contextlib").nullcontext()):
            got = adj.run_searches(self.con, ids=ids, log=lambda *_: None, model=MODEL, parallel=2)
        self.assertEqual(got["added"], 1)
        self.assertEqual(self.con.execute("SELECT count(*) FROM adjacent_items").fetchone()[0], 1)

    def test_setting_is_clamped(self):
        self.assertEqual(adj.save_settings(parallel=99)["parallel"], adj.MAX_PARALLEL)
        self.assertEqual(adj.save_settings(parallel=0)["parallel"], 1)
