"""The MCP link (mcpserver.py): the protocol, the read-only tools, and the cost check on starting jobs.
Everything runs on a temporary database and text folder; the explorer and Claude are faked."""
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, mcpserver as ms
from defecttool.vocab import Vocab


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        path = self.tmp / "defects.db"
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        with con:
            con.execute("INSERT INTO papers (slug, title, year, extracted) VALUES ('a-paper', 'Pores heard by a microphone', 2024, 1)")
            con.execute("INSERT INTO papers (slug, title, year, extracted) VALUES ('b-paper', 'Not read yet', 2020, 0)")
        con.close()
        (self.tmp / "text").mkdir()
        (self.tmp / "text" / "a-paper.txt").write_text(
            "=== PAGE 1 ===\nIntroduction to arc\nsound.\n=== PAGE 2 ===\nThe microphone heard the pores form.\n")
        self.patches = [mock.patch.object(ms, "DB_PATH", path), mock.patch.object(ms, "TEXT_DIR", self.tmp / "text"),
                        mock.patch.object(ms, "JOB_DIR", self.tmp / "jobs"),
                        mock.patch.object(ms, "explorer_running", lambda: False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def tool(self, name, **args):
        text, err = ms.call(name, args)
        return text if err else json.loads(text), err


class Protocol(Base):
    def rpc(self, method, params=None, mid=1):
        return ms.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})

    def test_initialize_agrees_a_version(self):
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["capabilities"])
        self.assertIn("estimate", r["instructions"])
        self.assertEqual(self.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"],
                         ms.PROTOCOLS[0])

    def test_tools_list_has_schemas_and_hints(self):
        tools = {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}
        self.assertIn("find_examples", tools)
        self.assertEqual(tools["get_paper"]["inputSchema"]["required"], ["slug"])
        self.assertTrue(tools["run_sql"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["start_job"]["annotations"]["readOnlyHint"])
        for t in tools.values():
            self.assertEqual(t["inputSchema"]["type"], "object")

    def test_notifications_get_no_reply_and_unknown_methods_an_error(self):
        self.assertIsNone(ms.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.rpc("nope/nothing")["error"]["code"], -32601)
        self.assertEqual(self.rpc("ping")["result"], {})

    def test_tool_errors_are_results_not_crashes(self):
        r = self.rpc("tools/call", {"name": "get_paper", "arguments": {}})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("slug", r["content"][0]["text"])
        r = self.rpc("tools/call", {"name": "get_paper", "arguments": {"slug": "a-paper", "colour": "red"}})["result"]
        self.assertIn("unknown argument", r["content"][0]["text"])

    def test_stdout_carries_only_the_protocol(self):
        """A module that prints during a tool must not corrupt the JSON-RPC stream."""
        def noisy():
            print("hello from a module")
            return {"ok": 1}
        ms.TOOLS["noisy"] = {"fn": noisy, "spec": {"name": "noisy", "inputSchema": {"properties": {}, "required": []}}}
        out, err = io.StringIO(), io.StringIO()
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "noisy", "arguments": {}}}]
        real = ms.sys.stdout
        try:
            with mock.patch.object(ms.sys, "stderr", err):
                ms.serve(io.StringIO("".join(json.dumps(m) + "\n" for m in msgs)), out)
        finally:
            ms.sys.stdout = real
            del ms.TOOLS["noisy"]
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(x)["id"] for x in lines], [1, 2])
        self.assertIn("hello from a module", err.getvalue())


class Reading(Base):
    def test_overview_counts(self):
        r, err = self.tool("overview")
        self.assertFalse(err)
        self.assertEqual((r["papers"], r["papers_extracted"]), (2, 1))
        self.assertFalse(r["explorer"]["running"])

    def test_search_papers(self):
        r, _ = self.tool("search_papers", query="microphone pores")
        self.assertEqual([p["slug"] for p in r["papers"]], ["a-paper"])
        self.assertTrue(r["papers"][0]["page"].endswith("/paper/a-paper"))

    def test_unknown_paper_suggests_close_ids(self):
        msg, err = self.tool("get_paper", slug="paper")
        self.assertTrue(err)
        self.assertIn("a-paper", msg)

    def test_names_match_in_any_case_or_by_alias(self):
        with ms.db() as con:
            name = con.execute("SELECT name FROM terms WHERE kind = 'defect' AND name = 'Porosity'").fetchone()[0]
            self.assertEqual(ms.canon(con, "defect", "porosity"), name)
            alias = con.execute("SELECT a.alias FROM term_aliases a JOIN terms t ON t.id = a.term_id "
                                "WHERE t.name = 'Porosity' LIMIT 1").fetchone()
            if alias:
                self.assertEqual(ms.canon(con, "defect", alias[0].upper()), "Porosity")
            with self.assertRaises(ms.ToolError) as e:
                ms.canon(con, "defect", "Porosityy")
            self.assertIn("Porosity", str(e.exception))

    def test_read_paper_text_by_page_and_by_words(self):
        r, _ = self.tool("read_paper_text", slug="a-paper", page=2)
        self.assertEqual(r["pages"][0]["page"], 2)
        r, _ = self.tool("read_paper_text", slug="a-paper", find="arc sound")   # across a line break
        self.assertEqual(r["found"][0]["page"], 1)
        msg, err = self.tool("read_paper_text", slug="b-paper")
        self.assertTrue(err)
        self.assertIn("no text", msg)

    def test_run_sql_reads_but_never_writes(self):
        r, err = self.tool("run_sql", sql="SELECT slug FROM papers WHERE year > ? ORDER BY slug", params=[2000])
        self.assertFalse(err)
        self.assertEqual(r["rows"], [["a-paper"], ["b-paper"]])
        for bad in ("DELETE FROM papers", "UPDATE papers SET year = 1", "DROP TABLE papers"):
            msg, err = self.tool("run_sql", sql=bad)
            self.assertTrue(err, bad)
        msg, err = self.tool("run_sql", sql="WITH x AS (SELECT 1) DELETE FROM papers")   # sneaks past the first word
        self.assertTrue(err)
        with ms.db() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM papers").fetchone()[0], 2)

    def test_describe_database_lists_tables(self):
        r, _ = self.tool("describe_database")
        self.assertIn("slug", r["tables"]["papers"]["columns"])
        self.assertEqual(r["tables"]["example_overview"]["type"], "view")

    def test_jobs_reads_finished_jobs_from_disk(self):
        (self.tmp / "jobs").mkdir()
        (self.tmp / "jobs" / "abcd1234.json").write_text(json.dumps(
            {"id": "abcd1234", "label": "Quick check", "status": "running", "started": 1, "log": ["one", "two"]}))
        r, _ = self.tool("jobs")
        self.assertEqual(r["recent"][0]["status"], "interrupted")      # the explorer isn't running
        r, _ = self.tool("job_log", job_id="abcd1234")
        self.assertEqual(r["log"], ["one", "two"])


class Jobs(Base):
    def setUp(self):
        super().setUp()
        self.sent = []
        more = [mock.patch.object(ms, "_explorer", lambda path, data=None, **k: self.sent.append((path, data)) or {"id": "feed1234"}),
                mock.patch.object(ms, "_cost", lambda *a: (0.004, "Claude Haiku 5.5")),
                mock.patch("defecttool.extract.has_credentials", lambda: True)]
        for p in more:
            p.start()
        self.patches += more

    def test_paid_job_needs_an_approved_cost(self):
        r, _ = self.tool("estimate_job", action="vision", slugs=["a-paper"])
        self.assertTrue(r["costs_money"])
        self.assertEqual(r["estimated_cost_usd"], 0.01)          # never shown as $0.00
        msg, err = self.tool("start_job", action="vision", slugs=["a-paper"])
        self.assertTrue(err)
        self.assertIn("Ask the user", msg)
        msg, err = self.tool("start_job", action="vision", slugs=["a-paper"], approved_cost_usd=0.005)
        self.assertTrue(err)
        self.assertEqual(self.sent, [])
        r, err = self.tool("start_job", action="vision", slugs=["a-paper"], approved_cost_usd=0.01)
        self.assertFalse(err)
        self.assertEqual(r["job_id"], "feed1234")
        path, form = self.sent[0]
        self.assertEqual((path, form["action"], form["slug"], form["backend"]), ("/jobs", "vision", ["a-paper"], "claude"))

    def test_free_jobs_start_without_approval(self):
        r, err = self.tool("start_job", action="vision", slugs=["a-paper"], backend="lmstudio")
        self.assertFalse(err)
        self.assertEqual(self.sent[0][1]["backend"], "lmstudio")
        r, err = self.tool("start_job", action="ocr", slugs=["b-paper"])
        self.assertFalse(err)

    def test_job_choices_are_checked(self):
        for args, words in (({"action": "backup"}, "unknown job"),
                            ({"action": "vision", "slugs": ["nope"]}, "no paper"),
                            ({"action": "vision"}, "give the papers"),
                            ({"action": "vision", "slugs": ["a-paper"], "backend": "claude-batch"}, "backend"),
                            ({"action": "triage", "slugs": ["a-paper"], "model": "claude-opus-5-5"}, "usual model"),
                            ({"action": "vision", "slugs": ["b-paper"]}, "no text"),
                            ({"action": "adjacent"}, "topic")):
            msg, err = self.tool("estimate_job", **args)
            self.assertTrue(err, args)
            self.assertIn(words, msg, args)

    def test_extracting_again_is_flagged(self):
        r, _ = self.tool("estimate_job", action="extract", slugs=["a-paper"])
        self.assertIn("already extracted", r["notes"][0])

    def test_stop_job_checks_the_id(self):
        msg, err = self.tool("stop_job", job_id="../../x")
        self.assertTrue(err)
        r, err = self.tool("stop_job", job_id="feed1234")
        self.assertEqual(self.sent[-1][0], "/jobs/feed1234/stop")


if __name__ == "__main__":
    unittest.main()
