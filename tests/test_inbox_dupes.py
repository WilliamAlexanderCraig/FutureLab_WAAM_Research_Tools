"""Dropping PDFs in: the same paper twice, long titles that start alike, junk PDF titles, one bad file."""

from unittest import mock

import defecttool
from defecttool import finders, refs
from defecttool.pdftext import slug_for

from tests.test_finders import Base, tiny_pdf

LONG = ("Enhanced interface strength in steel-nickel bimetallic component fabricated using wire arc additive "
        "manufacturing with interweaving deposition strategy")


class Names(Base):
    def setUp(self):
        super().setUp()
        self.pdfs, self.text = self.dir / "pdfs", self.dir / "text"
        self.pdfs.mkdir()
        self.text.mkdir()
        for p in (mock.patch.object(defecttool, "PDF_DIR", self.pdfs), mock.patch.object(refs, "TEXT_DIR", self.text)):
            p.start()
            self.patches.append(p)

    def add_paper(self, slug, title, pdf_file):
        self.con.execute("INSERT INTO papers (slug, title, pdf_file) VALUES (?, ?, ?)", (slug, title, pdf_file))
        self.con.commit()

    def test_second_copy_gets_its_own_id_even_with_a_long_title(self):
        name = LONG[:120]
        first = refs.free_pdf_name(self.con, name, None)
        self.add_paper(slug_for(first), LONG, first.name)
        first.write_bytes(b"%PDF")
        second = refs.free_pdf_name(self.con, name, "10.1016/j.jmst.2020.04.019")
        self.assertNotEqual(slug_for(second), slug_for(first))
        self.assertFalse(second.exists())

    def test_an_existing_text_file_is_never_reused(self):
        (self.text / "short-title-here.txt").write_text("someone else's text")
        p = refs.free_pdf_name(self.con, "Short title here", None)
        self.assertNotEqual(slug_for(p), "short-title-here")

    def test_known_paper_by_same_file_or_title(self):
        stored = tiny_pdf(self.pdfs / "stored.pdf", ["anything"])
        self.add_paper("stored", "Grain refinement of wire arc additively manufactured titanium by pulsing", "stored.pdf")
        same = self.dir / "copy.pdf"
        same.write_bytes(stored.read_bytes())
        self.assertEqual(finders.known_paper(self.con, same, "", None), "stored")
        other = tiny_pdf(self.dir / "other.pdf", ["different file"])
        self.assertEqual(finders.known_paper(
            self.con, other, "Journal X. Grain refinement of wire arc additively manufactured titanium by pulsing. "
            "Authors", None), "stored")
        self.assertIsNone(finders.known_paper(self.con, other, "an unrelated paper about welding robots", None))

    def test_junk_titles_are_ignored(self):
        for junk in ("Author template for journal articles", "Microsoft Word - draft3.docx", "untitled document"):
            self.assertTrue(finders.JUNK_TITLE.search(junk), junk)
        self.assertFalse(finders.JUNK_TITLE.search("Porosity in wire arc additive manufacturing of aluminium"))

    def test_one_bad_file_does_not_stop_the_rest(self):
        inbox = self.dir / "inbox"
        inbox.mkdir(exist_ok=True)
        tiny_pdf(inbox / "a.pdf", ["first unrelated paper about robots"])
        tiny_pdf(inbox / "b.pdf", ["https://doi.org/10.1016/j.addma.2018.03.020"])
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise RuntimeError("disk full")
        logs = []
        with mock.patch.object(refs, "add_pdf", boom):
            stats = finders.match_inbox(self.con, log=logs.append)
        self.assertEqual(stats["matched"], 1)             # b.pdf still matched its paper on the list
        self.assertTrue(any("couldn't add" in m and "a.pdf" in m for m in logs))
        self.assertTrue((inbox / "a.pdf").exists())        # left in the inbox to try again
