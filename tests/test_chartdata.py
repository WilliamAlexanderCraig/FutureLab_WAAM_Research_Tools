"""The Charts tab: the database shaped for each kind of chart (chartdata.build), and the page itself."""
import sqlite3
import unittest

from defecttool import DB_PATH, chartdata, db
from defecttool.vocab import Vocab


class Build(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())

    def example(self, paper, year, defect, sensor=None, timing="post_print", result="detected"):
        pid = self.con.execute("SELECT id FROM papers WHERE slug = ?", (paper,)).fetchone()
        pid = pid[0] if pid else self.con.execute("INSERT INTO papers (slug, title, year) VALUES (?, ?, ?)", (paper, paper, year)).lastrowid
        eid = self.con.execute("INSERT INTO examples (paper_id, defect_id, status) VALUES (?, ?, 'verified')",
                               (pid, db.get_or_add_term(self.con, "defect", defect))).lastrowid
        if sensor:
            self.con.execute("INSERT INTO facts (example_id, kind, text, sensor_id, timing, result) VALUES (?, 'detection', 't', ?, ?, ?)",
                             (eid, db.get_or_add_term(self.con, "sensor", sensor), timing, result))
        return eid

    def test_shapes(self):
        self.example("a", 2021, "Porosity", "Microphone", "in_situ")
        self.example("a", 2021, "Cracking", "X-ray CT")
        self.example("b", 2024, "Porosity", "X-ray CT", result="missed")
        d = chartdata.build(self.con)
        self.assertEqual(d["totals"], {"examples": 3, "detections": 3, "papers": 2})
        self.assertEqual(d["defects"][0]["name"], "Porosity")
        gap = {(a, b): (n, during) for a, b, n, during in d["gap"]["cells"]}
        self.assertEqual(gap[("Internal voids", "Acoustic")], (1, 1))           # found during the build
        self.assertEqual(gap[("Internal voids", "NDT")], (1, 0))
        self.assertEqual({r["sensor"]: r["missed"] for r in d["results"]}["X-ray CT"], 1)
        self.assertIn([["Acoustic", "NDT"], 1], d["upset"]["combos"])           # paper a uses both groups
        self.assertEqual(d["split"], {"in_situ": 1, "between_layers": 0, "post_print": 2})
        self.assertEqual({n["name"] for n in d["network"]["nodes"]}, {"Porosity", "Cracking"})
        self.assertEqual(d["network"]["links"], [])                             # pairs need 2+ papers to be drawn
        self.assertEqual(d["chord"]["matrix"][0][0], 2)                          # both papers have an internal void
        self.assertEqual(sum(c["value"] for g in d["hierarchy"]["children"] for c in g["children"]), 3)

    def test_empty_database(self):
        d = chartdata.build(self.con)
        self.assertEqual(d["totals"]["examples"], 0)
        self.assertEqual((d["gap"]["cells"], d["accuracy"], d["chain"]["param_defect"]), ([], [], []))


@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")
class Page(unittest.TestCase):
    def test_page(self):
        from defecttool.web import app
        r = app.test_client().get("/charts")
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("charts.js", page)
        self.assertIn("d3-sankey", page)
