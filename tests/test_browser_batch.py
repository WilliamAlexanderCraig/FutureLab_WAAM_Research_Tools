"""Getting free copies the tool's downloads can't: landing-page PDF links, browser batches, Downloads, priority."""

import io
import json
import os
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from defecttool import finders, pile, refs

from tests.test_finders import Base, tiny_pdf


class Reply(io.BytesIO):
    def __init__(self, data: bytes, url: str):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_web(pages: dict):
    def urlopen(req, timeout=None):
        url = req.full_url
        if url not in pages:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        return Reply(pages[url], url)
    return urlopen


class LandingPagePdfLink(unittest.TestCase):
    def test_meta_tag_in_either_attribute_order_relative_and_escaped(self):
        html = '<head><meta content="/doc/2/paper.pdf?x=1&amp;y=2" name="citation_pdf_url"></head>'
        self.assertEqual(refs.pdf_link_in(html, "https://repo.ac.uk/items/2"), "https://repo.ac.uk/doc/2/paper.pdf?x=1&y=2")
        html = "<meta name='citation_pdf_url' content='https://a.org/p.pdf'>"
        self.assertEqual(refs.pdf_link_in(html, "https://b.org"), "https://a.org/p.pdf")

    def test_link_tag_and_nothing(self):
        self.assertEqual(refs.pdf_link_in('<link rel="alternate" type="application/pdf" href="full.pdf">',
                                          "https://x.org/a/"), "https://x.org/a/full.pdf")
        self.assertIsNone(refs.pdf_link_in("<title>Client Challenge</title>", "https://x.org"))
        self.assertIsNone(refs.pdf_link_in('<meta name="citation_pdf_url" content="javascript:void(0)">', "https://x.org"))

    def test_download_follows_the_link_once(self):
        pages = {"https://repo.org/item/1": b'<meta name="citation_pdf_url" content="/files/1.pdf">',
                 "https://repo.org/files/1.pdf": b"%PDF-1.4 tiny"}
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch("urllib.request.urlopen", fake_web(pages)), \
                mock.patch.object(refs.polite, "wait"):
            dest = Path(d) / "sub" / "x.pdf"
            ok, msg = refs.download_pdf("https://repo.org/item/1", dest)
            self.assertTrue(ok, msg)
            self.assertIn("landing page", msg)
            self.assertEqual(dest.read_bytes(), b"%PDF-1.4 tiny")

    def test_says_why_when_the_link_fails_or_is_missing(self):
        pages = {"https://repo.org/item/1": b'<meta name="citation_pdf_url" content="/files/1.pdf">',
                 "https://x.org/challenge": b"<title>Client Challenge</title>",
                 "https://loop.org/a": b'<meta name="citation_pdf_url" content="https://loop.org/b">',
                 "https://loop.org/b": b'<meta name="citation_pdf_url" content="https://loop.org/a">'}
        with mock.patch("urllib.request.urlopen", fake_web(pages)), mock.patch.object(refs.polite, "wait"):
            self.assertEqual(refs.download_pdf("https://repo.org/item/1", Path("/nowhere/x.pdf")),
                             (False, "landing page; its PDF link gave HTTP 403"))
            ok, msg = refs.download_pdf("https://x.org/challenge", Path("/nowhere/x.pdf"))
            self.assertFalse(ok)
            self.assertIn("names no PDF link", msg)
            ok, msg = refs.download_pdf("https://loop.org/a", Path("/nowhere/x.pdf"))   # one hop only
            self.assertEqual((ok, msg), (False, "landing page; its PDF link gave not a PDF"))


class AwkwardLinks(unittest.TestCase):
    def test_spaces_are_encoded_and_encoded_links_left_alone(self):
        self.assertEqual(refs.clean_url("http://x.my/files/Pertanika PAPERS/JST Vol. 32 (2)/23 JST.pdf"),
                         "http://x.my/files/Pertanika%20PAPERS/JST%20Vol.%2032%20(2)/23%20JST.pdf")
        for u in ("https://a.org/p%20q.pdf?a=1&b=2#x", "https://doi.org/10.1016/S0924-0136(01)00000-1"):
            self.assertEqual(refs.clean_url(u), u)

    def test_a_link_with_spaces_downloads(self):
        pages = {"https://x.org/pdf-1?filename=Thermal%20Monitoring%20for.pdf": b"%PDF-1.4 ok"}
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch("urllib.request.urlopen", fake_web(pages)), \
                mock.patch.object(refs.polite, "wait"):
            ok, msg = refs.download_pdf("https://x.org/pdf-1?filename=Thermal Monitoring for.pdf", Path(d) / "x.pdf")
        self.assertTrue(ok, msg)

    def test_a_trickling_server_is_given_up_on(self):
        class Slow(Reply):
            def read(self, n=-1):
                return b"%PDF" if n else b""
        clock = iter(range(0, 10_000, 50))
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: Slow(b"", req.full_url)), \
                mock.patch.object(refs.polite, "wait"), mock.patch.object(refs.time, "monotonic", lambda: next(clock)):
            ok, msg = refs.download_pdf("https://slow.org/a.pdf", Path("/nowhere/x.pdf"))
        self.assertEqual((ok, msg), (False, "too slow (gave up after 2 min)"))


class BrowserBatch(Base):
    def setUp(self):
        super().setUp()
        self.con.execute("UPDATE pile SET status = 'download_failed', pdf_urls = ? WHERE id = 1",
                         (json.dumps(["https://www.sciencedirect.com/science/article/pii/S1/pdfft"]),))
        self.con.execute("UPDATE pile SET status = 'closed' WHERE id = 2")
        self.con.commit()

    def test_opens_first_free_link_and_notes_it(self):
        seen = []
        with mock.patch.object(finders.time, "sleep"):
            opened = finders.open_in_browser(self.con, [1, 2, 99], opener=seen.append)
        self.assertEqual(seen, ["https://www.sciencedirect.com/science/article/pii/S1/pdfft"])
        self.assertEqual([i for i, _ in opened], [1])
        self.assertIsNotNone(self.con.execute("SELECT opened_at FROM pile WHERE id = 1").fetchone()[0])
        self.assertIsNone(self.con.execute("SELECT opened_at FROM pile WHERE id = 2").fetchone()[0])

    def test_never_opens_anything_but_a_web_link(self):
        self.con.execute("UPDATE pile SET pdf_urls = ? WHERE id = 1", (json.dumps(["file:///etc/passwd"]),))
        seen = []
        self.assertEqual(finders.open_in_browser(self.con, [1], opener=seen.append), [])
        self.assertEqual(seen, [])

    def test_candidates_are_blocked_free_copies_only(self):
        rows = pile.listing(self.con, "nofree")
        self.assertEqual([r["id"] for r in finders.browser_candidates(rows)], [1])


class Downloads(Base):
    def test_switch_writes_and_removes_only_its_line(self):
        env = self.dir / ".env"
        env.write_text("ANTHROPIC_API_KEY=secret\nINBOX_DIR=/old\n")
        with mock.patch.object(finders, "DOTENV", env), mock.patch.dict(os.environ, {}, clear=False):
            finders.set_inbox_dir("/Users/me/Downloads")
            self.assertEqual(env.read_text(), "ANTHROPIC_API_KEY=secret\nINBOX_DIR=/Users/me/Downloads\n")
            self.assertEqual(os.environ["INBOX_DIR"], "/Users/me/Downloads")
            finders.set_inbox_dir(None)
            self.assertEqual(env.read_text(), "ANTHROPIC_API_KEY=secret\n")
            self.assertNotIn("INBOX_DIR", os.environ)

    def test_match_from_downloads_copies_and_reads_each_file_once(self):
        self.con.execute("UPDATE pile SET status = 'download_failed' WHERE id = 1")
        self.con.commit()
        downloads = self.dir / "Downloads"
        downloads.mkdir()
        mine = tiny_pdf(downloads / "1-s2.0-S2214860418301234-main.pdf",
                        ["Additive Manufacturing 21 (2018) 298-306", "https://doi.org/10.1016/j.addma.2018.03.020"])
        other = tiny_pdf(downloads / "invoice.pdf", ["Invoice 2026 for a bicycle repair, thank you"])
        cache = self.dir / "cache" / "inbox_text.json"
        reads = []
        real = finders.first_pages_text
        with mock.patch.object(finders, "inbox_dirs", lambda: [(self.dir / "inbox", True), (downloads, False)]), \
                mock.patch.object(finders, "TEXT_CACHE", cache), \
                mock.patch.object(finders, "first_pages_text", lambda p, *a, **k: reads.append(p.name) or real(p)):
            stats = finders.match_inbox(self.con, log=lambda m: None)
            self.assertEqual(stats["matched"], 1)
            self.assertTrue(mine.exists() and other.exists())          # Downloads is only read
            self.assertEqual(self.con.execute("SELECT status FROM pile WHERE id = 1").fetchone()[0], "downloaded")
            finders.match_inbox(self.con, log=lambda m: None)
        self.assertEqual(sorted(reads), ["1-s2.0-S2214860418301234-main.pdf", "invoice.pdf"])   # second check: cached
        self.assertTrue(cache.exists())

    def test_old_downloads_are_left_alone(self):
        downloads = self.dir / "Downloads"
        downloads.mkdir()
        old = tiny_pdf(downloads / "old.pdf", ["https://doi.org/10.1016/j.addma.2018.03.020"])
        os.utime(old, (time.time() - 90 * 86400,) * 2)
        with mock.patch.object(finders, "inbox_dirs", lambda: [(downloads, False)]), \
                mock.patch.object(finders, "TEXT_CACHE", self.dir / "c.json"):
            self.assertEqual(finders.match_inbox(self.con, log=lambda m: None)["matched"], 0)


class Priority(Base):
    def test_cited_and_topic_filters(self):
        self.con.execute("UPDATE pile SET status = 'closed', cited_by = ? WHERE id = 1", (json.dumps(["a", "b"]),))
        self.con.execute("UPDATE pile SET status = 'closed', cited_by = ? WHERE id = 2", (json.dumps(["a"]),))
        self.con.commit()
        self.assertEqual([r["id"] for r in pile.listing(self.con, "nofree", min_cited=2)], [1])
        self.assertEqual(len(pile.listing(self.con, "nofree")), 2)
        row = pile.listing(self.con, "nofree", min_cited=2)[0]
        self.assertEqual(pile.is_priority(row), bool({"defects", "sensing / NDT"} & set(row["rel"].get("topics", []))))


if __name__ == "__main__":
    unittest.main()


class ImportantFirst(unittest.TestCase):
    def row(self, i, cited, topics=(), score=0, year=2020):
        return {"id": i, "cited": [f"p{k}" for k in range(cited)], "rel": {"topics": list(topics)}, "score": score,
                "year": year}

    def test_most_cited_first_and_fewer_than_three_left_out(self):
        rows = [self.row(1, 2), self.row(2, 3), self.row(3, 9), self.row(4, 5), self.row(5, 0)]
        self.assertEqual([r["id"] for r in finders.important_first(rows)], [3, 4, 2])

    def test_ties_go_to_defect_or_sensing_topics_then_score(self):
        rows = [self.row(1, 4, score=9), self.row(2, 4, ["defects"], score=1), self.row(3, 4, ["sensing / NDT"], score=5)]
        self.assertEqual([r["id"] for r in finders.important_first(rows)], [3, 2, 1])

    def test_with_a_priority_the_highest_go_first(self):
        rows = [self.row(1, 9) | {"priority": 25}, self.row(2, 1) | {"priority": 55}, self.row(3, 4) | {"priority": 40}]
        self.assertEqual([r["id"] for r in finders.important_first(rows)], [2, 3])   # 25 is below the minimum

    def test_minimum_can_be_changed(self):
        rows = [self.row(1, 1), self.row(2, 2)]
        self.assertEqual([r["id"] for r in finders.important_first(rows, min_cited=1)], [2, 1])


class PublisherPages(Base):
    def test_url_from_doi_and_garbled_ones_skipped(self):
        with mock.patch.dict(os.environ, {"LIBRARY_PROXY": ""}):
            self.assertEqual(finders.publisher_url("10.1016/j.addma.2020.101234"), "https://doi.org/10.1016/j.addma.2020.101234")
            self.assertIsNone(finders.publisher_url("10.26153/tsw/15152.http://dx.doi.org/10.26153/tsw/15162"))
            self.assertIsNone(finders.publisher_url(None))
            self.assertIsNone(finders.publisher_url("not a doi"))

    def test_goes_through_the_library_proxy_when_set(self):
        with mock.patch.dict(os.environ, {"LIBRARY_PROXY": "https://login.proxy.uni.edu/login?url="}):
            self.assertEqual(finders.publisher_url("10.1016/x"),
                             "https://login.proxy.uni.edu/login?url=https://doi.org/10.1016/x")

    def test_opens_and_notes_it(self):
        self.con.execute("UPDATE pile SET doi = '10.1016/abc' WHERE id = 1")
        self.con.execute("UPDATE pile SET doi = NULL WHERE id = 2")
        self.con.commit()
        seen = []
        with mock.patch.object(finders.time, "sleep"), mock.patch.dict(os.environ, {"LIBRARY_PROXY": ""}):
            opened = finders.open_publisher_pages(self.con, [1, 2, 99], opener=seen.append)
        self.assertEqual(seen, ["https://doi.org/10.1016/abc"])
        self.assertEqual([i for i, _ in opened], [1])
        self.assertIsNotNone(self.con.execute("SELECT publisher_opened_at FROM pile WHERE id = 1").fetchone()[0])
