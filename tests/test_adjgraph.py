"""The Adjacent fields graph: names from the tags, WAAM detection pairs, alias joins, fixes and the page data."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import adjgraph as g, db
from defecttool.vocab import Vocab


class Graph(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for name, value in (("GRAPH_DIR", root), ("NAMES_FILE", root / "names.json"), ("FIXES_FILE", root / "fixes.yaml")):
            p = mock.patch.object(g, name, value); p.start(); self.addCleanup(p.stop)
        tags = [{"methods": ["Magnetic Barkhausen Noise", "AE sensor"], "defects": ["Residual stress"]},
                {"methods": ["Eddy-current"], "defects": ["Cracks", "Residual Stress"]}]
        for i, tg in enumerate(tags):
            self.con.execute("INSERT INTO adjacent_items (field, kind, title, url, tags, status, added_by, added_on) "
                             "VALUES ('Patents', 'patent', ?, NULL, ?, 'verified', 'test', '2026-12-04')", (f"item {i}", json.dumps(tg)))
        self.con.execute("INSERT INTO adjacent_items (field, kind, title, tags, status, added_by, added_on) "
                         "VALUES ('Other', 'paper', 'hidden one', ?, 'hidden', 'test', '2026-12-04')",
                         (json.dumps({"methods": ["secret"], "defects": ["x"]}),))
        # one WAAM paper: eddy current finds cracking after the build
        self.con.execute("INSERT INTO papers (slug, title, year) VALUES ('p1', 'A WAAM paper', 2024)")
        pid = self.con.execute("SELECT id FROM papers").fetchone()[0]
        sid = self.con.execute("SELECT id FROM terms WHERE kind = 'sensor' AND name = 'Eddy Current Testing'").fetchone()[0]
        did = self.con.execute("SELECT id FROM terms WHERE kind = 'defect' LIMIT 1").fetchone()[0]
        self.defect = self.con.execute("SELECT name FROM terms WHERE id = ?", (did,)).fetchone()[0]
        self.con.execute("INSERT INTO examples (paper_id, defect_id, status) VALUES (?, ?, 'verified')", (pid, did))
        eid = self.con.execute("SELECT id FROM examples").fetchone()[0]
        self.con.execute("INSERT INTO facts (example_id, kind, text, sensor_id, timing) VALUES (?, 'detection', 'x', ?, 'post_print')", (eid, sid))

    def test_names_are_normalised_and_hidden_items_left_out(self):
        its = g.items(self.con)
        self.assertEqual(len(its), 2)
        self.assertEqual(its[1]["defect"], ["cracking", "residual stress"])
        self.assertEqual(its[1]["method"], ["eddy current testing"])          # "eddy-current" is a database alias
        names = g.names(self.con, "method")
        self.assertIn("eddy current testing", names)                    # from the WAAM side
        self.assertNotIn("secret", names)

    def test_waam_pairs(self):
        w = g.waam(self.con)
        self.assertEqual(w, [{"method": "eddy current testing", "defect": g.norm(self.defect), "paper": w[0]["paper"],
                              "timing": 2, "result": None}])

    def test_aliases_take_the_database_name(self):
        methods = g.items(self.con)[0]["method"]
        self.assertIn("acoustic emission sensor", methods)                # tagged "AE sensor", a database alias
        self.assertNotIn("ae sensor", methods)

    def test_fixes_round_trip(self):
        g.save_fix("defect", "apart", ["hot cracking", "cold cracking"])
        g.save_fix("defect", "apart", ["cold cracking", "hot cracking"])          # same fix again: not doubled
        self.assertEqual(g.load_fixes()["defect"]["apart"], [["hot cracking", "cold cracking"]])
        g.save_fix("defect", "apart", ["hot cracking", "cold cracking"], remove=True)
        self.assertEqual(g.load_fixes()["defect"]["apart"], [])
        with self.assertRaises(ValueError):
            g.save_fix("method", "sideways", ["a", "b"])

    def test_web_data_without_a_tree(self):
        d = g.web_data(self.con)
        self.assertEqual(d["method"]["n_tree"], 0)
        self.assertEqual(d["stale"], len(d["method"]["names"]) + len(d["defect"]["names"]))
        m, de = d["method"]["names"], d["defect"]["names"]
        pairs = {(m[a], de[b]) for a, b, _ in d["alinks"]}
        self.assertIn(("magnetic barkhausen noise", "residual stress"), pairs)
        self.assertIn(("eddy current testing", "cracking"), pairs)
        self.assertEqual(len(d["alinks"]), 4)                                   # 2×1 + 1×2
        self.assertEqual([(m[a], t) for a, _, _, t, _ in d["wlinks"]], [("eddy current testing", 2)])
        self.assertEqual(d["papers"][0][1], "p1")
        self.assertEqual(d["method"]["waam"][m.index("eddy current testing")], 1)

    def test_web_data_with_a_tree_and_names(self):
        labels = g.names(self.con, "method")
        g.GRAPH_DIR.mkdir(exist_ok=True)
        g.nodes_file("method").write_text(json.dumps({"labels": labels}))
        merges = [[0, 1, 0.05, 2], [2, len(labels), 0.08, 3]] if len(labels) >= 3 else []
        g.tree_file("method").write_text(json.dumps({"n": len(labels), "merges": merges}))
        members = [labels[0], labels[1], labels[2]]
        g.NAMES_FILE.write_text(json.dumps({g.group_key("method", members): "Some Group"}))
        d = g.web_data(self.con)
        self.assertEqual(d["method"]["n_tree"], len(labels))
        self.assertEqual(d["method"]["gnames"], [[1, "Some Group"]])
        self.assertEqual(g.stale(self.con), len(g.names(self.con, "defect")))   # the defect tree isn't built


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Views(unittest.TestCase):
    def test_page_data_and_fix_route(self):
        from defecttool.web import app
        c = app.test_client()
        self.assertEqual(c.get("/adjacent/graph").status_code, 200)
        d = c.get("/adjacent/graph/data.json").get_json()
        self.assertIn("alinks", d)
        self.assertEqual(c.post("/adjacent/graph/fix", data={"tree": "nope", "kind": "together", "name": ["a", "b"]}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
