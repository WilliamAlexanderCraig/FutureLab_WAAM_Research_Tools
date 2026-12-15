"""Web pages inside the explorer: reading a site's framing rules, and script-free snapshots. No real requests."""
import pathlib
import tempfile
import unittest
from unittest import mock

from defecttool import snapshot as sn


class FramingRules(unittest.TestCase):
    def test_headers(self):
        self.assertFalse(sn.policy_from_headers("SAMEORIGIN", None)["allowed"])
        self.assertFalse(sn.policy_from_headers("deny", "")["allowed"])
        self.assertTrue(sn.policy_from_headers(None, None)["allowed"])
        no = sn.policy_from_headers(None, "default-src 'self'; frame-ancestors 'self' https://partner.example")
        self.assertFalse(no["allowed"])
        self.assertIn("frame-ancestors", no["why"])
        self.assertTrue(sn.policy_from_headers("DENY", "frame-ancestors *")["allowed"])   # the CSP rule wins

    def test_unreachable_site_is_unknown_and_not_remembered(self):
        with mock.patch.object(sn.polite, "wait"), mock.patch.object(sn.urllib.request, "urlopen", side_effect=OSError("down")):
            got = sn.frame_policy("https://down.example/page")
        self.assertIsNone(got["allowed"])
        self.assertNotIn("https://down.example/page", sn._policies)


class Cleaning(unittest.TestCase):
    PAGE = ('<html><head><title>T</title><meta http-equiv="refresh" content="0;url=https://evil.example">'
            '<meta http-equiv="Content-Security-Policy" content="style-src \'none\'"><script>alert(1)</script>'
            '<base href="https://wrong.example/"></head><body onload="steal()"><p onclick=\'x()\'>Hydrogen cracking '
            'appears hours later.</p><a href="javascript:alert(1)">bad</a><a href="/next">next</a>'
            '<iframe src="https://ads.example"></iframe><img data-src="/pic.jpg" src="data:image/gif;base64,R0lGOD">'
            '<object data="x.swf"></object><script src="https://cdn.example/app.js"></script></body></html>')

    def test_nothing_can_run(self):
        out = sn.clean(self.PAGE, "https://site.example/blog/post")
        for gone in ("<script", "alert(1)", "onload", "onclick", "javascript:", "<iframe", "<object", "refresh",
                     "Content-Security-Policy", "wrong.example"):
            self.assertNotIn(gone, out)
        self.assertIn('<base href="https://site.example/blog/post">', out)          # links and images still work
        self.assertIn("Hydrogen cracking appears hours later.", out)
        self.assertIn('src="/pic.jpg"', out)                                           # lazy image made visible
        self.assertIn('href="/next"', out)

    def test_snapshot_is_fetched_once_and_kept(self):
        class Reply:
            headers = mock.Mock(get=lambda k, d=None: "text/html; charset=utf-8", get_content_charset=lambda: "utf-8")
            def read(self, n): return Cleaning.PAGE.encode()
            def geturl(self): return "https://site.example/blog/post"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sn, "SNAP_DIR", pathlib.Path(d)), \
                mock.patch.object(sn.polite, "wait"), mock.patch.object(sn.urllib.request, "urlopen", return_value=Reply()) as get:
            path, why = sn.snapshot(7, "https://site.example/blog/post")
            again, _ = sn.snapshot(7, "https://site.example/blog/post")
            self.assertEqual((path, again, why), (pathlib.Path(d) / "7.html", path, ""))
            self.assertEqual(get.call_count, 1)
            self.assertNotIn("<script", path.read_text())

    def test_a_refusal_is_reported_not_worked_around(self):
        err = sn.urllib.error.HTTPError("https://x.example", 403, "Forbidden", {}, None)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sn, "SNAP_DIR", pathlib.Path(d)), \
                mock.patch.object(sn.polite, "wait"), mock.patch.object(sn.urllib.request, "urlopen", side_effect=err) as get:
            path, why = sn.snapshot(8, "https://x.example")
        self.assertIsNone(path)
        self.assertIn("403", why)
        self.assertEqual(get.call_count, 1)


class Routes(unittest.TestCase):
    def test_snapshot_route_forbids_scripts(self):
        from defecttool import web
        c = web.app.test_client()
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "5.html"
            f.write_text("<p>hello</p>")
            with mock.patch.object(web, "_adjacent_url", return_value="https://site.example/"), \
                    mock.patch.object(sn, "snapshot", return_value=(f, "")):
                r = c.get("/adjacent/5/snapshot")
            self.assertEqual(r.status_code, 200)
            self.assertIn("script-src 'none'", r.headers["Content-Security-Policy"])
            with mock.patch.object(web, "_adjacent_url", return_value="https://site.example/"), \
                    mock.patch.object(sn, "snapshot", return_value=(None, "the site refused the tool (HTTP 403)")):
                r = c.get("/adjacent/5/snapshot")
            self.assertEqual(r.status_code, 502)
            self.assertIn("snapfail", r.get_data(as_text=True))
            with mock.patch.object(web, "_adjacent_url", return_value="https://site.example/"), \
                    mock.patch.object(sn, "frame_policy", return_value={"allowed": False, "why": "X-Frame-Options: DENY"}):
                self.assertFalse(c.get("/adjacent/5/frame-check").get_json()["allowed"])
