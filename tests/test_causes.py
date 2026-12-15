"""Cause-and-effect links: label cleaning, the checks, saving, and reusing kept replies."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import causes, db
from defecttool.vocab import Vocab

CAUSE = {"fact_id": 1, "example_id": 1, "paper_id": 1, "defect": "Keyhole",
         "text": "High current and small nozzle diameter increasing arc pressure.",
         "quotes": ["the higher current and the smaller nozzle raise the arc pressure"], "mechanism": ""}


def link(src, st, dst, sty="process parameter", dty="mechanism", state="high"):
    return {"from": src, "from_type": sty, "from_state": state, "to": dst, "to_type": dty}


GOOD = {"n": 1, "keep": True, "dropped_because": "", "links": [
    link("welding current", "", "arc pressure"), link("nozzle diameter", "", "arc pressure", state="low"),
    link("arc pressure", "", "keyhole", sty="mechanism", dty="defect")]}


class Labels(unittest.TestCase):
    def test_direction_words_move_off_the_label(self):
        self.assertEqual(causes.clean_label("Excessive heat input."), "heat input")
        self.assertEqual(causes.clean_label("too high travel speed"), "travel speed")
        self.assertEqual(causes.clean_label("lack of shielding gas coverage"), "shielding gas coverage")
        self.assertEqual(causes.clean_label("CO2 shielding gas"), "CO2 shielding gas")

    def test_grounded(self):
        src = "High current and small nozzle diameter increasing arc pressure"
        self.assertTrue(causes.grounded("arc pressure", src))
        self.assertTrue(causes.grounded("currents", src))
        self.assertFalse(causes.grounded("melt pool depression", src))


class Check(unittest.TestCase):
    def test_good_chain(self):
        r = causes.check(CAUSE, GOOD)
        self.assertEqual(r["status"], "verified", r["problems"])
        self.assertEqual(r["links"][-1]["dst"], "Keyhole")                 # the defect as given, canonical
        self.assertEqual([l["src_state"] for l in r["links"]], ["high", "low", "high"])
        self.assertTrue(all(l["grounded"] for l in r["links"]))             # "welding current": half its words

    def test_loose_end_and_no_link_to_the_defect_are_flagged(self):
        r = causes.check(CAUSE, {"n": 1, "keep": True, "dropped_because": "",
                                 "links": [link("welding current", "", "arc pressure")]})
        self.assertIn("no link reaches the defect", r["problems"])
        self.assertIn("loose end: arc pressure", r["problems"])

    def test_dropped(self):
        r = causes.check(CAUSE, {"n": 1, "keep": False, "dropped_because": "defect drilled on purpose", "links": []})
        self.assertEqual((r["keep"], r["dropped"], r["links"]), (False, "defect drilled on purpose", []))

    def test_other_defects_get_their_canonical_name(self):
        c = CAUSE | {"defect": "Porosity", "text": "spatter falling into the pool", "quotes": []}
        r = causes.check(c, {"n": 1, "keep": True, "dropped_because": "",
                             "links": [link("spatter", "", "porosity", sty="defect", dty="defect", state="present")]})
        self.assertEqual((r["links"][0]["src"], r["links"][0]["dst"]), ("Spatter", "Porosity"))


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [mock.patch.object(causes, "CAUSES_DIR", d), mock.patch.object(causes, "REPLIES", d / "r.jsonl")]
        for p in self.patches:
            p.start()
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        c = self.con
        c.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'p1', 'Keyholes')")
        did = c.execute("SELECT id FROM terms WHERE kind = 'defect' AND name = 'Keyhole'").fetchone()
        did = did[0] if did else db.get_or_add_term(c, "defect", "Keyhole")
        c.execute("INSERT INTO examples (id, paper_id, defect_id, status) VALUES (1, 1, ?, 'verified')", (did,))
        c.execute("INSERT INTO facts (id, example_id, kind, text) VALUES (1, 1, 'cause', ?)", (CAUSE["text"],))
        c.execute("INSERT INTO evidence (fact_id, page, quote, result) VALUES (1, 2, ?, 'found')", (CAUSE["quotes"][0],))
        c.commit()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_run_saves_links_and_reuses_the_reply(self):
        reply = (json.dumps({"results": [GOOD]}), {"extractor": "test", "cost_usd": 0.001}, "$0.001")
        with mock.patch.object(causes.vis, "_claude_reply", return_value=reply) as call:
            st = causes.run(self.con, log=lambda *_: None)
        self.assertEqual((st["done"], call.call_count), (1, 1))
        self.assertEqual(self.con.execute("SELECT count(*) FROM cause_links").fetchone()[0], 3)
        self.assertEqual(causes.to_do(self.con), [])
        # the paper is re-extracted: the fact comes back with a new id, and the kept reply is used for free
        self.con.execute("DELETE FROM facts WHERE id = 1")
        self.con.execute("INSERT INTO facts (id, example_id, kind, text) VALUES (7, 1, 'cause', ?)", (CAUSE["text"],))
        self.con.execute("INSERT INTO evidence (fact_id, page, quote, result) VALUES (7, 2, ?, 'found')", (CAUSE["quotes"][0],))
        self.con.commit()
        self.assertEqual(self.con.execute("SELECT count(*) FROM cause_links").fetchone()[0], 0)   # cascaded away
        with mock.patch.object(causes.vis, "_claude_reply") as call:
            st = causes.run(self.con, log=lambda *_: None)
        self.assertEqual((st["reused"], call.call_count), (1, 0))
        self.assertEqual(self.con.execute("SELECT count(*) FROM cause_links WHERE fact_id = 7").fetchone()[0], 3)

    def test_unanswered_causes_are_tried_again_in_smaller_batches(self):
        good = (json.dumps({"results": [GOOD]}), {"extractor": "test"}, "$0")
        with mock.patch.object(causes.vis, "_claude_reply", side_effect=[None, good]) as call:   # first: cut off
            st = causes.run(self.con, log=lambda *_: None)
        self.assertEqual((call.call_count, st["done"], st["failed"]), (2, 1, 0))

    def test_schema_has_no_nullable_fields(self):
        self.assertNotIn("anyOf", json.dumps(causes.SCHEMA))


if __name__ == "__main__":
    unittest.main()
