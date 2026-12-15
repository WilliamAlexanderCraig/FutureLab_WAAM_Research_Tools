"""Reading a Zotero library (a copy of its database; read only) and matching its PDFs to the list."""

import os
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from defecttool import finders

from tests.test_finders import Base, tiny_pdf

# the parts of Zotero's schema the tool reads
SCHEMA = """
CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT, key TEXT);
CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value);
CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INT, linkMode INT, contentType TEXT, path TEXT);
CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
INSERT INTO fields VALUES (1, 'title'), (2, 'DOI'), (3, 'extra');
CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
INSERT INTO itemTypes VALUES (1, 'journalArticle'), (2, 'attachment');
"""


class FakeZotero:
    def __init__(self, root: Path):
        self.root = root
        (root / "storage").mkdir(parents=True)
        self.db = sqlite3.connect(root / "zotero.sqlite")
        self.db.executescript(SCHEMA)
        self.n = 0

    def add(self, title, lines, doi=None, extra=None, deleted=False, linked: Path | None = None):
        self.n += 1
        parent, att = 100 + self.n, 200 + self.n
        key = f"KEY{self.n:05d}"
        self.db.execute("INSERT INTO items VALUES (?, 1, ?)", (parent, f"P{self.n:05d}"))
        self.db.execute("INSERT INTO items VALUES (?, 2, ?)", (att, key))
        for field, value in ((1, title), (2, doi), (3, extra)):
            if value:
                vid = self.db.execute("INSERT INTO itemDataValues (value) VALUES (?)", (value,)).lastrowid
                self.db.execute("INSERT INTO itemData VALUES (?, ?, ?)", (parent, field, vid))
        name = f"Author - 2020 - {title[:30]}.pdf"
        if linked:
            pdf, path, mode = tiny_pdf(linked, lines), str(linked), 2
        else:
            (self.root / "storage" / key).mkdir()
            pdf, path, mode = tiny_pdf(self.root / "storage" / key / name, lines), f"storage:{name}", 0
        self.db.execute("INSERT INTO itemAttachments VALUES (?, ?, ?, 'application/pdf', ?)", (att, parent, mode, path))
        if deleted:
            self.db.execute("INSERT INTO deletedItems VALUES (?)", (att,))
        self.db.commit()
        return pdf


class Zotero(Base):
    def setUp(self):
        super().setUp()
        self.z = FakeZotero(self.dir / "Zotero")
        p = mock.patch.object(finders, "zotero_dir", lambda: self.z.root)
        p.start()
        self.patches.append(p)

    def status(self, pid):
        return self.con.execute("SELECT status, note FROM pile WHERE id = ?", (pid,)).fetchone()

    def test_reads_doi_title_and_path(self):
        a = self.z.add("Non-destructive testing application", ["x"], doi="https://doi.org/10.1016/J.ADDMA.2018.03.020")
        b = self.z.add("Something", ["y"], extra="tex.ids: a\nDOI: 10.1234/abc.def")
        self.z.add("Gone", ["z"], doi="10.1/gone", deleted=True)
        items = {i["pdf"]: i for i in finders.zotero_pdfs(self.z.root)}
        self.assertEqual(set(items), {a, b})
        self.assertEqual(items[a]["doi"], "10.1016/j.addma.2018.03.020")
        self.assertEqual(items[b]["doi"], "10.1234/abc.def")

    def test_matches_by_doi_and_leaves_zotero_alone(self):
        pdf = self.z.add("Radiography and ultrasound", ["no doi printed here"], doi="10.1016/j.addma.2018.03.020")
        before = (self.z.root / "zotero.sqlite").read_bytes()
        stats = finders.match_zotero(self.con, log=lambda m: None)
        self.assertEqual(stats["matched"], 1)
        st = self.status(1)
        self.assertEqual(st["status"], "downloaded")
        self.assertTrue(st["note"].startswith("your copy (Zotero"))
        self.assertTrue(pdf.exists())
        self.assertEqual((self.z.root / "zotero.sqlite").read_bytes(), before)
        self.assertEqual(finders.match_zotero(self.con, log=lambda m: None)["matched"], 0)   # not twice

    def test_matches_by_title_without_doi(self):
        self.z.add("Acoustic feature based geometric defect identification in wire arc additive manufacturing", ["text"])
        self.assertEqual(finders.match_zotero(self.con, log=lambda m: None)["matched"], 1)
        self.assertEqual(self.status(2)["status"], "downloaded")

    def test_unrelated_and_linked_files(self):
        self.z.add("A cookbook of soups and stews for winter evenings", ["soup"])
        linked = self.z.add("Linked copy", ["https://doi.org/10.1016/j.addma.2018.03.020"],
                            linked=self.dir / "elsewhere.pdf")
        stats = finders.match_zotero(self.con, log=lambda m: None)
        self.assertEqual(stats["matched"], 1)            # the linked file, found by the DOI printed on it
        self.assertEqual(self.status(1)["status"], "downloaded")
        self.assertTrue(linked.exists())

    def test_unreadable_database_falls_back_to_the_pdfs(self):
        self.z.add("Whatever", ["Additive Manufacturing 21 (2018) https://doi.org/10.1016/j.addma.2018.03.020"])
        (self.z.root / "zotero.sqlite").write_bytes(b"not a database")
        self.assertEqual(finders.match_zotero(self.con, log=lambda m: None)["matched"], 1)

    def test_status_and_sync(self):
        # item 1: on the list (pile #1) with a PDF; item 2: not on the list, with a PDF; item 3: no PDF
        self.z.add("Non-destructive testing application of radiography and ultrasound", ["x"],
                   doi="10.1016/j.addma.2018.03.020")
        self.z.add("A study of something else entirely in wire arc additive manufacturing", ["y"], doi="10.5555/new.1")
        self.z.db.execute("INSERT INTO items VALUES (999, 1, 'NOPDF')")
        vid = self.z.db.execute("INSERT INTO itemDataValues (value) VALUES ('A paper with no PDF attached')").lastrowid
        self.z.db.execute("INSERT INTO itemData VALUES (999, 1, ?)", (vid,))
        self.z.db.commit()
        st = finders.zotero_status(self.con)
        self.assertEqual(st["total"], 3)
        self.assertEqual(st["counts"], {"in_database": 0, "ready": 0, "pdf_waiting": 2, "no_pdf": 1})
        added = []
        with mock.patch.object(finders.refsmod, "add_pdf",
                               lambda con, pdf, doi, title, year, via, frm, log: added.append((doi, via)) or "slug"), \
                mock.patch("defecttool.pile.add_papers", lambda con, ids, log=print: [f"p{i}" for i in ids]):
            stats = finders.sync_zotero(self.con, log=lambda m: None)
        self.assertEqual(stats["matched"], 1)       # the one on the list: copied in, then added
        self.assertEqual(stats["added"], 1)
        self.assertEqual(added, [("10.5555/new.1", "zotero")])    # the one not on the list: added as new
        self.assertEqual(stats["no_pdf"], 1)

    def test_switch(self):
        env = self.dir / ".env"
        env.write_text("A=1\n")
        with mock.patch.object(finders, "DOTENV", env), mock.patch.dict(os.environ, {}, clear=False):
            finders.set_zotero_dir("/Users/me/Zotero")
            self.assertEqual(env.read_text(), "A=1\nZOTERO_DIR=/Users/me/Zotero\n")
            finders.set_zotero_dir(None)
            self.assertEqual(env.read_text(), "A=1\n")


if __name__ == "__main__":
    unittest.main()


class StatesByDoi(unittest.TestCase):
    def test_lower_cased_and_items_without_doi_left_out(self):
        z = {"items": [{"doi": "10.1/ABC", "state": "no_pdf"}, {"doi": None, "state": "no_pdf"},
                       {"doi": "10.2/x", "state": "in_database"}]}
        self.assertEqual(finders.zotero_states_by_doi(z), {"10.1/abc": "no_pdf", "10.2/x": "in_database"})

    def test_nothing_when_zotero_is_off_or_unreadable(self):
        self.assertEqual(finders.zotero_states_by_doi(None), {})
        self.assertEqual(finders.zotero_states_by_doi({"error": "locked"}), {})
