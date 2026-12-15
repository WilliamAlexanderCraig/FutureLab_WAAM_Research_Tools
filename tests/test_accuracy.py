"""The accuracy pass: the detection list in the prompt, checking figures against the paper, saving results."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import accuracy, db
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
Acoustic defect identification in WAAM.
=== PAGE 6 ===
The testing set was utilized for model assessment. The accuracy of the CNN model was 96.35% on the testing set,
with a precision of 0.95 and a recall of 0.97. The SVM baseline reached an accuracy of 88.1%.
"""


def res(**kw):
    base = {"detections": [1], "method": "CNN on spectrograms", "model": "CNN", "role": "proposed method",
            "task": "porosity vs normal", "target": "overall", "evaluated_on": "held-out test set",
            "dataset": "", "caveats": ["small dataset"],
            "metrics": [{"metric": "accuracy", "name": "accuracy", "printed": "96.35%", "value": 96.35},
                        {"metric": "precision", "name": "precision", "printed": "0.95", "value": 95},
                        {"metric": "recall (sensitivity, detection rate)", "name": "recall", "printed": "0.97", "value": 97}],
            "evidence": [{"page": 6, "quote": "The accuracy of the CNN model was 96.35% on the testing set"}]}
    return base | kw


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        c = self.con
        c.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'A paper')")
        c.execute("INSERT OR IGNORE INTO terms (kind, name) VALUES ('defect', 'Porosity'), ('sensor', 'Microphone')")
        d_id = c.execute("SELECT id FROM terms WHERE kind = 'defect' AND name = 'Porosity'").fetchone()[0]
        s_id = c.execute("SELECT id FROM terms WHERE kind = 'sensor' AND name = 'Microphone'").fetchone()[0]
        c.execute("INSERT INTO examples (paper_id, defect_id, status) VALUES (1, ?, 'verified')", (d_id,))
        c.execute("INSERT INTO facts (example_id, kind, text, sensor_id, timing, purpose, result, fact_key) "
                  "VALUES (1, 'detection', 'high-frequency energy', ?, 'in_situ', 'detection', 'detected', 'ex1.detections.1')",
                  (s_id,))
        c.commit()
        self.patches = [mock.patch.object(accuracy, "TEXT_DIR", d / "text"),
                        mock.patch.object(accuracy, "ACCURACY_DIR", d / "accuracy")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_detection_list(self):
        text = accuracy.detection_list(accuracy.detections(self.con, "p1"))
        self.assertEqual(text, "D1: Porosity - Microphone (in situ, detected): high-frequency energy")

    def test_fraction_and_percent_both_verified(self):
        got = accuracy.check("p1", [res()])
        self.assertEqual(got[0]["status"], "verified", got[0]["problems"])
        self.assertEqual((got[0]["accuracy"], got[0]["precision"], got[0]["recall"], got[0]["f1"]), (96.35, 95, 97, None))

    def test_made_up_figure_is_flagged(self):
        r = res()
        r["metrics"].append({"metric": "F1 score", "name": "F1", "printed": "0.96", "value": 96})
        self.assertIn('F1 "0.96" isn\'t printed in the paper', accuracy.check("p1", [r])[0]["problems"])

    def test_value_not_matching_is_flagged(self):
        r = res()
        r["metrics"][0]["value"] = 93
        self.assertIn('accuracy 93 doesn\'t match "96.35%"', accuracy.check("p1", [r])[0]["problems"])

    def test_other_metric_as_fraction_is_verified(self):
        r = res(metrics=[{"metric": "other", "name": "mAP", "printed": "0.95", "value": 95}])
        self.assertEqual(accuracy.check("p1", [r])[0]["status"], "verified")

    def test_fraction_copied_as_percentage_is_verified(self):
        r = res(metrics=[{"metric": "precision", "name": "precision", "printed": "95%", "value": 95}])
        self.assertEqual(accuracy.check("p1", [r])[0]["status"], "verified")

    def test_no_figures_is_flagged(self):
        self.assertIn("no figures", accuracy.check("p1", [res(metrics=[])])[0]["problems"])

    def test_save_reply_ties_result_to_detection(self):
        reply = {"results": [res(), res(detections=[], model="SVM", role="baseline or comparison",
                                        metrics=[{"metric": "accuracy", "name": "accuracy", "printed": "88.1%", "value": 88.1}])]}
        self.assertTrue(accuracy.save_reply(self.con, "p1", json.dumps(reply), {"extractor": "test"}, "t", log=lambda *_: None))
        rows = self.con.execute("SELECT * FROM accuracy_results ORDER BY position").fetchall()
        self.assertEqual([r["status"] for r in rows], ["verified", "verified"])
        self.assertEqual((rows[0]["fact_key"], rows[1]["fact_key"]), ("ex1.detections.1", None))
        self.assertEqual(rows[1]["accuracy"], 88.1)
        self.assertEqual(json.loads(rows[0]["fact_keys"]), ["ex1.detections.1"])
        self.assertEqual(self.con.execute("SELECT accuracy_by FROM papers").fetchone()[0], "test")

    def test_result_without_figures_is_left_out(self):
        reply = {"results": [res(), res(metrics=[])]}
        accuracy.save_reply(self.con, "p1", json.dumps(reply), {"extractor": "test"}, "t", log=lambda *_: None)
        self.assertEqual(self.con.execute("SELECT count(*) FROM accuracy_results").fetchone()[0], 1)

    def test_space_before_decimal_point(self):
        from defecttool.vision import paper_numbers
        self.assertIn(88.65, paper_numbers("PCA+SVM 88 .65 + 0.08"))

    def test_in_situ_and_ex_situ_filter(self):
        from defecttool.web import accuracy_rows
        accuracy.save_reply(self.con, "p1", json.dumps({"results": [res()]}), {"extractor": "t"}, "t", log=lambda *_: None)
        self.assertEqual(len(accuracy_rows(self.con, {"timing": "in_situ"})), 1)
        self.assertEqual(len(accuracy_rows(self.con, {"timing": "ex_situ"})), 0)

    def test_bad_reply_is_not_saved(self):
        self.assertFalse(accuracy.save_reply(self.con, "p1", '{"sensors": []}', {}, "", log=lambda *_: None))

    def test_schema_has_no_nullable_fields(self):
        self.assertEqual(json.dumps(accuracy.SCHEMA).count('"null"'), 0)


if __name__ == "__main__":
    unittest.main()
