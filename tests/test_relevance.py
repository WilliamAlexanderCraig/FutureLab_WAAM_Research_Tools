"""The relevance pass: the level rule, the excerpt sent, checking and saving, and the page."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, relevance as rv
from defecttool.vocab import Vocab

INTRO = "Porosity in wire arc additive manufacturing of aluminium walls was studied with a microphone. " * 60
PAGES = (f"=== PAGE 1 ===\nPorosity monitoring in WAAM\n{INTRO}\n=== PAGE 2 ===\n" + "Method text. " * 1200
         + "\n=== PAGE 9 ===\n5. Conclusions\nThe acoustic signal detected porosity in the deposited aluminium walls.\n")


def reply(**kw):
    base = {"process": "WAAM", "defects": "central", "kind": "own experiments", "monitoring": True,
            "topic": "acoustic porosity detection in aluminium WAAM", "reason": "WAAM walls, porosity detected.",
            "evidence": [{"page": 9, "quote": "The acoustic signal detected porosity in the deposited aluminium walls"}]}
    return base | kw


class Level(unittest.TestCase):
    def test_rule(self):
        self.assertEqual(rv.level("WAAM", "central"), "WAAM defect paper")
        self.assertEqual(rv.level("WAAM", "mentioned"), "related")
        self.assertEqual(rv.level("arc welding", "central"), "related")
        self.assertEqual(rv.level("wire-laser / EB AM", "central"), "related")
        self.assertEqual(rv.level("WAAM", "none"), "not relevant")
        self.assertEqual(rv.level("other metal AM", "central"), "not relevant")
        self.assertEqual(rv.level("arc welding", "mentioned"), "not relevant")


class Pass(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'Porosity monitoring in WAAM')")
        self.con.commit()
        self.patches = [mock.patch.object(rv, "TEXT_DIR", d / "text"), mock.patch.object(rv, "RELEVANCE_DIR", d / "rel"),
                        mock.patch("defecttool.extract.TEXT_DIR", d / "text")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_excerpt_keeps_the_start_and_the_conclusions_with_their_page(self):
        e = rv.excerpt("p1")
        self.assertTrue(e.startswith("=== PAGE 1 ==="))
        self.assertIn("=== PAGE 9 ===\n5. Conclusions", e)
        self.assertLess(len(e), rv.HEAD_CHARS + rv.TAIL_CHARS + 200)

    def test_save_checks_the_quote_and_fills_the_table(self):
        self.assertTrue(rv.save_reply(self.con, "p1", json.dumps(reply()), {"extractor": "test"}, "t", log=lambda *_: None))
        r = self.con.execute("SELECT * FROM relevance").fetchone()
        self.assertEqual((r["process"], r["defects"], r["status"], r["monitoring"]), ("WAAM", "central", "verified", 1))
        self.assertEqual(rv.done(self.con), {"p1"})
        self.assertEqual(rv.to_do(self.con), [])

    def test_made_up_quote_is_flagged(self):
        got = rv.check("p1", reply(evidence=[{"page": 1, "quote": "Cracks were found in every titanium wall we made"}]))
        self.assertEqual(got["status"], "flagged")
        self.assertIn("no quote found in the paper", got["problems"])

    def test_reply_without_a_process_is_not_saved(self):
        self.assertFalse(rv.save_reply(self.con, "p1", json.dumps({"defects": "central"}), {}, "t", log=lambda *_: None))
        self.assertEqual(self.con.execute("SELECT count(*) FROM relevance").fetchone()[0], 0)


class Frames(unittest.TestCase):
    def test_split_after_every_step_in_the_order_added(self):
        from defecttool.web import relevance_frames
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        for i in range(5):           # added out of id order: p4 first
            con.execute("INSERT INTO papers (id, slug, title, added_at) VALUES (?, ?, 't', ?)",
                        (i + 1, f"p{i}", f"2026-11-2{7 + (4 - i) // 2} 10:00:00"))
        for pid, proc, dfx in ((5, "WAAM", "central"), (4, "WAAM", "mentioned"), (1, "other", "none")):
            con.execute("INSERT INTO relevance (paper_id, process, defects, status) VALUES (?, ?, ?, 'verified')", (pid, proc, dfx))
        frames = relevance_frames(con, step=2)
        self.assertEqual([f["n"] for f in frames], [2, 4, 5])
        self.assertEqual(frames[0]["counts"], [1, 1, 0, 0])          # p4 (WAAM defect), p3 (related) first
        self.assertEqual(frames[-1]["counts"], [1, 1, 1, 2])         # 2 not sorted yet


class Page(unittest.TestCase):
    def test_schema_has_no_nullable_fields(self):
        self.assertNotIn("anyOf", json.dumps(rv.SCHEMA))
        self.assertEqual(set(rv.SCHEMA["required"]), set(rv.SCHEMA["properties"]))


if __name__ == "__main__":
    unittest.main()
