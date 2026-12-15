"""Downloading free copies of adjacent-field items: where it looks, what it saves, and that nothing else is touched."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import adjacent_fetch as af, db
from defecttool.vocab import Vocab

PDF = b"%PDF-1.4\n%fake\n"


class Links(unittest.TestCase):
    def test_doi_and_arxiv(self):
        self.assertEqual(af.doi_in("https://doi.org/10.3390/MA15072676"), "10.3390/ma15072676")
        self.assertEqual(af.doi_in("https://link.springer.com/article/10.1007/s00170-021-08411-6"), "10.1007/s00170-021-08411-6")
        self.assertIsNone(af.doi_in("https://patents.google.com/patent/US4024522"))
        self.assertEqual(af.arxiv_pdf("https://arxiv.org/abs/2401.01234v2"), "https://arxiv.org/pdf/2401.01234")

    def test_candidates_order(self):
        with mock.patch.object(af.refsmod, "openalex_lookup", return_value={"best_oa_location": {"pdf_url": "https://repo.org/a.pdf"}}), \
                mock.patch("defecttool.finders.semantic_scholar", return_value=["https://s2.org/a.pdf"]):
            got = af.candidates({"url": "https://doi.org/10.1234/x", "kind": "paper", "title": "T"}, log=lambda *_: None)
        self.assertEqual([u for _, u in got], ["https://doi.org/10.1234/x", "https://repo.org/a.pdf", "https://s2.org/a.pdf"])

    def test_title_lookup_and_openalex_budget(self):
        state = {}
        with mock.patch.object(af.refsmod, "crossref_lookup", return_value=("10.2/y", "ok")), \
                mock.patch.object(af.refsmod, "openalex_lookup", side_effect=af.refsmod.BudgetExhausted("out")), \
                mock.patch("defecttool.finders.semantic_scholar", return_value=[]):
            got = af.candidates({"url": None, "kind": "paper", "title": "A paper"}, log=lambda *_: None, state=state)
            self.assertTrue(state["openalex_out"])
            af.candidates({"url": None, "kind": "paper", "title": "Another"}, log=lambda *_: None, state=state)
        self.assertEqual(got, [("the DOI", "https://doi.org/10.2/y")])

    def test_page_text(self):
        html = "<html><head><style>x{}</style><script>bad()</script></head><body><nav>menu</nav><p>Eddy current &amp; cracks</p><p>Line two</p></body></html>"
        self.assertEqual(af.page_text(html), "Eddy current & cracks\nLine two")


class Fetching(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for target, value in ((af, "DATA"), (af, "FILES")):
            p = mock.patch.object(target, value, root if value == "DATA" else root / "adjacent" / "files")
            p.start(); self.addCleanup(p.stop)
        rows = [("Patents", "patent", "A patent", "https://patents.google.com/patent/US1"),
                ("News and industry", "news", "Some news", "https://news.example.org/a"),
                ("Other", "paper", "Closed paper", "https://doi.org/10.9/z")]
        for fl, k, ti, u in rows:
            self.con.execute("INSERT INTO adjacent_items (field, kind, title, url, status, added_by, added_on) "
                             "VALUES (?, ?, ?, ?, 'verified', 'test', '2026-12-03')", (fl, k, ti, u))

    def counts(self):
        return {t: self.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("papers", "pile", "examples", "refs")}

    def fake_download(self, url, dest, **kw):
        if "patents.google" in url:
            dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(PDF)
            return True, "0.0 MB, from the PDF link on the landing page"
        return False, "HTTP 403"

    def test_fetch_saves_pdfs_pages_and_misses(self):
        before = self.counts()
        page = "<p>" + "Eddy current inspection of welds finds cracks early. " * 20 + "</p>"
        with mock.patch.object(af.refsmod, "download_pdf", side_effect=self.fake_download), \
                mock.patch.object(af, "pdf_text", return_value=("[page 1]\nhello", 1)), \
                mock.patch.object(af, "get_page", return_value=page), \
                mock.patch.object(af.refsmod, "openalex_lookup", return_value={}), \
                mock.patch("defecttool.finders.semantic_scholar", return_value=[]):
            stats = af.fetch(self.con, None, log=lambda *_: None)
        self.assertEqual(stats, {"pdf": 1, "page": 1, "none": 1, "failed": 0})
        r = {x["title"]: dict(x) for x in self.con.execute("SELECT * FROM adjacent_items")}
        self.assertEqual(r["A patent"]["file_status"], "pdf")
        self.assertTrue((af.DATA / r["A patent"]["file"]).read_bytes().startswith(b"%PDF"))
        self.assertTrue((af.DATA / r["A patent"]["file"]).with_suffix(".txt").exists())
        self.assertEqual(r["Some news"]["file_status"], "page")
        self.assertIn("Eddy current", (af.DATA / r["Some news"]["file"]).read_text())
        self.assertEqual((r["Closed paper"]["file_status"], r["Closed paper"]["file"]), ("none", None))
        self.assertEqual(af.pending(self.con), [])
        self.assertEqual(af.pending(self.con, retry=True), [])                 # no free copy: not retried in bulk
        self.con.execute("UPDATE adjacent_items SET file_status = 'failed' WHERE id = ?", (r["Closed paper"]["id"],))
        self.assertEqual(af.pending(self.con, retry=True), [r["Closed paper"]["id"]])
        self.assertEqual(self.counts(), before)                    # the paper database is untouched

    def test_network_trouble_is_failed_not_none(self):
        with mock.patch.object(af.refsmod, "download_pdf", return_value=(False, "network error: timed out")), \
                mock.patch.object(af.refsmod, "openalex_lookup", return_value={}), \
                mock.patch("defecttool.finders.semantic_scholar", return_value=[]):
            res = af.fetch_one({"id": 9, "url": "https://doi.org/10.9/z", "kind": "paper", "title": "X"}, log=lambda *_: None)
        self.assertEqual(res["status"], "failed")

    def test_one_bad_item_does_not_stop_the_rest(self):
        with mock.patch.object(af, "fetch_one", side_effect=[RuntimeError("boom"), {"status": "none", "file": None, "pages": None, "note": "n"},
                                                             {"status": "none", "file": None, "pages": None, "note": "n"}]):
            stats = af.fetch(self.con, None, log=lambda *_: None)
        self.assertEqual((stats["failed"], stats["none"]), (1, 2))


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Route(unittest.TestCase):
    def test_missing_and_outside_files_are_refused(self):
        from defecttool.web import app
        c = app.test_client()
        self.assertEqual(c.get("/adjacent/file/999999999").status_code, 404)
        self.assertEqual(c.get("/adjacent?copy=1").status_code, 200)


if __name__ == "__main__":
    unittest.main()
