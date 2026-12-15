"""Reported camera and microphone issues: grouping into categories, and the summary behind the table and pie."""

import json
import sqlite3
import unittest
from unittest import mock

from defecttool import db, issues, vision
from defecttool.vocab import Vocab


class Issues(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        c = self.con
        c.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'Paper one'), ('p2', 'Paper two')")
        for pid, iss in ((1, ["background noise in the cell", "shielding gas noise masks the signal"]),
                         (2, ["background noise in the cell"])):
            c.execute("INSERT INTO audio_sensors (paper_id, position, sensor_kind, issues, status) "
                      "VALUES (?, 1, 'Dynamic microphone', ?, 'verified')", (pid, json.dumps(iss)))
        c.commit()

    def test_grouping_and_summary(self):
        self.assertEqual(issues.ungrouped(self.con, "audio"),
                         ["background noise in the cell", "shielding gas noise masks the signal"])
        reply = json.dumps({"results": [{"n": 1, "category": "Ambient and machine noise"},
                                        {"n": 2, "category": "Process noise masking the signal"},
                                        {"n": 7, "category": "Ambient and machine noise"}]})   # 7: no such issue
        with mock.patch.object(vision, "_claude_reply", return_value=(reply, {"extractor": "test"}, "$0")):
            self.assertEqual(issues.group(self.con, ["audio"], log=lambda *_: None), {"audio": 2})
        self.assertEqual(issues.ungrouped(self.con, "audio"), [])
        sm = issues.summary(self.con, "audio")
        self.assertEqual(sm["total"], 3)
        self.assertEqual([(g["category"], g["n"], g["n_papers"]) for g in sm["table"]],
                         [("Ambient and machine noise", 2, 2), ("Process noise masking the signal", 1, 1)])

    def test_unknown_category_is_not_stored(self):
        reply = json.dumps({"results": [{"n": 1, "category": "Made-up category"}]})
        with mock.patch.object(vision, "_claude_reply", return_value=(reply, {"extractor": "test"}, "$0")):
            issues.group(self.con, ["audio"], log=lambda *_: None)
        self.assertEqual(len(issues.ungrouped(self.con, "audio")), 2)

    def test_schema_lists_every_category(self):
        s = issues.schema("vision")
        enum = s["properties"]["results"]["items"]["properties"]["category"]["enum"]
        self.assertEqual(enum, list(issues.CATEGORIES["vision"]) + ["Other"])
        self.assertLessEqual(len(issues.CATEGORIES["vision"]), 8)        # 8 palette colours, Other is grey
        self.assertLessEqual(len(issues.CATEGORIES["audio"]), 8)

    def test_camera_schema_has_issues(self):
        self.assertIn("issues", vision.CAMERA["properties"])
        self.assertIn("issues", vision.LISTS)


class Pie(unittest.TestCase):
    def test_fixed_colours_follow_the_category(self):
        from defecttool.web import pie
        p = pie([("A", 1), ("B", 5), ("C", 2)], colours={"A": "var(--pie-1)", "B": "var(--pie-2)"})
        self.assertEqual([(s["name"], s["colour"]) for s in p["slices"]],
                         [("B", "var(--pie-2)"), ("C", "var(--pie-rest)"), ("A", "var(--pie-1)")])


if __name__ == "__main__":
    unittest.main()
