"""Which no-free-copy papers to get first, and the wider (wire-fed) search scope."""

import unittest
from unittest import mock

from defecttool import priority
from defecttool.refs import screen


def row(title, cited=0, doi=None):
    return {"title": title, "match_text": title, "doi": doi, "cited": [f"p{i}" for i in range(cited)],
            "rel": {"scope": "wire-arc"}, "year": "2022"}


class Score(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(priority, "cached_work",
                                       lambda doi: {"abstract": "", "institutions": {"I1": "Cranfield University"}} if doi else {})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_reasons_add_up(self):
        s = priority.score(row("Arc sound and welding current monitoring for porosity detection in WAAM", 2, "10.1/x"),
                           {"I1": ("Cranfield University", 122)})
        why = dict(s["why"])
        self.assertEqual(why["cited by 2 of your papers"], 6)
        self.assertEqual(why["arc current and voltage + microphone / acoustic"], 20)
        self.assertEqual((why["defects"], why["monitoring or detection"]), (6, 4))
        self.assertEqual(why["Cranfield University (122 papers in the database)"], 12)
        self.assertEqual(s["priority"], 48)

    def test_review_and_caps(self):
        s = priority.score(row("A review of camera, arc current and acoustic sensing", 20), {})
        why = dict(s["why"])
        self.assertEqual(why["cited by 20 of your papers"], 30)          # capped
        self.assertEqual(why["vision + arc current and voltage + microphone / acoustic"], 20)   # capped
        self.assertEqual(why["a review"], -6)

    def test_ultrasonic_imaging_is_not_vision(self):
        self.assertNotIn("vision", priority.score(row("Ultrasonic phased array imaging of WAAM parts"), {})["sensors"])
        self.assertIn("vision", priority.score(row("High-speed camera observation of the WAAM melt pool"), {})["sensors"])

    def test_sound_meaning_defect_free_is_not_acoustic(self):
        self.assertNotIn("microphone / acoustic", priority.score(row("Sound deposits of tool steel by WAAM"), {})["sensors"])
        self.assertIn("microphone / acoustic", priority.score(row("Arc sound signals for porosity in WAAM"), {})["sensors"])

    def test_rank_orders_by_priority(self):
        ranked = sorted([row("Bead geometry of WAAM walls", 1), row("Vision-based porosity detection in WAAM", 1)],
                        key=lambda r: -priority.score(r, {})["priority"])
        self.assertTrue(ranked[0]["title"].startswith("Vision"))


class Scope(unittest.TestCase):
    def test_wire_laser_and_eb_are_suggested(self):
        r = screen("In-situ monitoring of wire laser additive manufacturing using a coaxial camera for defect detection")
        self.assertTrue(r["suggested"]); self.assertEqual(r["scope"], "wire-laser or wire-EB")
        self.assertTrue(screen("Porosity in wire-feed electron beam additive manufacturing of Ti-6Al-4V")["suggested"])

    def test_powder_laser_stays_out(self):
        self.assertFalse(screen("Melt pool monitoring in laser powder bed fusion with a high speed camera")["suggested"])
        self.assertFalse(screen("Laser directed energy deposition with blown powder: crack detection")["suggested"])

    def test_wire_arc_unchanged(self):
        self.assertEqual(screen("Arc sound based porosity detection in WAAM")["scope"], "wire-arc")


if __name__ == "__main__":
    unittest.main()


class Papers(unittest.TestCase):
    def test_waiting_papers_ranked_by_the_same_rules(self):
        import sqlite3
        from defecttool import db
        from defecttool.vocab import Vocab
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        con.execute("INSERT INTO papers (slug, title, doi, extracted) VALUES "
                    "('a', 'Thermal modelling of WAAM walls', '10.1/a', 0), "
                    "('b', 'Arc sound based porosity detection in WAAM', '10.1/b', 0), "
                    "('c', 'Citing paper', '10.1/c', 1)")
        con.execute("INSERT INTO refs (paper_id, n, text, doi) VALUES (3, 1, 'x', '10.1/b')")
        with mock.patch.object(priority, "cached_work", lambda doi: {}), \
                mock.patch.object(priority, "_paper_head", lambda slug: ""):
            ranked = priority.rank_papers(con, ["a", "b"])
        self.assertEqual([r["slug"] for r in ranked], ["b", "a"])
        self.assertIn(("cited by 1 of your papers", 3), ranked[0]["why"])
        self.assertIn("microphone / acoustic", ranked[0]["sensors"])



class Speed(unittest.TestCase):
    def test_scores_are_remembered_until_a_row_changes(self):
        import sqlite3
        from defecttool import db
        from defecttool.vocab import Vocab
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        calls = []
        real = priority.score
        with mock.patch.object(priority, "score", lambda r, i: calls.append(r["title"]) or real(r, i)), \
                mock.patch.object(priority, "cached_work", lambda doi: {}):
            rows = [dict(row("Camera monitoring of WAAM porosity", 1), id=1)]
            priority.rank(con, rows)
            priority.rank(con, [dict(rows[0])])                       # same row: not scored again
            priority.rank(con, [dict(rows[0], title="Changed title")])   # changed: scored again
        self.assertEqual(calls, ["Camera monitoring of WAAM porosity", "Changed title"])

    def test_examples_page_is_paged(self):
        from defecttool import web
        with web.app.test_request_context("/"):
            self.assertEqual(web.EXAMPLES_PER_PAGE, 100)
