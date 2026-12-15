import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import DB_PATH, db, drafts, localprompt
from defecttool.vocab import Vocab


class Guide(unittest.TestCase):
    def test_lists_every_canonical_name_and_fixed_choice(self):
        vocab = Vocab.load()
        guide = localprompt.category_guide(vocab)
        for t in vocab.terms:
            self.assertIn(f"- {t.name}", guide)
        for value in sorted(drafts.TIMINGS | drafts.PURPOSES | drafts.RESULTS):
            self.assertIn(f"`{value}`", guide)

    def test_switch_off(self):
        with mock.patch.dict(os.environ, {"LMSTUDIO_GUIDE": "0"}):
            self.assertEqual(localprompt.augment("BASE"), "BASE")


@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")
class WorkedExamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with mock.patch.object(localprompt, "EXAMPLES_FILE", Path(cls.tmp.name) / "ex.md"):
            cls.text = localprompt.build_examples(db.connect())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def blocks(self):
        return re.findall(r"Paper text \(excerpt\):\n```\n(.*?)\n```\nAnswer:\n```json\n(.*?)\n```", self.text, re.S)

    def test_every_quote_is_in_its_excerpt_word_for_word(self):
        blocks = self.blocks()
        self.assertGreaterEqual(len(blocks), 2)
        for excerpt, answer in blocks:
            norm = re.sub(r"\s+", " ", excerpt)
            for ex in json.loads(answer)["examples"]:
                for key in ("defect", "causes", "detections", "mitigations"):
                    for fact in ex[key]:
                        for ev in fact["evidence"]:
                            self.assertIn(re.sub(r"\s+", " ", ev["quote"]), norm)
                            self.assertIn(f"=== PAGE {ev['page']} ===", excerpt)

    def test_answers_are_valid_drafts(self):
        for _, answer in self.blocks():
            self.assertEqual(drafts.structure_errors(json.loads(answer)), [])

    def test_includes_an_empty_answer(self):
        self.assertTrue(any(json.loads(a)["examples"] == [] for _, a in self.blocks()))

    def test_example_from_the_paper_being_read_is_left_out(self):
        slug = re.search(r"<!-- from (\S+) -->", self.text).group(1)
        with mock.patch.object(localprompt, "EXAMPLES_FILE", Path(self.tmp.name) / "ex.md"):
            text = localprompt.examples_text(slug)
        self.assertNotIn(slug, text)
        self.assertEqual(text.count("### Example"), self.text.count("### Example") - 1)


if __name__ == "__main__":
    unittest.main()
