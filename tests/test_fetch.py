import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, finders, pile, polite
from defecttool import refs as refsmod
from defecttool.vocab import Vocab


class Pace(unittest.TestCase):
    def test_same_host_is_spaced_out_across_threads(self):
        polite._next.clear()
        stamps = []
        with mock.patch.dict(polite.INTERVALS, {"slow.example": 0.2}):
            threads = [threading.Thread(target=lambda: (polite.wait("https://slow.example/x"),
                                                        stamps.append(time.monotonic()))) for _ in range(4)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        stamps.sort()
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertTrue(all(g >= 0.18 for g in gaps), gaps)

    def test_different_hosts_dont_wait(self):
        polite._next.clear()
        start = time.monotonic()
        with mock.patch.dict(polite.INTERVALS, {"a.example": 5, "b.example": 5}):
            polite.wait("https://a.example/1")
            polite.wait("https://b.example/1")
        self.assertLess(time.monotonic() - start, 0.5)


class ParallelFetch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        rows = [(i, f"10.1/free{i}" if i % 3 == 0 else f"10.1/closed{i}", f"Paper number {i} about WAAM porosity")
                for i in range(1, 25)]
        self.con.executemany("INSERT INTO pile (id, doi, title, source, match_text) VALUES (?, ?, ?, 'references', 'x')", rows)
        # a reference printed without a DOI that turns out to be paper 3 (already on the pile)
        self.con.execute("INSERT INTO pile (id, doi, title, source, match_text) VALUES (99, NULL, 'raw text', 'references', 'x')")
        self.con.commit()

        def lookup(doi):
            time.sleep(0.02)
            return {"title": doi, "open_access": {"is_oa": "free" in doi},
                    "best_oa_location": {"pdf_url": f"https://repo.example/{doi}.pdf"} if "free" in doi else None}

        def download(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"%PDF-1.4 test")
            return True, "0.0 MB"

        self.patches = [mock.patch.object(pile, "PILE_DIR", self.dir / "pile"),
                        mock.patch.object(pile, "DATA", self.dir),
                        mock.patch.object(refsmod, "openalex_lookup", lookup),
                        mock.patch.object(refsmod, "download_pdf", download),
                        mock.patch.object(refsmod, "crossref_lookup", lambda text: ("10.1/free3", "match")),
                        mock.patch.object(finders, "extra_candidates", lambda doi, title: []),
                        mock.patch.object(finders, "semantic_scholar_batch", lambda dois: 0)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_results_all_saved(self):
        ids = list(range(1, 25)) + [99]
        stats = pile.fetch(self.con, ids, log=lambda m: None, workers=6)
        counts = dict(self.con.execute("SELECT status, count(*) FROM pile GROUP BY status").fetchall())
        self.assertEqual(counts, {"downloaded": 8, "closed": 16})
        self.assertEqual(stats["merged"], 1)                      # #99 folded into #3
        self.assertIsNone(self.con.execute("SELECT 1 FROM pile WHERE id = 99").fetchone())
        for (f,) in self.con.execute("SELECT pdf_file FROM pile WHERE status = 'downloaded'"):
            self.assertTrue((self.dir / f).is_file())

    def test_stop_leaves_the_rest_unchecked(self):
        seen = []
        pile.fetch(self.con, list(range(1, 25)), log=lambda m: None, workers=2,
                   progress=lambda d, n: seen.append(d), should_stop=lambda: len(seen) >= 3)
        left = self.con.execute("SELECT count(*) FROM pile WHERE status = 'suggested' AND id < 99").fetchone()[0]
        self.assertGreater(left, 10)


if __name__ == "__main__":
    unittest.main()


class ParallelResolve(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'a', 'A'), (2, 'b', 'B')")
        for pid in (1, 2):
            for n in range(1, 21):
                doi = f"10.1/{pid}-{n}" if n % 2 else None
                self.con.execute("INSERT INTO refs (paper_id, n, text, doi, doi_source) VALUES (?, ?, ?, ?, ?)",
                                 (pid, n, f"Reference {n} of paper {pid}", doi, "text" if doi else None))
        self.con.commit()
        lookup = lambda doi: (time.sleep(0.01), {"title": doi, "open_access": {"is_oa": True},
                                                 "best_oa_location": {"pdf_url": "https://x/" + doi}})[1]
        crossref = lambda text: ("10.1/found", "match") if "1 of" in text else (None, "no Crossref match")
        self.patches = [mock.patch.object(refsmod, "openalex_lookup", lookup),
                        mock.patch.object(refsmod, "crossref_lookup", crossref)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_all_saved_and_only_chosen_papers(self):
        stats = refsmod.resolve(self.con, slugs=["a"], log=lambda m: None, workers=6)
        counts = dict(self.con.execute("SELECT p.slug || ':' || r.status, count(*) FROM refs r JOIN papers p "
                                       "ON p.id = r.paper_id GROUP BY 1").fetchall())
        self.assertEqual(counts.get("b:parsed"), 20)                      # paper b untouched
        self.assertEqual(stats["oa_found"] + stats["no_doi"], 20)
        self.assertEqual(counts.get("a:oa_found"), stats["oa_found"])

    def test_stop(self):
        seen = []
        refsmod.resolve(self.con, log=lambda m: None, workers=2, progress=lambda d, n: seen.append(d),
                        should_stop=lambda: len(seen) >= 3)
        left = self.con.execute("SELECT count(*) FROM refs WHERE status = 'parsed'").fetchone()[0]
        self.assertGreater(left, 20)

    def test_empty_paper_id_is_refused_not_all(self):
        with self.assertRaises(ValueError):
            refsmod.extract(self.con, "")


class Slugs(unittest.TestCase):
    def test_never_empty(self):
        from defecttool.pdftext import slug_for
        self.assertEqual(slug_for(Path("Использование искусственного интеллекта.pdf")), "ispolzovanie-iskusstvennogo-intellekta")
        self.assertTrue(slug_for(Path("电弧增材制造.pdf")).startswith("paper-"))
        self.assertEqual(slug_for(Path("Porosity in WAAM (ER70S-6).pdf")), "porosity-in-waam-er70s-6")


class TwoJobsAtOnce(unittest.TestCase):
    """A reference lookup and a suggestions scan writing to the same database file at the same time."""

    def test_no_lock_errors_and_nothing_lost(self):
        from defecttool import pile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            setup = db.connect(path)
            db.init(setup, Vocab.load())
            setup.execute("INSERT INTO papers (id, slug, title) VALUES (1, 'a', 'A')")
            for n in range(1, 151):
                setup.execute("INSERT INTO refs (paper_id, n, text, doi, doi_source) VALUES (1, ?, ?, ?, 'text')",
                              (n, f"Porosity monitoring in wire arc additive manufacturing study number {n}", f"10.1/{n}"))
            setup.commit()
            lookup = lambda doi: (time.sleep(0.002), {"title": doi, "open_access": {"is_oa": False}})[1]
            errors = []

            def job_a():
                try:
                    refsmod.resolve(db.connect(path), log=lambda m: None, workers=4)
                except Exception as e:
                    errors.append(e)

            def job_b():
                try:
                    con = db.connect(path)
                    for _ in range(15):
                        pile.scan_references(con, log=lambda m: None)
                except Exception as e:
                    errors.append(e)

            with mock.patch.object(refsmod, "openalex_lookup", lookup):
                threads = [threading.Thread(target=job_a), threading.Thread(target=job_b)]
                [t.start() for t in threads]
                [t.join() for t in threads]
            self.assertEqual(errors, [])
            check = db.connect(path)
            self.assertEqual(check.execute("SELECT count(*) FROM refs WHERE status = 'closed'").fetchone()[0], 150)
            self.assertGreater(check.execute("SELECT count(*) FROM pile").fetchone()[0], 0)
