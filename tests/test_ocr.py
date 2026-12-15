import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import extract, ocr, pdftext
from defecttool.refs import parse
try:
    from tests.test_finders import tiny_pdf
except ImportError:            # run as: python -m unittest discover -s tests
    from test_finders import tiny_pdf


class ScannedPages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pages_without_text_are_ocrd_and_noted(self):
        pdf = tiny_pdf(self.dir / "Scanned paper.pdf", [""])          # one page, no text layer
        with mock.patch.object(ocr, "ocr_pages", lambda pdf, pages, log=print: {1: "Porosity in WAAM walls " * 20}), \
                mock.patch.object(ocr, "version", lambda: "tesseract test"):
            out = pdftext.extract(pdf, out_dir=self.dir, log=lambda m: None)
        self.assertIn("Porosity in WAAM walls", out.read_text())
        note = json.loads((self.dir / "scanned-paper.ocr.json").read_text())
        self.assertEqual(note["pages"], [1])

    def test_pages_with_text_are_left_alone(self):
        pdf = tiny_pdf(self.dir / "Normal paper.pdf", ["A real text layer that is long enough to count as text. " * 3])
        with mock.patch.object(ocr, "ocr_pages", side_effect=AssertionError("OCR should not run")):
            out = pdftext.extract(pdf, out_dir=self.dir, log=lambda m: None)
        self.assertIn("real text layer", out.read_text())
        self.assertFalse((self.dir / "normal-paper.ocr.json").exists())


class OddCharacters(unittest.TestCase):
    def test_lone_surrogates_are_dropped_so_the_text_saves(self):
        page = mock.MagicMock()
        page.extract_text.return_value = "Model for liquid metal transfer \udc8f in WAAM " * 10
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pdftext, "PdfReader", lambda path: mock.MagicMock(pages=[page])):
            out = pdftext.extract(Path(tmp) / "odd.pdf", out_dir=Path(tmp), log=lambda m: None)
            self.assertIn("liquid metal transfer  in WAAM", out.read_text())


class NoTextNoCall(unittest.TestCase):
    def test_extraction_refuses_a_paper_with_no_readable_text(self):
        con = mock.MagicMock()
        con.execute.return_value.fetchone.return_value = {"slug": "scan", "pdf_file": "scan.pdf"}
        msgs = []
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "scan.txt").write_text("=== PAGE 1 ===\n\n=== PAGE 2 ===\nPaper\n")
            with mock.patch.object(extract, "TEXT_DIR", Path(tmp)):
                self.assertIsNone(extract.prepare(con, "scan", None, log=msgs.append))
        self.assertIn("no readable text", msgs[0])


class OcrReferences(unittest.TestCase):
    def test_reference_paragraphs_with_garbled_superscripts(self):
        refs = ("'B. Chassignole, D. Villard and R. Elguerjouma, Rev. Prog. QNDE 20,\n1325-32 (2000).\n\n"
                "? J. Moysan, A. Apfel and B. Chassignole, Int. J. Pres. Ves. & Piping 80, 77-85\n(2003).\n\n"
                "“ EP. Papadakis, J. of Testing & Eval. 12 (5), 273-\n279 (1984).\n\n"
                "> P. He, Ultrasonics 37, 67-70 (1999).\n")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "p.txt"
            f.write_text("=== PAGE 1 ===\n" + "Body text. " * 300 + "\nREFERENCES\n\n" + refs)
            entries = parse(f)
        self.assertEqual(len(entries), 4)
        self.assertTrue(entries[1].startswith("J. Moysan"))
        self.assertTrue(entries[3].startswith("P. He"))


if __name__ == "__main__":
    unittest.main()
