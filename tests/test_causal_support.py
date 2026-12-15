"""The support check for the full-paper reading: context around quotes, verdicts on relations and links, reuse."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import causal, causal_support as cs, causegraph as cg, db
from defecttool.vocab import Vocab

PAGES = {3: "Intro text. " * 200 + "At higher travel speed the backward metal flow increases and humping appears. " + "Tail. " * 200}


class Context(unittest.TestCase):
    def test_window_around_the_quote(self):
        got = cs.context(PAGES, [{"quote": "the backward metal ﬂow increases", "page": 3, "found_page": 3}], window=40)
        self.assertIn("backward metal flow increases and humping", got)
        self.assertLess(len(got), 200)

    def test_missing_quote_gives_the_cited_page(self):
        got = cs.context(PAGES, [{"quote": "words not in the paper at all", "page": 3}], window=40)
        self.assertIn("the quote wasn't found there", got)


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text("=== PAGE 3 ===\n" + PAGES[3])
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'p1', 'Humping')")
        self.patches = [mock.patch.object(causal, "TEXT_DIR", d / "text"), mock.patch.object(causal, "CAUSAL_DIR", d / "causal"),
                        mock.patch.object(cs, "TEXT_DIR", d / "text"), mock.patch.object(cs, "SUPPORT_FILE", d / "support.jsonl")]
        for p in self.patches:
            p.start()
        rel = {"basis": "own results", "evidence": [{"page": 3, "quote": "At higher travel speed the backward metal flow increases and humping appears"}],
               "links": [{"from": "travel speed", "from_type": "process parameter", "from_state": "high", "to": "backward metal flow", "to_type": "mechanism"},
                         {"from": "backward metal flow", "from_type": "mechanism", "from_state": "high", "to": "humping", "to_type": "defect"}]}
        causal.save_reply(self.con, "p1", json.dumps({"relations": [rel]}), {"extractor": "test"}, "t", log=lambda *_: None)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def reply(self, verdict, bad):
        return (json.dumps({"results": [{"n": 1, "verdict": verdict, "unsupported_links": bad, "reason": "x"}]}),
                {"extractor": "test", "cost_usd": 0.001}, "$0")

    def test_partly_marks_only_the_bad_link_and_the_web_sees_it(self):
        with mock.patch.object(cs.vis, "_claude_reply", return_value=self.reply("partly", [2])):
            st = cs.run(self.con, log=lambda *_: None)
        self.assertEqual(st["checked"], 1)
        self.assertEqual([r[0] for r in self.con.execute("SELECT supported FROM relation_links ORDER BY position")], [1, 0])
        self.assertEqual([r[9] for r in cg.all_links(self.con)], [1, 0])
        self.assertEqual(cs.relations(self.con), [])                      # nothing left to check

    def test_answers_are_reused_after_a_re_read(self):
        with mock.patch.object(cs.vis, "_claude_reply", return_value=self.reply("unsupported", [])):
            cs.run(self.con, log=lambda *_: None)
        causal.ingest(self.con, "p1")                                     # the paper read again: unchecked rows
        with mock.patch.object(cs.vis, "_claude_reply") as call:
            st = cs.run(self.con, log=lambda *_: None)
        self.assertEqual((st["reused"], call.call_count), (1, 0))
        self.assertEqual([r[0] for r in self.con.execute("SELECT supported FROM relation_links")], [0, 0])

    def test_schema_has_no_nullable_fields(self):
        self.assertNotIn("anyOf", json.dumps(cs.SCHEMA))


if __name__ == "__main__":
    unittest.main()
