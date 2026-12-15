import unittest

from defecttool.support import hints
from defecttool.vocab import Term, Vocab

VOCAB = Vocab([Term("defect", "Cracking", aliases=["hot cracking", "crack"]),
               Term("sensor", "Microphone", aliases=["audio"])])
EX = {"defect_type": "Cracking"}


def det(quote, result="detected", signal="audio features"):
    return {"sensor": "Microphone", "timing": "in_situ", "purpose": "detection", "result": result,
            "signal": signal, "evidence": [{"page": 3, "quote": quote}]}


class Hints(unittest.TestCase):
    def test_equipment_only_quote_is_suspect(self):
        h = hints(EX, "detections", det("a Devine M-Mic USB BK microphone was attached to the welding arm"), VOCAB)
        self.assertTrue(any("neither the defect" in x for x in h))

    def test_quote_about_result_passes(self):
        q = "the random forest model achieved an accuracy of 91.1% for Inconel 718"
        self.assertEqual(hints(EX, "detections", det(q, signal="accuracy 91.1%"), VOCAB), [])

    def test_number_not_in_quote(self):
        h = hints(EX, "causes", {"text": "Travel speed above 500 mm/min",
                                  "evidence": [{"page": 1, "quote": "higher travel speed caused humps along the wall"}]}, VOCAB)
        self.assertTrue(any("500" in x for x in h))

    def test_missed_needs_failure_wording(self):
        h = hints(EX, "detections", det("the audio signal showed peaks during each crack event", result="missed"), VOCAB)
        self.assertTrue(any("missed" in x for x in h))

    def test_defect_fact_must_name_defect(self):
        h = hints(EX, "defect", {"text": "cracks", "evidence": [{"page": 2, "quote": "the wall was cut into slices for testing"}]}, VOCAB)
        self.assertTrue(h)
        ok = hints(EX, "defect", {"text": "cracks", "evidence": [{"page": 2, "quote": "micrographs show hot cracking along the grain boundaries"}]}, VOCAB)
        self.assertEqual(ok, [])


if __name__ == "__main__":
    unittest.main()


class AlloyNumbers(unittest.TestCase):
    def test_alloy_grade_in_claim_is_not_a_missing_number(self):
        ex = {"defect_type": "Spatter", "material": "Aluminium Alloys", "material_detail": "ER5356, 0.89 mm wire"}
        fact = {"sensor": "Microphone", "timing": "in_situ", "purpose": "detection", "result": "detected",
                "signal": "more spatter for 5356", "evidence": [{"page": 1, "quote": "the audio signal showed more spatter peaks"}]}
        self.assertEqual(hints(ex, "detections", fact, VOCAB), [])

    def test_other_numbers_still_checked(self):
        ex = {"defect_type": "Spatter", "material_detail": "ER5356"}
        fact = {"text": "spatter rose at 250 A", "evidence": [{"page": 1, "quote": "spatter rose at higher current"}]}
        self.assertTrue(hints(ex, "causes", fact, VOCAB))
