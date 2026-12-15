"""The cause web's grouping: nodes from the links, and cutting the merge tree at a distance."""

import sqlite3
import unittest

from defecttool import causegraph as cg, db
from defecttool.vocab import Vocab


class Groups(unittest.TestCase):
    NAMES = ["cooling rate", "cooling time", "heat input", "travel speed"]
    # leaves 0..3; merge 0 makes 4 (cooling rate + cooling time), merge 1 makes 5 (+ heat input), merge 2 everything
    MERGES = [[0, 1, 0.08, 2], [4, 2, 0.21, 3], [5, 3, 0.33, 4]]

    def test_cut(self):
        self.assertEqual(cg.groups_at(self.NAMES, self.MERGES, 0.0), [["cooling rate"], ["cooling time"], ["heat input"], ["travel speed"]])
        self.assertEqual(cg.groups_at(self.NAMES, self.MERGES, 0.1)[0], ["cooling rate", "cooling time"])
        self.assertEqual(len(cg.groups_at(self.NAMES, self.MERGES, 0.25)), 2)
        self.assertEqual(cg.groups_at(self.NAMES, self.MERGES, 1.0), [self.NAMES])


class Nodes(unittest.TestCase):
    def test_types_and_counts(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'a', 'A'), (2, 'b', 'B')")
        con.execute("INSERT INTO terms (kind, name) VALUES ('defect', 'Zz Test Defect')")
        tid = con.execute("SELECT id FROM terms WHERE name = 'Zz Test Defect'").fetchone()[0]
        con.execute("INSERT INTO examples (id, paper_id, defect_id, status) VALUES (1, 1, ?, 'verified'), (2, 2, ?, 'verified')", (tid, tid))
        con.execute("INSERT INTO facts (id, example_id, kind, text) VALUES (1, 1, 'cause', 'x'), (2, 2, 'cause', 'y')")
        rows = [(1, 1, 1, "heat input", "process parameter", "cooling rate", "mechanism"),
                (1, 1, 1, "cooling rate", "mechanism", "Porosity", "defect"),
                (2, 2, 2, "heat input", "condition or material", "Porosity", "defect"),
                (2, 2, 2, "heat input", "process parameter", "Porosity", "defect")]
        for i, (fid, eid, pid, s, st, d, dt) in enumerate(rows, start=1):
            con.execute("INSERT INTO cause_links (fact_id, example_id, paper_id, position, src, src_type, src_state, dst, dst_type) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'high', ?, ?)", (fid, eid, pid, i, s, st, d, dt))
        n = cg.nodes(con)
        self.assertEqual((n["heat input"]["type"], n["heat input"]["papers"], n["heat input"]["links"]), ("process parameter", 2, 3))
        self.assertEqual(n["Porosity"]["kind"], "defect")
        self.assertEqual(cg.factor_names(con), ["cooling rate", "heat input"])
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cg, "NODES_FILE", Path(tmp) / "n.json"), \
                mock.patch.object(cg, "TREE_FILE", Path(tmp) / "t.json"), \
                mock.patch.object(cg, "DEFECT_NODES_FILE", Path(tmp) / "dn.json"), \
                mock.patch.object(cg, "DEFECT_TREE_FILE", Path(tmp) / "dt.json"):
            d = cg.web_data(con)          # no tree built yet: every factor is a new name
        self.assertEqual(d["n_tree"], 0)
        self.assertEqual(d["names"], ["cooling rate", "heat input", "Porosity"])
        self.assertEqual(d["types"], [2, 0, 3])
        self.assertEqual(len(d["links"]), 4)
        self.assertEqual(d["links"][0][:3], [1, 0, 0])                # heat input -> cooling rate, high
        self.assertEqual(d["papers"][1], [3, 0])                       # not sorted, not wire-laser / EB
        ev = cg.evidence(con, [1])
        self.assertEqual([(l["src"], l["dst"]) for l in ev[0]["chain"]], [("heat input", "cooling rate"), ("cooling rate", "Porosity")])


class Fixes(unittest.TestCase):
    def test_save_load_and_newer_fix_wins(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "causes.yaml"
            self.assertEqual(cg.load_fixes(p), {"together": [], "apart": []})
            cg.save_fix("together", ["travel speed", "welding speed"], path=p)
            cg.save_fix("together", ["welding speed", "travel speed"], path=p)          # the same list: kept once
            self.assertEqual(cg.load_fixes(p)["together"], [["travel speed", "welding speed"]])
            cg.save_fix("apart", ["travel speed", "welding speed"], path=p)             # now apart: no longer together
            self.assertEqual(cg.load_fixes(p), {"together": [], "apart": [["travel speed", "welding speed"]]})
            cg.save_fix("apart", ["welding speed", "travel speed"], remove=True, path=p)
            self.assertEqual(cg.load_fixes(p)["apart"], [])
            self.assertTrue(p.read_text().startswith("# Fixes"))


class Clustering(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from defecttool import embed_cluster
        self.ec, self.np = embed_cluster, np
        v = np.array([[1, 0, 0], [0.98, 0.2, 0], [0.9, 0.42, 0], [0, 0, 1], [0, 0.3, 0.95]], dtype=float)
        self.v = v / np.linalg.norm(v, axis=1, keepdims=True)

    def cut(self, merges, d):
        return [sorted(g) for g in cg.groups_at(list("abcde"), merges, d)]

    def test_same_as_scipy_without_fixes(self):
        from scipy.cluster.hierarchy import linkage
        z = [[int(a), int(b), d, int(k)] for a, b, d, k in linkage(self.v, method="average", metric="cosine")]
        mine = self.ec.upgma(self.v)
        for d in (0.01, 0.05, 0.1, 0.3, 1.5):
            self.assertEqual(sorted(map(sorted, self.cut(mine, d))), sorted(map(sorted, self.cut(z, d))), d)

    def test_apart_never_share_a_group_and_together_merge_first(self):
        m = self.ec.upgma(self.v, apart=[[0, 2]])
        for d in (0.1, 0.5, 2.0):
            self.assertFalse(any("a" in g and "c" in g for g in self.cut(m, d)))
        m = self.ec.upgma(self.v, together=[[0, 3]])
        self.assertIn(["a", "d"], self.cut(m, 0.0))


class Names(unittest.TestCase):
    def test_groups_of_three_or_more_within_range_get_a_name(self):
        names = ["a", "b", "c", "d"]
        merges = [[0, 1, 0.05, 2], [4, 2, 0.1, 3], [5, 3, 0.5, 4]]          # the last one forms beyond the slider
        got = cg.named_clusters(names, merges)
        self.assertEqual(got, [(1, ["a", "b", "c"])])
        self.assertEqual(cg._group_key(["c", "a", "b"]), cg._group_key(["a", "b", "c"]))


class DefectLinks(unittest.TestCase):
    def test_direct_and_through_a_mechanism(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'a', 'A')")
        tid = con.execute("SELECT id FROM terms WHERE kind = 'defect' AND name = 'Porosity'").fetchone()[0]
        con.execute("INSERT INTO examples (id, paper_id, defect_id, status) VALUES (1, 1, ?, 'verified')", (tid,))
        con.execute("INSERT INTO facts (id, example_id, kind, text) VALUES (1, 1, 'cause', 'x'), (2, 1, 'cause', 'y')")
        rows = [(1, "heat input", "process parameter", "Spatter", "defect"),
                (1, "Spatter", "defect", "gas entrapment", "mechanism"),
                (1, "gas entrapment", "mechanism", "Porosity", "defect"),
                (2, "spatter", "mechanism", "Lack of Fusion", "defect")]       # a cause node named exactly as a defect
        for i, (fid, s, st, d, dt) in enumerate(rows, start=1):
            con.execute("INSERT INTO cause_links (fact_id, example_id, paper_id, position, src, src_type, src_state, dst, dst_type) "
                        "VALUES (?, 1, 1, ?, ?, ?, 'present', ?, ?)", (fid, i, s, st, d, dt))
        got = sorted((r["a"], r["b"], r["direct"], tuple(r["via"])) for r in cg.defect_links(con))
        self.assertEqual(got, [("Spatter", "Lack of Fusion", True, ()), ("Spatter", "Porosity", False, ("gas entrapment",))])


class Materials(unittest.TestCase):
    def test_families(self):
        f = cg.material_families
        self.assertEqual(f("ER70S-6"), ["Mild Steel"])                       # a vocabulary alias
        self.assertEqual(f("Stainless Steel and Aluminium Alloys"), ["Stainless Steel", "Aluminium Alloys"])
        self.assertEqual(f("Inconel 825 and SS316L FGM interface"), ["Nickel Superalloys", "Stainless Steel"])
        self.assertEqual(f("High Strength Low Alloy Steel"), ["Other steels"])
        self.assertEqual(f("Tungsten"), ["Other metals"])
        for junk in (None, "", "null", "not specified", "not explicitly stated, but implied by the use of radiography"):
            self.assertEqual(f(junk), ["Not stated"], junk)


class DefectGroupNames(unittest.TestCase):
    def test_a_group_led_by_a_standard_defect_keeps_its_name(self):
        tree = {"names": ["Porosity", "Porosity and Lack of Fusion", "large pores", "odd bead a", "odd bead b", "odd bead c"],
                "merges": [[0, 1, 0.1, 2], [6, 2, 0.12, 3], [3, 4, 0.1, 2], [8, 5, 0.12, 3]]}
        nd = {"Porosity": {"papers": 50}, "Porosity and Lack of Fusion": {"papers": 2}, "large pores": {"papers": 1},
              "odd bead a": {"papers": 3}, "odd bead b": {"papers": 1}, "odd bead c": {"papers": 1}}
        cache = {cg._group_key(["Porosity", "Porosity and Lack of Fusion", "large pores"]): "Lack of Fusion",
                 cg._group_key(["odd bead a", "odd bead b", "odd bead c"]): "Bead Irregularity"}
        self.assertEqual(cg._defect_group_names(tree, nd, cache), [[3, "Bead Irregularity"]])


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Views(unittest.TestCase):
    def test_page_data_and_evidence_render(self):
        from defecttool.web import app
        c = app.test_client()
        self.assertEqual(c.get("/causes").status_code, 200)
        d = c.get("/causes/data.json").get_json()
        self.assertEqual(len(d["names"]), len(d["types"]))
        self.assertEqual(c.get("/causes/evidence?fact=1&fact=x").status_code, 200)
        self.assertEqual(c.get("/static/causeweb.js").status_code, 200)
        self.assertIn("fixes", d)
        self.assertTrue(all(d["types"][d["d_off"] + i] == 3 for i in range(d["n_dtree"])))   # the defect tree's leaves
        self.assertEqual(len(d["dnames"]), len(d["ddgroup"]))
        self.assertTrue(all(0 <= l[8] < len(d["msets"]) for l in d["links"] + d["dlinks"]))
        self.assertTrue(all(0 <= i < len(d["mats"]) for m in d["msets"] for i in m))
        self.assertTrue(all(0 <= l[0] < len(d["dnames"]) and 0 <= l[1] < len(d["dnames"]) for l in d["dlinks"]))

    def test_fix_endpoint_writes_the_fixes_file(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from defecttool.web import app
        c = app.test_client()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cg, "FIXES_FILE", Path(tmp) / "causes.yaml"):
            r = c.post("/causes/fix", data={"kind": "apart", "name": ["travel speed", "travel angle"]})
            self.assertEqual(r.get_json()["fixes"]["apart"], [["travel speed", "travel angle"]])
            self.assertEqual(c.post("/causes/fix", data={"kind": "apart", "name": ["x"]}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
