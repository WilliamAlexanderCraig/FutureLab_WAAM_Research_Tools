"""Manual backups: what's copied, folder and zip forms, and the safety checks."""

import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from defecttool import backup


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "tool"
        data = root / "data"
        for d in ("drafts", "text", "pdfs", "pile", "refs/p1", "cache"):
            (data / d).mkdir(parents=True)
        (root / "vocab").mkdir()
        (root / "vocab" / "defect_types.yaml").write_text("Porosity: []")
        (data / "drafts" / "p1.json").write_text("{}")
        (data / "text" / "p1.txt").write_text("=== PAGE 1 ===\ntext")
        (data / "pdfs" / "Paper one.pdf").write_bytes(b"%PDF paper one")
        (data / "pile" / "00001-a.pdf").write_bytes(b"%PDF waiting")
        (data / "pile" / "00002-b.pdf").write_bytes(b"%PDF already added")
        (data / "refs" / "p1" / "001.pdf").write_bytes(b"%PDF ref")
        (data / "cache" / "x.json").write_text("cache")
        (root / ".env").write_text("ANTHROPIC_API_KEY=secret")
        db_path = data / "defects.db"
        con = sqlite3.connect(db_path)
        con.execute("CREATE TABLE pile (id INTEGER, status TEXT, pdf_file TEXT)")
        con.execute("INSERT INTO pile VALUES (1, 'downloaded', 'pile/00001-a.pdf'), (2, 'added', 'pile/00002-b.pdf')")
        con.commit()
        self.con = con
        self.con.row_factory = sqlite3.Row
        self.dest = Path(self.tmp.name) / "drive"
        self.dest.mkdir()
        self.patches = [mock.patch.object(backup, "ROOT", root), mock.patch.object(backup, "DATA", data),
                        mock.patch.object(backup, "DB_PATH", db_path),
                        mock.patch.object(backup, "LOG_FILE", data / "backups.json")]
        for p in self.patches:
            p.start()
        self.data, self.root = data, root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.con.close()
        self.tmp.cleanup()

    def names(self, out: Path):
        return sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())

    def test_folder_backup_contents(self):
        out = backup.run(self.con, str(self.dest), {"pdfs", "pending"}, log=lambda m: None)
        self.assertTrue(out.name.startswith(backup.PREFIX) and out.is_dir())
        got = self.names(out)
        for want in ("data/defects.db", "data/drafts/p1.json", "data/text/p1.txt", "data/pdfs/Paper one.pdf",
                     "data/pile/00001-a.pdf", "vocab/defect_types.yaml", "BACKUP-README.txt"):
            self.assertIn(want, got)
        for never in ("data/pile/00002-b.pdf", "data/refs/p1/001.pdf", "data/cache/x.json", ".env"):
            self.assertNotIn(never, got)
        rows = sqlite3.connect(out / "data" / "defects.db").execute("SELECT count(*) FROM pile").fetchone()[0]
        self.assertEqual(rows, 2)                                   # the snapshot is a working database
        self.assertEqual(backup.history()[0]["path"], str(out))
        self.assertFalse(list(self.data.glob(".backup-*.db")))      # temporary snapshot cleaned up

    def test_zip_backup(self):
        out = backup.run(self.con, str(self.dest), {"refs"}, as_zip=True, log=lambda m: None)
        self.assertEqual(out.suffix, ".zip")
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            self.assertIn("data/refs/p1/001.pdf", names)
            self.assertNotIn("data/pdfs/Paper one.pdf", names)
            self.assertEqual(z.getinfo("data/refs/p1/001.pdf").compress_type, zipfile.ZIP_STORED)

    def test_refuses_without_space_or_inside_data_or_missing_folder(self):
        logs = []
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=10)):
            self.assertIsNone(backup.run(self.con, str(self.dest), {"pdfs"}, log=logs.append))
        self.assertIn("free", logs[-1])
        self.assertIsNone(backup.run(self.con, str(self.data / "pdfs"), set(), log=logs.append))
        self.assertIn("outside the tool's data folder", logs[-1])
        self.assertIsNone(backup.run(self.con, str(self.dest / "nope"), set(), log=logs.append))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_stop_leaves_a_partial_not_a_backup(self):
        out = backup.run(self.con, str(self.dest), {"pdfs"}, log=lambda m: None, should_stop=lambda: True)
        self.assertIsNone(out)
        self.assertTrue(all(p.name.endswith(".partial") for p in self.dest.iterdir()))
        self.assertEqual(backup.history(), [])

    def make_newer_folders(self):
        for rel, body in (("relevance/p1.json", "{}"), ("causes/replies.jsonl", "{}\n"), ("causes/tree.json", "{}"),
                          ("causes/model/weights.onnx", "model"), ("causal/p1.json", "{}"),
                          ("consequences/p1.json", "{}"), ("crosscheck/p1.json", "{}"),
                          ("adjacent/settings.json", "{}"), ("adjacent/graph/tree-method.json", "{}"),
                          ("adjacent/files/item-1.pdf", "%PDF copy")):
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.data / rel).write_text(body)
        (self.data / "similar").mkdir()
        sim = sqlite3.connect(self.data / "similar" / "index.db")
        sim.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
        sim.execute("INSERT INTO chunks (text) VALUES ('a passage')")
        sim.commit()
        self.addCleanup(sim.close)              # left open, as while an Embed job runs

    def test_newer_folders_are_in_the_core_and_big_ones_optional(self):
        self.make_newer_folders()
        got = self.names(backup.run(self.con, str(self.dest), set(), log=lambda m: None))
        for want in ("data/relevance/p1.json", "data/causes/replies.jsonl", "data/causes/tree.json",
                     "data/causal/p1.json", "data/consequences/p1.json", "data/crosscheck/p1.json",
                     "data/adjacent/settings.json", "data/adjacent/graph/tree-method.json"):
            self.assertIn(want, got)
        for never in ("data/causes/model/weights.onnx", "data/adjacent/files/item-1.pdf", "data/similar/index.db"):
            self.assertNotIn(never, got)

        second = self.dest / "second"                               # backups are named to the second
        second.mkdir()
        out = backup.run(self.con, str(second), {"adjfiles", "similar"}, log=lambda m: None)
        got = self.names(out)
        self.assertIn("data/adjacent/files/item-1.pdf", got)
        self.assertNotIn("data/causes/model/weights.onnx", got)
        rows = sqlite3.connect(out / "data" / "similar" / "index.db").execute("SELECT count(*) FROM chunks").fetchone()[0]
        self.assertEqual(rows, 1)                                   # the index is a working snapshot
        self.assertFalse(list(self.data.glob(".backup-*")))         # both temporary snapshots cleaned up

    def test_sizes(self):
        files, size = backup.size_of(self.con, {"pdfs"})
        files0, size0 = backup.size_of(self.con, set())
        self.assertEqual(files - files0, 1)
        self.assertEqual(size - size0, len(b"%PDF paper one"))


if __name__ == "__main__":
    unittest.main()
