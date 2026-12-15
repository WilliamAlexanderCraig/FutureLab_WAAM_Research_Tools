import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, finders, pile
from defecttool.vocab import Vocab


def tiny_pdf(path: Path, lines: list[str]) -> Path:
    """A one-page PDF with the given lines of text (no PDF library needed)."""
    text = "BT /F1 10 Tf 40 760 Td 14 TL " + " ".join(f"({l}) Tj T*" for l in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO pile (id, doi, title, source, match_text) VALUES "
                         "(1, '10.1016/j.addma.2018.03.020', 'Non-destructive testing application of radiography and "
                         "ultrasound for wire and arc additive manufacturing', 'references', 'x'), "
                         "(2, NULL, 'Acoustic feature based geometric defect identification in wire arc additive "
                         "manufacturing', 'web search', 'y')")
        self.con.commit()
        self.patches = [mock.patch.object(pile, "PILE_DIR", self.dir / "pile"),
                        mock.patch.object(finders, "INBOX", self.dir / "inbox"),
                        mock.patch.object(finders, "DATA", self.dir),
                        mock.patch.object(finders, "inbox_dirs", lambda: [(self.dir / "inbox", True)]),
                        mock.patch.object(finders, "zotero_dir", lambda: None),       # never your real Zotero
                        mock.patch.object(finders, "TEXT_CACHE", self.dir / "cache" / "inbox_text.json")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class Matching(Base):
    def test_by_doi_on_first_page(self):
        row, _ = finders._match(self.con, "Additive Manufacturing 21 (2018) 298-306 https://doi.org/10.1016/j.addma.2018.03.020")
        self.assertEqual(row["id"], 1)

    def test_by_title_on_first_page(self):
        text = "Virtual and Physical Prototyping\nAcoustic feature based geometric defect identification in wire arc\n" \
               "additive manufacturing\nN. A. Surovi, G. S. Soh"
        row, _ = finders._match(self.con, text)
        self.assertEqual(row["id"], 2)

    def test_unrelated_paper_matches_nothing(self):
        row, doi = finders._match(self.con, "Deep residual learning for image recognition doi:10.1109/cvpr.2016.90")
        self.assertIsNone(row)
        self.assertEqual(doi, "10.1109/cvpr.2016.90")


class Inbox(Base):
    def test_inbox_pdf_attached_to_its_pile_item(self):
        (self.dir / "inbox").mkdir()
        tiny_pdf(self.dir / "inbox" / "lopez2018.pdf",
                 ["Additive Manufacturing 21 (2018) 298-306", "https://doi.org/10.1016/j.addma.2018.03.020"])
        stats = finders.match_inbox(self.con, log=lambda m: None)
        self.assertEqual(stats["matched"], 1)
        row = self.con.execute("SELECT * FROM pile WHERE id = 1").fetchone()
        self.assertEqual(row["status"], "downloaded")
        self.assertTrue((self.dir / row["pdf_file"]).is_file())
        self.assertFalse((self.dir / "inbox" / "lopez2018.pdf").exists())   # moved out of the inbox

    def test_upload_rejects_non_pdf(self):
        fake = self.dir / "notes.pdf"
        fake.write_text("<html>login page</html>")
        with self.assertRaises(ValueError):
            finders.attach(self.con, 1, fake, "test")


class ExtraSources(unittest.TestCase):
    def test_semantic_scholar_ignores_doi_page(self):
        with mock.patch.object(finders, "_get_text", return_value='{"openAccessPdf": {"url": "https://doi.org/10.1/x"}}'):
            self.assertEqual(finders.semantic_scholar("10.1/x"), [])
        with mock.patch.object(finders, "_get_text", return_value='{"openAccessPdf": {"url": "https://repo.ac.uk/x.pdf"}}'):
            self.assertEqual(finders.semantic_scholar("10.1/x"), ["https://repo.ac.uk/x.pdf"])

    def test_arxiv_needs_matching_title(self):
        feed = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Multi-Robot Scan-n-Print for Wire Arc Additive Manufacturing</title>
          <link title="pdf" href="http://arxiv.org/pdf/2401.00001v1" rel="related"/></entry></feed>"""
        with mock.patch.object(finders, "_get_text", return_value=feed):
            self.assertEqual(finders.arxiv("Multi-robot scan-n-print for wire arc additive manufacturing"),
                             ["https://arxiv.org/pdf/2401.00001v1.pdf"])
            self.assertEqual(finders.arxiv("Robotic wire arc additive manufacturing with variable height layers"), [])

    def test_library_link_only_when_configured(self):
        item = {"title": "A title about WAAM porosity monitoring", "doi": "10.1/x", "source": "references"}
        with mock.patch.dict("os.environ", {"LIBRARY_PROXY": "https://ezproxy.example.ac.uk/login?url="}):
            labels = [l for l, _ in finders.links(item)]
        self.assertEqual(labels, ["Google Scholar", "Library"])


if __name__ == "__main__":
    unittest.main()


class PrintedReferenceMatch(Base):
    def test_pdf_matches_a_printed_reference_and_takes_its_title(self):
        from tests.test_pile import ALMEIDA_PAGE, ALMEIDA_REFS
        self.con.execute("INSERT INTO pile (id, doi, title, source, status) VALUES (3, NULL, ?, 'references', 'closed')",
                         (ALMEIDA_REFS[0],))
        self.con.commit()
        row, _ = finders._match(self.con, ALMEIDA_PAGE)
        self.assertEqual(row["id"], 3)
        finders._use_found_title(self.con, row)
        t, mt = self.con.execute("SELECT title, match_text FROM pile WHERE id = 3").fetchone()
        self.assertEqual(t, "Innovative process model of Ti-6Al-4V additive layer manufacturing using cold metal transfer (CMT)")
        self.assertEqual(mt, ALMEIDA_REFS[0])             # the reference as printed is kept

    def test_unrelated_first_page_matches_nothing(self):
        row, _ = finders._match(self.con, "Some other paper entirely about friction stir welding of copper plates")
        self.assertIsNone(row)
