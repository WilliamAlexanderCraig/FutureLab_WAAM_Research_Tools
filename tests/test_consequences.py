"""The consequence reading: checks, saving, and joining the cause web as defect -> consequence links."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import causegraph as cg, consequences as cq, db
from defecttool.vocab import Vocab

PAGES = """=== PAGE 9 ===
Fatigue cracks all initiate from the pores and propagate steadily until the specimen fails.
The average yield strengths of the two groups were almost the same at approximately 280 MPa.
"""


def item(**kw):
    base = {"defect": "porosity", "consequence": "fatigue cracks initiate from pores", "group": "crack initiation site",
            "effect": "worse", "basis": "own results", "amount": "",
            "evidence": [{"page": 9, "quote": "Fatigue cracks all initiate from the pores and propagate steadily"}]}
    return base | kw


class Pass(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'p1', 'Porosity and fatigue')")
        self.con.execute("INSERT INTO relevance (paper_id, process, defects, kind, status) VALUES (1, 'WAAM', 'central', 'own experiments', 'verified')")
        self.con.commit()
        self.patches = [mock.patch.object(cq, "TEXT_DIR", d / "text"), mock.patch.object(cq, "CONSEQ_DIR", d / "c")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_check(self):
        got = cq.check("p1", [item(), item(group="not a group"), item(defect=""),
                              item(evidence=[{"page": 9, "quote": "words the paper never prints anywhere at all"}])])
        self.assertEqual(len(got), 2)                                       # bad group and blank defect dropped
        self.assertEqual((got[0]["defect"], got[0]["status"]), ("Porosity", "verified"))
        self.assertEqual(got[1]["status"], "flagged")

    def test_save_and_join_the_web(self):
        reply = {"consequences": [item(), item(consequence="yield strength unchanged", group="tensile or yield strength",
                                               effect="no clear effect", amount="about 280 MPa for both",
                                               evidence=[{"page": 9, "quote": "The average yield strengths of the two groups were almost the same"}])]}
        self.assertTrue(cq.save_reply(self.con, "p1", json.dumps(reply), {"extractor": "test"}, "t", log=lambda *_: None))
        self.assertEqual(cq.to_do(self.con), [])
        rows = [r for r in cg.all_links(self.con) if r[8] == 3]
        self.assertEqual([(r[2], r[5]) for r in rows], [("Porosity", "crack initiation site")])   # "no clear effect" left out
        self.assertLessEqual(rows[0][0], -cg.CONSEQ_KEY)
        ev = cg.evidence(self.con, [rows[0][0]])[0]
        self.assertEqual((ev["defect"], ev["chain"][0]["dst"]), ("Porosity", "crack initiation site"))
        self.assertEqual(cg.nodes(self.con)["crack initiation site"]["kind"], "consequence")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cg, "NODES_FILE", Path(tmp) / "n.json"), \
                mock.patch.object(cg, "TREE_FILE", Path(tmp) / "t.json"), \
                mock.patch.object(cg, "DEFECT_NODES_FILE", Path(tmp) / "dn.json"), \
                mock.patch.object(cg, "DEFECT_TREE_FILE", Path(tmp) / "dt.json"):
            d = cg.web_data(self.con)
        self.assertEqual(d["cnames"], ["crack initiation site"])
        self.assertEqual(d["clinks"][0][:2], [d["dnames"].index("Porosity"), 0])
        self.assertEqual(d["types"][d["names"].index("crack initiation site")], 4)

    def test_schema_has_no_nullable_fields(self):
        self.assertNotIn("anyOf", json.dumps(cq.SCHEMA))


if __name__ == "__main__":
    unittest.main()
