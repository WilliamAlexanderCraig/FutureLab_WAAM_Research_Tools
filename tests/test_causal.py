"""The full-paper cause-and-effect pass: checks, saving, and its links joining the cause web."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import causal, causegraph as cg, db
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
Humping in multi-directional WAAM.
=== PAGE 4 ===
At higher travel speed the backward metal flow increases and humping appears on the deposited bead.
"""


def link(src, sty, state, dst, dty):
    return {"from": src, "from_type": sty, "from_state": state, "to": dst, "to_type": dty}


REL = {"basis": "own results",
       "links": [link("travel speed", "process parameter", "high", "backward metal flow", "mechanism"),
                 link("backward metal flow", "mechanism", "high", "humping", "defect")],
       "evidence": [{"page": 4, "quote": "At higher travel speed the backward metal flow increases and humping appears"}]}


class Pass(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'p1', 'Humping')")
        self.con.execute("INSERT INTO relevance (paper_id, process, defects, kind, status) VALUES (1, 'WAAM', 'central', 'own experiments', 'verified')")
        self.con.commit()
        self.patches = [mock.patch.object(causal, "TEXT_DIR", d / "text"), mock.patch.object(causal, "CAUSAL_DIR", d / "causal")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_check(self):
        r = causal.check("p1", [REL])[0]
        self.assertEqual(r["status"], "verified", r["problems"])
        self.assertEqual(r["links"][-1]["dst"], "Humping")                     # canonical defect name
        self.assertTrue(all(l["grounded"] for l in r["links"]))
        bad = causal.check("p1", [REL | {"links": REL["links"][:1], "evidence": [{"page": 4, "quote": "made up words that the paper never prints"}]}])[0]
        self.assertIn("doesn't end at a defect", bad["problems"])
        self.assertIn("no quote found in the paper", bad["problems"])

    def test_save_and_join_the_cause_web(self):
        self.assertEqual(causal.to_do(self.con), ["p1"])
        ok = causal.save_reply(self.con, "p1", json.dumps({"relations": [REL]}), {"extractor": "test"}, "t", log=lambda *_: None)
        self.assertTrue(ok)
        self.assertEqual(causal.to_do(self.con), [])
        rows = list(cg.all_links(self.con))
        self.assertEqual([(r[2], r[5], r[8]) for r in rows], [("travel speed", "backward metal flow", 1),
                                                             ("backward metal flow", "Humping", 1)])
        self.assertLess(rows[0][0], 0)                                         # relation keys are negative
        ev = cg.evidence(self.con, [rows[0][0]])
        self.assertEqual((ev[0]["defect"], ev[0]["cause"]), ("Humping", "read from the whole paper (own results)"))
        # saving again replaces the paper's relations rather than adding to them
        causal.save_reply(self.con, "p1", json.dumps({"relations": [REL]}), {"extractor": "test"}, "t", log=lambda *_: None)
        self.assertEqual(self.con.execute("SELECT count(*) FROM relation_links").fetchone()[0], 2)

    def test_schema_has_no_nullable_fields(self):
        self.assertNotIn("anyOf", json.dumps(causal.SCHEMA))


if __name__ == "__main__":
    unittest.main()
