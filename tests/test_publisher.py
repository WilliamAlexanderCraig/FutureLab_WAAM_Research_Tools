"""Publisher and repository APIs (Elsevier, Wiley, CORE). No real requests: the web is faked."""

import io
import json
import os
import urllib.error
from pathlib import Path
from unittest import mock

from pypdf import PdfWriter

from defecttool import pile, publisher, refs

from tests.test_finders import Base

KEYS = {"ELSEVIER_API_KEY": "k1", "WILEY_TDM_TOKEN": "k2", "CORE_API_KEY": "k3"}


def pdf_bytes(pages: int) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


class Reply(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Web:
    """Fake urlopen: answers by URL prefix and records the headers each request carried."""
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def __call__(self, req, timeout=None):
        self.seen.append((req.full_url, dict(req.header_items())))
        for prefix, answer in self.answers.items():
            if req.full_url.startswith(prefix):
                if isinstance(answer, int):
                    raise urllib.error.HTTPError(req.full_url, answer, "no", {}, None)
                return Reply(answer, req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, "no", {}, None)


class Publisher(Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, KEYS), mock.patch.object(refs.polite, "wait"),
                  mock.patch.object(publisher.polite, "wait"), mock.patch.object(publisher, "DATA", self.dir)):
            p.start()
            self.patches.append(p)

    def web(self, answers):
        w = Web(answers)
        p = mock.patch("urllib.request.urlopen", w)
        p.start()
        self.patches.append(p)
        return w

    def test_routes_by_publisher_and_key(self):
        have = {"elsevier": True, "wiley": True, "core": False}
        self.assertEqual(publisher.routes("10.1016/j.addma.2018.03.020", have), ["elsevier"])
        self.assertEqual(publisher.routes("10.1002/srin.1", have), ["wiley"])
        self.assertEqual(publisher.routes("10.1007/x", have), [])
        self.assertEqual(publisher.routes(None, have), [])
        self.assertEqual(publisher.routes("10.1007/x", {"elsevier": 0, "wiley": 0, "core": 1}), ["core"])

    def test_elsevier_full_pdf_with_key_header(self):
        w = self.web({"https://api.elsevier.com/content/article/doi/": pdf_bytes(8)})
        dest = self.dir / "a.pdf"
        ok, msg = publisher.elsevier("10.1016/j.addma.2018.03.020", dest)
        self.assertTrue(ok, msg)
        url, headers = w.seen[0]
        self.assertEqual(url, "https://api.elsevier.com/content/article/doi/10.1016/j.addma.2018.03.020")
        self.assertEqual(headers.get("X-els-apikey"), "k1")
        self.assertEqual(headers.get("Accept"), "application/pdf")

    def test_elsevier_first_page_preview_is_thrown_away(self):
        self.web({"https://api.elsevier.com/": pdf_bytes(1)})
        dest = self.dir / "a.pdf"
        ok, msg = publisher.elsevier("10.1016/j.x", dest)
        self.assertFalse(ok)
        self.assertIn("preview", msg)
        self.assertFalse(dest.exists())

    def test_no_access_is_not_counted_as_tried(self):
        self.con.execute("UPDATE pile SET status = 'closed' WHERE id = 1")
        self.con.commit()
        self.web({"https://api.elsevier.com/content/article/doi/10.1016/j.rineng": b"{}",
                  "https://api.elsevier.com/": pdf_bytes(1), "https://api.core.ac.uk/": b'{"results": []}'})
        publisher.fetch(self.con, [1], log=lambda m: None)
        self.assertEqual(self.con.execute("SELECT api_tried FROM pile WHERE id = 1").fetchone()[0], "core")

    def test_wiley_no_access_says_so(self):
        self.web({"https://api.wiley.com/": 404})
        self.assertEqual(publisher.wiley("10.1002/srin.1", self.dir / "w.pdf"), (False, "no access (on campus or VPN?)"))

    def test_core_finds_repository_copy_for_the_same_doi_only(self):
        results = {"results": [{"doi": "10.9/other", "downloadUrl": "https://repo.uni.edu/1.pdf"},
                               {"doi": "10.1007/x", "downloadUrl": "https://core.ac.uk/download/2.pdf",
                                "sourceFulltextUrls": ["https://eprints.uni.ac.uk/2/paper.pdf"]}]}
        w = self.web({"https://api.core.ac.uk/v3/search/works": json.dumps(results).encode(),
                      "https://eprints.uni.ac.uk/2/paper.pdf": pdf_bytes(5)})
        ok, msg = publisher.core("10.1007/x", self.dir / "c.pdf")
        self.assertTrue(ok, msg)
        self.assertEqual(w.seen[0][1].get("Authorization"), "Bearer k3")
        self.assertNotIn("https://repo.uni.edu/1.pdf", [u for u, _ in w.seen])

    def test_core_copy_behind_bot_check_becomes_a_browser_link(self):
        self.con.execute("UPDATE pile SET status = 'closed' WHERE id = 2")
        self.con.execute("UPDATE pile SET doi = '10.1007/s1' WHERE id = 2")
        self.con.commit()
        results = {"results": [{"doi": "10.1007/s1", "downloadUrl": "https://core.ac.uk/download/9.pdf"}]}
        w = self.web({"https://api.core.ac.uk/v3/search/works": json.dumps(results).encode()})
        with mock.patch.dict(os.environ, {"ELSEVIER_API_KEY": ""}):
            stats = publisher.fetch(self.con, [2], log=lambda m: None)
        self.assertEqual(stats["found"], 1)
        row = self.con.execute("SELECT status, pdf_urls FROM pile WHERE id = 2").fetchone()
        self.assertEqual(row["status"], "download_failed")
        self.assertEqual(json.loads(row["pdf_urls"]), ["https://core.ac.uk/download/9.pdf"])
        self.assertNotIn("https://core.ac.uk/download/9.pdf", [u for u, _ in w.seen])   # never fetched by the tool

    def test_fetch_saves_downloads_and_marks_tried(self):
        self.con.execute("UPDATE pile SET status = 'closed' WHERE id = 1")
        self.con.execute("UPDATE pile SET status = 'closed', doi = '10.1007/s1' WHERE id = 2")
        self.con.commit()
        self.web({"https://api.elsevier.com/content/article/doi/10.1016/j.rineng": b"{}",
                  "https://api.elsevier.com/": pdf_bytes(6), "https://api.core.ac.uk/": b'{"results": []}'})
        stats = publisher.fetch(self.con, [1, 2], log=lambda m: None)
        self.assertEqual(stats, {"downloaded": 1, "failed": 1, "found": 0, "stopped": 0, "not tried": 0})
        one = self.con.execute("SELECT status, note, pdf_file, api_at FROM pile WHERE id = 1").fetchone()
        self.assertEqual(one["status"], "downloaded")
        self.assertIn("Elsevier API", one["note"])
        self.assertTrue((pile.PILE_DIR / "00001-api.pdf").exists())
        two = self.con.execute("SELECT status, api_at FROM pile WHERE id = 2").fetchone()
        self.assertEqual(two["status"], "closed")
        self.assertIsNotNone(two["api_at"])
        self.assertEqual(self.con.execute("SELECT api_tried FROM pile WHERE id = 1").fetchone()[0], "elsevier")
        # tried once per API: a new key later (Wiley) still gets its turn, the others don't repeat
        self.assertEqual(publisher.untried("10.1016/j.x", "core,elsevier", {"elsevier": 1, "wiley": 1, "core": 1}), [])
        self.assertEqual(publisher.untried("10.1002/x", "core", {"elsevier": 1, "wiley": 1, "core": 1}), ["wiley"])

    def test_elsevier_without_university_access_is_skipped_not_marked(self):
        self.con.execute("UPDATE pile SET status = 'closed' WHERE id = 1")
        self.con.commit()
        body = b'{"service-error":{"status":{"statusCode":"AUTHENTICATION_ERROR"}}}'

        class Refuse(Web):
            def __call__(self, req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(body))
        p = mock.patch("urllib.request.urlopen", Refuse({}))
        p.start()
        self.patches.append(p)
        msgs = []
        with mock.patch.dict(os.environ, {"CORE_API_KEY": "", "WILEY_TDM_TOKEN": ""}):
            stats = publisher.fetch(self.con, [1], log=msgs.append)
        self.assertEqual(stats["downloaded"] + stats["failed"], 0)
        self.assertIn("VPN", msgs[0])
        self.assertIsNone(self.con.execute("SELECT api_at FROM pile WHERE id = 1").fetchone()[0])

    def test_no_keys_does_nothing(self):
        with mock.patch.dict(os.environ, {k: "" for k in KEYS}):
            msgs = []
            self.assertEqual(publisher.fetch(self.con, [1], log=msgs.append), {"downloaded": 0, "failed": 0})
            self.assertIn("No API keys", msgs[0])


if __name__ == "__main__":
    import unittest
    unittest.main()
