"""The Drag and drop tab: the sample of real data its examples use, and the page itself."""
import sqlite3
import unittest

from defecttool import DB_PATH, db
from defecttool.vocab import Vocab


class Data(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())

    def add_paper(self, slug, year, defects, sensor=None):
        pid = self.con.execute("INSERT INTO papers (slug, title, year, extracted) VALUES (?, ?, ?, 1)",
                               (slug, slug.title(), year)).lastrowid
        for d in defects:
            eid = self.con.execute("INSERT INTO examples (paper_id, defect_id, status) VALUES (?, ?, 'verified')",
                                   (pid, db.get_or_add_term(self.con, "defect", d))).lastrowid
            if sensor:
                self.con.execute("INSERT INTO facts (example_id, kind, text, sensor_id) VALUES (?, 'detection', 't', ?)",
                                 (eid, db.get_or_add_term(self.con, "sensor", sensor)))

    def test_sample(self):
        from defecttool.web import dragdrop_data
        self.add_paper("a", 2020, ["Porosity", "Cracking"], "Microphone")
        self.add_paper("b", 2021, ["Porosity"], "Thermal Camera")
        self.add_paper("c", 2021, ["Spatter"])
        d = dragdrop_data(self.con)
        self.assertEqual(d["defects"][0], {"name": "Porosity", "n": 2})            # most examples first
        self.assertEqual({s["name"]: s["group"] for s in d["sensors"]},
                         {"Microphone": "Acoustic", "Thermal Camera": "Thermal"})   # grouped as in vocab/groups.yaml
        self.assertEqual(set(d["sensor_groups"]), {"Acoustic", "Thermal"})
        self.assertEqual([p["slug"] for p in d["papers"]][0], "b")                 # newest first
        self.assertEqual(d["years"], [[2020, 1], [2021, 2]])
        self.assertIn("Porosity", [n for g in d["tree"] for n in g["items"]])

    def test_empty_database(self):
        from defecttool.web import dragdrop_data
        d = dragdrop_data(self.con)
        self.assertEqual((d["defects"], d["sensors"], d["papers"], d["years"]), ([], [], [], []))


@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")
class Page(unittest.TestCase):
    def test_page(self):
        from defecttool.web import app
        r = app.test_client().get("/dragdrop")
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("dragdrop.js", page)
        self.assertIn("const DD = {", page)
        self.assertEqual(app.test_client().get("/static/dragdrop.js").status_code, 200)
