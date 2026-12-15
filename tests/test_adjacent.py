"""Research adjacent fields: links, saving and checking items, the lookup flow, and that nothing else is touched."""

import json
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from defecttool import adjacent as adj, db
from defecttool.vocab import Vocab

SOURCES = [{"url": "https://patents.google.com/patent/US4024522", "title": "Acoustic emission system for welding flaw detection",
            "page_age": None, "cited": ["detects flaws as they are made, not after the fact"]},
           {"url": "https://www.example.org/news/eddy", "title": "Eddy current probe news", "page_age": "2024", "cited": []}]


def item(n, **kw):
    base = {"source_number": n, "title": "Acoustic emission system for welding flaw detection", "kind": "paper", "year": 1977,
            "source": "USPTO", "summary": "Listens for flaws forming during welding.", "relevance": "Could listen between layers.",
            "methods": ["acoustic emission"], "defects": ["cracking"], "materials": [], "processes": ["arc welding"]}
    return base | kw


class Links(unittest.TestCase):
    def test_norm_url(self):
        self.assertEqual(adj.norm_url("https://www.Example.org/a/?utm_source=x&id=3"), "example.org/a?id=3")
        self.assertEqual(adj.norm_url("http://example.org/a/"), adj.norm_url("https://example.org/a"))

    def test_kind_follows_the_link(self):
        self.assertEqual(adj.kind_from_url("https://patents.google.com/patent/US1", "paper"), "patent")
        self.assertEqual(adj.kind_from_url("https://www.iso.org/standard/12345.html", "web page"), "standard")
        self.assertEqual(adj.kind_from_url("https://example.org/x", "news"), "news")


class Store(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())

    def counts(self):
        tables = ["papers", "examples", "facts", "evidence", "pile", "terms", "relevance", "cause_links", "causal_relations",
                  "consequence_items", "refs", "equipment"]
        return {t: self.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}

    def test_save_checks_links_and_skips_duplicates(self):
        added, dup, flagged = adj.save_items(self.con, None, [item(1), item(7, title="Made up")], SOURCES, "Patents")
        self.assertEqual((added, dup, flagged), (2, 0, 1))
        rows = self.con.execute("SELECT * FROM adjacent_items ORDER BY id").fetchall()
        self.assertEqual((rows[0]["kind"], rows[0]["status"], rows[0]["url"]), ("patent", "verified", SOURCES[0]["url"]))
        self.assertEqual(json.loads(rows[0]["evidence"]), SOURCES[0]["cited"])
        self.assertEqual((rows[1]["status"], rows[1]["url"]), ("flagged", None))
        self.assertEqual(adj.save_items(self.con, None, [item(1)], SOURCES, "Patents"), (0, 1, 0))

    def test_by_hand(self):
        adj.add_by_hand(self.con, "ISO/ASTM 52900", "https://www.iso.org/standard/74514.html", "standard", "Standards", 2021, "terms")
        with self.assertRaises(ValueError):
            adj.add_by_hand(self.con, "Again", "https://iso.org/standard/74514.html/", "standard", "Standards", None, "")
        with self.assertRaises(ValueError):
            adj.add_by_hand(self.con, " ", "", "paper", "Other", None, "")

    def test_lookup_stores_items_and_touches_nothing_else(self):
        before = self.counts()
        reply = (json.dumps({"items": [item(1), item(2, title="Eddy current probe news", kind="news")]}),
                 {"extractor": "test", "cost_usd": 0.002}, "$0.002")
        with mock.patch.object(adj.ex, "has_credentials", return_value=True), \
                mock.patch.object(adj, "research", return_value=("write-up", SOURCES, 0.05, 3)), \
                mock.patch.object(adj.vis, "_claude_reply", return_value=reply):
            got = adj.lookup(self.con, "crack detection during welding", "Patents", log=lambda *_: None)
        self.assertEqual((got["added"], got["flagged"]), (2, 0))
        lk = self.con.execute("SELECT * FROM adjacent_lookups").fetchone()
        self.assertEqual((lk["topic"], lk["searches"], lk["added"]), ("crack detection during welding", 3, 2))
        self.assertAlmostEqual(lk["cost_usd"], 0.052, places=3)
        self.assertEqual(self.counts(), before)                      # the main database is untouched


class Research(unittest.TestCase):
    def test_collects_sources_and_continues_a_paused_turn(self):
        result = NS(type="web_search_tool_result", content=[NS(url="https://a.org/1", title="A", page_age="2023")])
        text = NS(type="text", text="Found A.", citations=[NS(url="https://a.org/1", title="A", cited_text="A says so")])
        usage = NS(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                   server_tool_use=NS(web_search_requests=2))
        msgs = [NS(content=[result], stop_reason="pause_turn", usage=usage, model="claude-haiku-5-5"),
                NS(content=[text], stop_reason="end_turn", usage=usage, model="claude-haiku-5-5")]
        calls = []

        class Stream:
            def __init__(self, **kw):
                calls.append(kw)
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def get_final_message(self):
                return msgs[len(calls) - 1]
        client = NS(messages=NS(stream=lambda **kw: Stream(**kw)))
        with mock.patch.object(adj.ex, "client", return_value=client):
            text_out, sources, cost, searches = adj.research("topic", "Patents", "any", 5, "claude-haiku-5-5", log=lambda *_: None)
        self.assertEqual(len(calls), 2)                              # the paused turn was sent back
        self.assertEqual(calls[1]["messages"][-1]["role"], "assistant")
        self.assertEqual(calls[0]["tools"][0]["type"], "web_search_20250305")
        self.assertEqual(text_out, "Found A.")
        self.assertEqual(sources, [{"url": "https://a.org/1", "title": "A", "page_age": "2023", "cited": ["A says so"]}])
        self.assertEqual(searches, 4)
        self.assertGreater(cost, 0.04)

    def test_larger_models_use_dynamic_filtering(self):
        self.assertEqual(adj._search_tool("claude-sonnet-5-5")["type"], "web_search_20260209")


class Agent(unittest.TestCase):
    """Saved searches, the daily limit, steering and the exploring step."""
    def setUp(self):
        import tempfile, pathlib
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(adj, "SETTINGS_FILE", pathlib.Path(self.tmp.name) / "settings.json")
        p.start(); self.addCleanup(p.stop); self.addCleanup(self.tmp.cleanup)

    def fake_lookup(self, cost=0.05):
        def run(con, topic, field, kind="any", n=8, model=adj.DEFAULT_MODEL, log=print, search_id=None):
            today = __import__("datetime").date.today().isoformat()
            with con:
                con.execute("INSERT INTO adjacent_lookups (topic, field, kind, model, searches, cost_usd, added, run_on, search_id) "
                            "VALUES (?, ?, ?, ?, 3, ?, 1, ?, ?)", (topic, field, kind, model, cost, today, search_id))
                if search_id:
                    con.execute("UPDATE adjacent_searches SET last_run = ?, runs = coalesce(runs, 0) + 1 WHERE id = ?", (today, search_id))
            return {"added": 1}
        return mock.patch.object(adj, "lookup", side_effect=run)

    def test_saved_searches_and_due(self):
        import datetime
        a = adj.save_search(self.con, "eddy current crack DED", "Other metal AM", every_days=7)
        self.assertEqual(adj.save_search(self.con, "Eddy current crack DED ", "Other metal AM"), a)   # no duplicate
        b = adj.save_search(self.con, "barkhausen noise weld", "Welding technology", every_days=3)
        today = datetime.date(2026, 12, 3)
        self.assertEqual({s["id"] for s in adj.due_searches(self.con, today)}, {a, b})            # never run
        self.con.execute("UPDATE adjacent_searches SET last_run = '2026-12-01'")
        self.assertEqual([s["id"] for s in adj.due_searches(self.con, today)], [])
        self.assertEqual([s["id"] for s in adj.due_searches(self.con, datetime.date(2026, 12, 4))], [b])
        self.con.execute("UPDATE adjacent_searches SET active = 0 WHERE id = ?", (b,))
        self.assertEqual([s["id"] for s in adj.due_searches(self.con, datetime.date(2026, 12, 30))], [a])   # inactive skipped

    def test_run_stops_at_the_daily_limit(self):
        for i in range(4):
            adj.save_search(self.con, f"topic {i}", "Patents")
        e = adj.estimate(8, adj.DEFAULT_MODEL)
        with self.fake_lookup(cost=e):                       # each search costs what it was estimated to
            got = adj.run_searches(self.con, budget=e * 2.5, log=lambda *_: None)
        self.assertEqual((got["run"], got["skipped"]), (2, 2))
        self.assertLessEqual(adj.spent_today(self.con), e * 2.5)

    def test_least_explored_first(self):
        ids = [adj.save_search(self.con, f"topic {i}", "Patents") for i in range(4)]
        self.con.execute("UPDATE adjacent_searches SET runs = 2, added_total = 5, last_run = '2026-11-01' WHERE id = ?", (ids[0],))
        self.con.execute("UPDATE adjacent_searches SET runs = 1, added_total = 9, last_run = '2026-11-20' WHERE id = ?", (ids[1],))
        self.con.execute("UPDATE adjacent_searches SET runs = 1, added_total = 2, last_run = '2026-11-25' WHERE id = ?", (ids[2],))
        self.con.execute("UPDATE adjacent_searches SET active = 0 WHERE id = ?", (ids[3],))
        rows = [dict(r) for r in self.con.execute("SELECT * FROM adjacent_searches")]
        self.assertEqual([r["id"] for r in sorted(rows, key=adj.least_explored)], [ids[2], ids[1], ids[0], ids[3]])
        order = []
        with self.fake_lookup() as fake:
            fake.side_effect = (lambda f: lambda con, topic, *a, **k: (order.append(topic), f(con, topic, *a, **k))[1])(fake.side_effect)
            adj.run_searches(self.con, ids=ids[:3], log=lambda *_: None)
        self.assertEqual(order, ["topic 2", "topic 1", "topic 0"])       # run in that order too

    def test_settings_are_clamped(self):
        st = adj.save_settings(auto=True, daily_budget=500, topics_per_cycle=40, direction="  stress sensing  ")
        self.assertEqual((st["auto"], st["daily_budget"], st["topics_per_cycle"], st["direction"]), (True, 50.0, 10, "stress sensing"))
        self.assertEqual(adj.load_settings()["direction"], "stress sensing")

    def test_steering_uses_direction_and_marks(self):
        self.assertIn("residual", adj.steering(self.con))                     # project summary when no direction
        adj.save_settings(direction="Magnetic sensing of stress in steel walls")
        adj.save_items(self.con, None, [item(1), item(2, title="Eddy current probe news", kind="news")], SOURCES, "Patents")
        self.con.execute("UPDATE adjacent_items SET rating = 1 WHERE title LIKE 'Acoustic%'")
        self.con.execute("UPDATE adjacent_items SET rating = -1 WHERE title LIKE 'Eddy%'")
        s = adj.steering(self.con)
        self.assertIn("Magnetic sensing", s)
        self.assertIn("useful (find more like these):\n- Acoustic emission", s)
        self.assertIn("not useful (steer away from these):\n- Eddy current", s)

    def test_explore_saves_agent_searches_and_runs_them(self):
        adj.save_settings(topics_per_cycle=2)
        topics = [{"topic": f"new topic {i}", "field": "Standards", "kind": "any", "why": "x"} for i in range(3)]
        with mock.patch.object(adj, "suggest_topics", return_value=topics), self.fake_lookup():
            got = adj.explore(self.con, budget=None, log=lambda *_: None)
        self.assertEqual(got["run"], 2)
        rows = self.con.execute("SELECT topic, origin, runs FROM adjacent_searches ORDER BY id").fetchall()
        self.assertEqual([(r["topic"], r["origin"], r["runs"]) for r in rows], [("new topic 0", "agent", 1), ("new topic 1", "agent", 1)])

    def test_suggestions_skip_used_topics(self):
        adj.save_search(self.con, "Old topic", "Patents")
        reply = (json.dumps({"topics": [{"topic": "old topic", "field": "Patents", "kind": "any", "why": ""},
                                        {"topic": "fresh", "field": "Patents", "kind": "patent", "why": ""},
                                        {"topic": "wrong field", "field": "Standards", "kind": "any", "why": ""}]}), {}, "")
        with mock.patch.object(adj.vis, "_claude_reply", return_value=reply) as call:
            got = adj.suggest_topics(self.con, ["Patents"], 2, log=lambda *_: None)
        self.assertEqual([t["topic"] for t in got], ["fresh"])
        self.assertIn("Research direction", call.call_args[0][0])


class Tick(unittest.TestCase):
    """The scheduler only starts work when the agent is on, nothing is running and today's limit allows it."""
    def run_tick(self, settings, due, spent=0.0, running=False):
        from defecttool import web
        jobs = {"x": {"action": "adjacent_run", "status": "running"}} if running else {}
        with mock.patch.object(adj, "load_settings", return_value=adj.DEFAULT_SETTINGS | settings), \
                mock.patch.object(adj, "spent_today", return_value=spent), \
                mock.patch.object(adj, "due_searches", return_value=due), \
                mock.patch.object(web, "JOBS", jobs), \
                mock.patch("defecttool.db.connect", return_value=mock.MagicMock()), \
                mock.patch.object(web, "start_internal_job", return_value={"id": "j1"}) as start:
            got = web._adjacent_tick()
        return got, start

    def test_off_does_nothing(self):
        got, start = self.run_tick({"auto": False}, [{"id": 1}])
        self.assertIsNone(got); start.assert_not_called()

    def test_runs_due_first(self):
        got, start = self.run_tick({"auto": True, "explore": True}, [{"id": 1}])
        self.assertEqual(got, "j1"); self.assertNotIn("explore", start.call_args[0][2])

    def test_explores_when_nothing_due(self):
        got, start = self.run_tick({"auto": True, "explore": True}, [])
        self.assertTrue(start.call_args[0][2]["explore"])
        got, start = self.run_tick({"auto": True, "explore": False}, [])
        self.assertIsNone(got)

    def test_limit_and_running_job_hold_it_back(self):
        self.assertIsNone(self.run_tick({"auto": True}, [{"id": 1}], spent=5.0)[0])
        self.assertIsNone(self.run_tick({"auto": True}, [{"id": 1}], running=True)[0])


class PowerSwitch(unittest.TestCase):
    """The big on/off button: off saves auto=False and stops agent runs in progress, but not other jobs."""
    def test_off_stops_agent_runs_and_on_turns_it_back_on(self):
        import pathlib, tempfile
        from defecttool import web
        jobs = {"run": {"action": "adjacent_run", "status": "running"},
                "waiting": {"action": "adjacent_run", "status": "queued"},
                "done": {"action": "adjacent_run", "status": "done"},
                "other": {"action": "similar_embed", "status": "running"}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(adj, "SETTINGS_FILE", pathlib.Path(d) / "s.json"), \
                mock.patch.object(web, "JOBS", jobs):
            adj.save_settings(auto=True)
            c = web.app.test_client()
            r = c.post("/adjacent/agent", data={"on": "0"}).get_json()
            self.assertEqual(r, {"auto": False, "stopped": 2})
            self.assertFalse(adj.load_settings()["auto"])
            self.assertTrue(jobs["run"]["stop"] and jobs["waiting"]["stop"])
            self.assertNotIn("stop", jobs["done"]); self.assertNotIn("stop", jobs["other"])
            r = c.post("/adjacent/agent", data={"on": "1"}).get_json()
            self.assertTrue(r["auto"]); self.assertTrue(adj.load_settings()["auto"])


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Views(unittest.TestCase):
    def test_page_and_estimate(self):
        from defecttool.web import app
        c = app.test_client()
        self.assertEqual(c.get("/adjacent").status_code, 200)
        self.assertEqual(c.get("/adjacent?field=Patents&q=crack&hidden=1").status_code, 200)
        e = c.get("/adjacent/estimate?count=8&model=claude-haiku-5-5").get_json()
        self.assertGreater(e["cost"], 0)
        self.assertEqual(c.get("/adjacent.csv").status_code, 200)
        page = c.get("/adjacent").get_data(as_text=True)
        self.assertIn("Research agent", page)
        self.assertIn("Research direction", page)
        self.assertIn("adjpowerbtn", page)


if __name__ == "__main__":
    unittest.main()
