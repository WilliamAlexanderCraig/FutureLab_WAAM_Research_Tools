"""Defect and sensor groups (vocab/groups.yaml) and the grouped matrix."""

import sqlite3
import unittest

from defecttool import DB_PATH, db
from defecttool.groups import OTHER, Groups
from defecttool.vocab import Vocab

DATA = {"defect": {"Internal voids": ["Porosity", "Lack of Fusion"], "Cracks": ["Cracking"], "Other": ["Anomaly"]},
        "sensor": {"Vision": ["Welding Camera"], "NDT": ["X-ray CT"]},
        "sensor_categories": {"thermal": "Thermal"}}


class GroupFile(unittest.TestCase):
    def test_lookup_case_and_spacing_insensitive(self):
        g = Groups(DATA)
        self.assertEqual(g.of("defect", "lack-of-fusion"), "Internal voids")
        self.assertEqual(g.of("defect", "Something New"), OTHER)
        self.assertFalse(g.listed("defect", "Something New"))
        self.assertTrue(g.listed("defect", "Anomaly"))

    def test_sensor_falls_back_to_its_category(self):
        g = Groups(DATA)
        self.assertEqual(g.of("sensor", "Pyrometer", "thermal"), "Thermal")
        self.assertEqual(g.of("sensor", "Mystery", None), OTHER)

    def test_arrange_keeps_file_order_other_last(self):
        g = Groups(DATA)
        got = g.arrange("defect", ["Cracking", "New Thing", "Porosity", "Anomaly", "Lack of Fusion"])
        self.assertEqual(got, [("Internal voids", ["Lack of Fusion", "Porosity"]), ("Cracks", ["Cracking"]),
                               (OTHER, ["Anomaly", "New Thing"])])

    def test_every_canonical_defect_and_sensor_has_a_real_group(self):
        g, v = Groups.load(), Vocab.load()
        for t in v.terms:
            if t.kind in ("defect", "sensor"):
                self.assertNotEqual(g.of(t.kind, t.name, t.category), OTHER, t.name)


@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")
class Matrix(unittest.TestCase):
    def test_group_counts_are_distinct_examples(self):
        from defecttool.web import matrix
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        m = matrix(con, None)
        c = m["counts"]
        for dg, ds in m["dgroups"]:
            for sg, ss in m["sgroups"]:
                group = c.get(("D", dg, "S", sg), 0)
                parts = [c.get(("d", d, "s", s), 0) for d in ds for s in ss]
                self.assertLessEqual(group, sum(parts))          # never more than the parts added up
                self.assertGreaterEqual(group, max(parts, default=0))   # at least the biggest part

    def test_column_shares_are_of_all_examples_in_view(self):
        from defecttool.web import matrix
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        m = matrix(con, "in_situ")
        if not m["total"]:
            self.skipTest("no in-situ detections")
        sh = m["shares"]
        for sg, ss in m["sgroups"]:
            self.assertGreater(sh[("S", sg)], 0)
            self.assertLessEqual(sh[("S", sg)], 100)
            for s in ss:                                     # a group's share is at least its biggest member's
                self.assertLessEqual(sh[("s", s)], sh[("S", sg)] + 1e-9)
        self.assertGreaterEqual(sum(sh[("S", g)] for g, _ in m["sgroups"]), 100 - 1e-9)

    def test_defect_shares_add_up_to_100(self):
        from defecttool.web import matrix
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        m = matrix(con, "in_situ")
        if not m["total"]:
            self.skipTest("no in-situ detections")
        self.assertAlmostEqual(sum(m["shares"][("D", g)] for g, _ in m["dgroups"]), 100.0)
        self.assertEqual(m["pies"]["defect"]["total"], m["total"])


class Pie(unittest.TestCase):
    def test_biggest_first_and_the_rest_folded(self):
        from defecttool.web import PIE_SLICES, pie
        parts = [(f"g{i}", i) for i in range(1, 12)] + [("none", 0)]
        p = pie(parts)
        self.assertEqual(len(p["slices"]), PIE_SLICES + 1)
        self.assertEqual(p["slices"][0]["name"], "g11")
        self.assertEqual(p["slices"][-1]["colour"], "var(--pie-rest)")
        self.assertEqual(p["slices"][-1]["n"], sum(range(1, 5)))
        self.assertEqual(len(p["rest"]), 4)
        self.assertAlmostEqual(sum(s["pct"] for s in p["slices"]), 100.0)

    def test_one_more_than_the_limit_is_not_folded(self):
        from defecttool.web import PIE_SLICES, pie
        p = pie([(f"g{i}", i) for i in range(1, PIE_SLICES + 2)])
        self.assertFalse(p["rest"])
        self.assertTrue(all(s["colour"] != "var(--pie-rest)" for s in p["slices"]))

    def test_single_part_and_empty(self):
        from defecttool.web import pie
        self.assertIn("A", pie([("only", 3)])["slices"][0]["d"])
        self.assertEqual(pie([])["slices"], [])


if __name__ == "__main__":
    unittest.main()
