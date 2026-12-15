import unittest

from defecttool.drafts import structure_errors
from defecttool.verify import check_draft, check_quote, compact
from defecttool.vocab import Term, Vocab

PAGES = {
    1: "Introduction. Porosity is a common defect in WAAM of aluminium alloys.",
    2: "Th erefore the oxi- dation anomalies create peaks in the spectral emis- sion when they occur.",
    3: "Walls were built at gas ﬂow rates of 10, 8, 6 and 4 l/min with argon shielding.",
}
VOCAB = Vocab([Term("defect", "Oxidation", aliases=["oxidation anomaly"]),
               Term("material", "Aluminium Alloys", aliases=["aluminium"]),
               Term("sensor", "Optical Emission Spectroscopy", aliases=["spectrometer"])])


def check(page, quote):
    return check_quote(PAGES, {p: compact(t) for p, t in PAGES.items()}, page, quote)


class QuoteMatching(unittest.TestCase):
    def test_found_despite_pdf_spacing_and_hyphenation(self):
        c = check(2, "therefore the oxidation anomalies create peaks in the spectral emission")
        self.assertEqual(c.result, "found")

    def test_ligature_matches(self):
        self.assertEqual(check(3, "walls were built at gas flow rates of 10").result, "found")

    def test_wrong_page_reports_actual_page(self):
        c = check(1, "walls were built at gas flow rates of 10")
        self.assertEqual((c.result, c.found_page), ("wrong_page", 3))

    def test_paraphrase_is_not_found(self):
        self.assertEqual(check(2, "oxidation makes the spectrum spike when it happens").result, "not_found")

    def test_short_quote_noted(self):
        self.assertIn("only", check(1, "Porosity is common").note)


class DraftChecks(unittest.TestCase):
    def draft(self, quote_page=2):
        return {
            "paper": {"title": "T", "paper_type": "experiment"},
            "examples": [{
                "defect_type": "oxidation anomaly", "material": "aluminium", "induced": True,
                "defect": [{"text": "anomalies", "evidence": [{"page": quote_page,
                            "quote": "the oxidation anomalies create peaks in the spectral emission"}]}],
                "detections": [{"sensor": "spectrometer", "timing": "in_situ", "purpose": "detection",
                                "result": "detected", "signal": "peaks",
                                "evidence": [{"page": 2, "quote": "create peaks in the spectral emission when they occur"}]}],
            }],
        }

    def test_good_draft_verifies_and_aliases_resolve(self):
        d = self.draft()
        self.assertEqual(structure_errors(d), [])
        [ec] = check_draft(d, PAGES, VOCAB)
        self.assertEqual(ec.status, "verified", ec.problems)

    def test_wrong_page_flags_example(self):
        [ec] = check_draft(self.draft(quote_page=1), PAGES, VOCAB)
        self.assertEqual(ec.status, "flagged")

    def test_unknown_sensor_flags_example(self):
        d = self.draft()
        d["examples"][0]["detections"][0]["sensor"] = "Magic Wand"
        [ec] = check_draft(d, PAGES, VOCAB)
        self.assertTrue(any("Magic Wand" in p for p in ec.problems))

    def test_bad_timing_is_structure_error(self):
        d = self.draft()
        d["examples"][0]["detections"][0]["timing"] = "during"
        self.assertTrue(structure_errors(d))


if __name__ == "__main__":
    unittest.main()
