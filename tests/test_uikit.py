"""The UI kit tab: the real data its elements use, the page, and opening a paper's PDF by its id."""
import sqlite3
import unittest
from unittest import mock

from defecttool import DB_PATH, db
from defecttool.vocab import Vocab


class Data(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())

    def test_sample(self):
        from defecttool import web
        pid = self.con.execute("INSERT INTO papers (slug, title, year, extracted, pdf_file, extractor) VALUES "
                               "('p', 'Pores by sound', 2024, 1, 'p.pdf', 'claude-opus-5-5 via Claude API')").lastrowid
        eid = self.con.execute("INSERT INTO examples (paper_id, defect_id, status) VALUES (?, ?, 'verified')",
                               (pid, db.get_or_add_term(self.con, "defect", "Porosity"))).lastrowid
        fid = self.con.execute("INSERT INTO facts (example_id, kind, text, sensor_id, timing) VALUES "
                               "(?, 'detection', 'A microphone heard the pores', ?, 'in_situ')",
                               (eid, db.get_or_add_term(self.con, "sensor", "Microphone"))).lastrowid
        self.con.execute("INSERT INTO evidence (fact_id, page, quote, result, found_page) VALUES "
                         "(?, 3, 'the microphone signal rose sharply where pores formed', 'found', 4)", (fid,))
        with mock.patch.object(web, "_job_history", return_value=[]), \
                mock.patch.object(web.Path, "is_file", return_value=True):
            d = web.uikit_data(self.con)
        self.assertEqual(d["totals"], {"papers": 1, "extracted": 1, "examples": 1, "verified": 1, "in_situ": 1})
        self.assertEqual(d["table"][0]["by"], "Claude")
        self.assertEqual(d["matrix"], {"defects": ["Porosity"], "sensors": ["Microphone"], "cells": [["Porosity", "Microphone", 1]]})
        self.assertEqual(d["example"]["facts"][0]["page"], 4)                    # the page it was found on
        self.assertEqual(d["pdfs"][0]["slug"], "p")
        self.assertEqual(d["pages"], [])

    def test_empty_database(self):
        from defecttool import web
        with mock.patch.object(web, "_job_history", return_value=[]):
            d = web.uikit_data(self.con)
        self.assertEqual((d["table"], d["example"], d["pdfs"], d["matrix"]["cells"]), ([], None, [], []))


@unittest.skipUnless(DB_PATH.exists(), "needs the paper database")
class Page(unittest.TestCase):
    def test_page_and_pdf_by_id(self):
        from defecttool.web import app
        c = app.test_client()
        r = c.get("/ui")
        self.assertEqual(r.status_code, 200)
        self.assertIn("uikit.js", r.get_data(as_text=True))
        self.assertEqual(c.get("/static/uikit.js").status_code, 200)
        self.assertEqual(c.get("/pdfof/no-such-paper").status_code, 404)
