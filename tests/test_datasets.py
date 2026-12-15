"""The dataset pass: links as PDFs print them, the checks against the paper, saving with link checks."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import datasets, db
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
A co-registered dataset from wire arc additive manufacturing. We train a CNN on 1,200 melt pool images.
=== PAGE 7 ===
The dataset is available at Constellation repository (based on Globus)42. Code is at github.com/IFRA-Cranﬁeld/WAAM-
ViD.
=== PAGE 9 ===
42. Oak Ridge National Laboratory (ORNL). https://doi.org/10.13139/ORNLNCCS/2439935 (2024).
"""


def ds(**kw):
    base = {"name": "WAAM co-registered", "origin": "the authors' own data", "kind": "several kinds (multimodal)",
            "description": "in-situ and ex-situ data", "size": "1,200 melt pool images", "availability": "public link",
            "host": "other website", "links": ["https://doi.org/10.13139/ORNLNCCS/2439935"],
            "code_links": ["github.com/IFRA-Cranfield/WAAM-ViD"], "statement": "",
            "evidence": [{"page": 7, "quote": "The dataset is available at Constellation repository (based on Globus)"}]}
    return base | kw


class Links(unittest.TestCase):
    def test_clean_link(self):
        self.assertEqual(datasets.clean_link("doi: 10.5281/zenodo.8058411."), "https://doi.org/10.5281/zenodo.8058411")
        self.assertEqual(datasets.clean_link("github.com/IFRA-Cranﬁeld/WAAM-ViD."), "https://github.com/IFRA-Cranfield/WAAM-ViD")
        self.assertEqual(datasets.clean_link("https://zenodo.org/records/12604782"), "https://zenodo.org/records/12604782")

    def test_link_split_over_lines_and_ligature_found(self):
        squashed = datasets._squash(PAGES)
        self.assertTrue(datasets.link_in_paper("https://github.com/IFRA-Cranfield/WAAM-ViD", squashed))
        self.assertTrue(datasets.link_in_paper("10.13139/ORNLNCCS/2439935", squashed))
        self.assertFalse(datasets.link_in_paper("https://zenodo.org/records/999999", squashed))

    def test_host_from_link(self):
        self.assertEqual(datasets.host_of("https://doi.org/10.5281/zenodo.1", "none"), "Zenodo")
        self.assertEqual(datasets.host_of("https://doi.org/10.13139/ORNLNCCS/2439935", "other website"),
                         "university, national-lab or institutional repository")


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'A co-registered dataset')")
        self.con.commit()
        self.patches = [mock.patch.object(datasets, "TEXT_DIR", d / "text"),
                        mock.patch.object(datasets, "DATASETS_DIR", d / "datasets"),
                        mock.patch.object(datasets, "check_link", return_value="works")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_dataset_in_the_reference_list_is_verified(self):
        got = datasets.check("p1", [ds()])[0]
        self.assertEqual(got["status"], "verified", got["problems"])
        self.assertEqual(got["host"], "university, national-lab or institutional repository")

    def test_made_up_link_and_size_are_flagged(self):
        got = datasets.check("p1", [ds(links=["https://zenodo.org/records/999999"], size="5,000 images")])[0]
        self.assertIn('link "https://zenodo.org/records/999999" isn\'t printed in the paper', got["problems"])
        self.assertIn('size "5,000 images" isn\'t printed in the paper', got["problems"])

    def test_same_link_twice_is_kept_once(self):
        got = datasets.check("p1", [ds(links=["https://doi.org/10.13139/ORNLNCCS/2439935", "10.13139/ORNLNCCS/2439935"])])[0]
        self.assertEqual(len(got["links"]), 1)

    def test_public_without_a_link_is_flagged(self):
        self.assertIn("marked public but no link given", datasets.check("p1", [ds(links=[])])[0]["problems"])

    def test_save_reply_checks_links_and_fills_the_table(self):
        reply = {"uses_learning": True, "datasets": [ds(), ds(name="", availability="on request", links=[])]}
        ok = datasets.save_reply(self.con, "p1", json.dumps(reply), {"extractor": "test"}, "t", log=lambda *_: None)
        self.assertTrue(ok)
        rows = self.con.execute("SELECT * FROM dataset_entries ORDER BY position").fetchall()
        self.assertEqual([r["availability"] for r in rows], ["public link", "on request"])
        self.assertEqual(json.loads(rows[0]["links"])[0]["status"], "works")
        self.assertEqual(self.con.execute("SELECT uses_learning, datasets_by FROM papers").fetchone()[:], (1, "test"))

    def test_data_papers_are_candidates_by_title(self):
        self.con.execute("INSERT INTO papers (slug, title, paper_type) VALUES ('p2', 'A benchmark dataset of weld images', 'experiment')")
        with mock.patch.object(datasets, "ml_mentions", return_value=0):
            self.assertIn("p2", datasets.candidates(self.con))


if __name__ == "__main__":
    unittest.main()
