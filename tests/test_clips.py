"""The Clipboard: saving links, reading pages, and auto tagging (Claude faked: no network, no cost)."""
import json
import sqlite3
import unittest
from unittest import mock

from defecttool import clips, db
from defecttool.vocab import Vocab


class Store(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())

    def test_links_and_duplicates(self):
        got = clips.add(self.con, "https://www.example.com/a?utm_source=x\nexample.org/page  not-a-link", "look later")
        self.assertEqual(len(got["added"]), 2)
        self.assertEqual(got["not_links"], ["not-a-link"])
        self.assertEqual(clips.get(self.con, got["added"][1])["url"], "https://example.org/page")   # https:// added
        again = clips.add(self.con, "http://example.com/a/")                                       # same page
        self.assertEqual((again["added"], again["already"]), ([], [got["added"][0]]))
        self.assertEqual(clips.get(self.con, got["added"][0])["note"], "look later")

    def test_your_tags_survive_auto_tagging(self):
        cid = clips.add(self.con, "https://example.com/pores")["added"][0]
        clips.update(self.con, cid, tags=[{"name": "read first", "by": "you"}, {"name": "Read First", "by": "you"}])
        self.assertEqual([t["name"] for t in clips.get(self.con, cid)["tags"]], ["read first"])        # no duplicates
        page = {"status": "ok", "title": "Acoustic monitoring of porosity in WAAM aluminium walls",
                "description": "A microphone hears pores forming.", "site": None, "text": "Hydrogen porosity, arc sound."}
        answer = {"tags": ["in-situ monitoring", "Porosity", "acoustic"], "kind": "paper", "relevance": "directly relevant",
                  "why": "Shows pores can be heard during the build."}
        with mock.patch.object(clips, "fetch_page", return_value=page), \
                mock.patch.object(clips, "ask_claude", return_value=(answer, "", 0.012)) as ask:
            got = clips.auto_tag(self.con, cid, "claude-haiku-5-5")
        tags = {t["name"]: t["by"] for t in got["clip"]["tags"]}
        self.assertEqual(tags["read first"], "you")
        self.assertEqual(tags["Porosity"], "vocab")                   # found in the text: canonical name, free
        self.assertIn("Microphone", tags)                             # an alias-free name match
        self.assertEqual(tags["in-situ monitoring"], "claude")
        self.assertEqual(list(tags).count("Porosity"), 1)             # Claude's "Porosity" isn't added twice
        self.assertEqual(got["clip"]["tag_note"]["relevance"], "directly relevant")
        self.assertIn("Tags already in use: read first", ask.call_args[0][0])   # the existing tags steer the model
        # tagging again replaces the automatic tags, keeps yours
        with mock.patch.object(clips, "ask_claude", return_value=({"tags": ["sound"], "kind": "paper", "relevance": "related", "why": "x"}, "", 0.01)):
            got = clips.auto_tag(self.con, cid, "claude-haiku-5-5")
        self.assertEqual({t["name"] for t in got["clip"]["tags"] if t["by"] != "vocab"}, {"read first", "sound"})

    def test_without_claude_the_vocabulary_tags_still_come(self):
        cid = clips.add(self.con, "https://example.com/x")["added"][0]
        with mock.patch.object(clips, "fetch_page", return_value={"status": "ok", "title": "Cracking in Inconel 718 walls", "text": ""}), \
                mock.patch.object(clips, "ask_claude", return_value=(None, "no Claude API key set up", 0.0)):
            got = clips.auto_tag(self.con, cid)
        self.assertEqual(got["problem"], "no Claude API key set up")
        self.assertEqual({t["name"] for t in got["clip"]["tags"]}, {"Cracking", "Nickel Superalloys"})


class Reading(unittest.TestCase):
    def test_html(self):
        html = ('<html><head><title>Fallback</title><meta property="og:title" content="Weld &amp; WAAM monitoring">'
                '<meta name="description" content="How sensors find defects."><meta property="og:site_name" content="Example">'
                '</head><body><nav>menu</nav><p>Laser line scanners measure bead height.</p><script>x()</script></body></html>')
        got = clips.read_html(html)
        self.assertEqual((got["title"], got["description"], got["site"]), ("Weld & WAAM monitoring", "How sensors find defects.", "Example"))
        self.assertIn("Laser line scanners", got["text"])
        self.assertNotIn("x()", got["text"])

    def test_vocabulary_matches_whole_words(self):
        got = clips.vocab_tags("X-ray CT showed lack of fusion; the cracks were small. Unrelated: craft, tigers.")
        self.assertIn("X-ray CT", got)
        self.assertIn("Lack of Fusion", got)
        self.assertIn("Cracking", got)                                # alias "cracks"
        self.assertNotIn("Gas Tungsten Arc Welding (GTAW)", got)      # "tig" inside "tigers" doesn't count

    def test_refused_page_is_reported(self):
        err = clips.urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)
        with mock.patch.object(clips.polite, "wait"), mock.patch.object(clips.urllib.request, "urlopen", side_effect=err):
            self.assertIn("403", clips.fetch_page("https://x.example")["status"])


class Routes(unittest.TestCase):
    def test_save_and_tag_routes(self):
        from defecttool import web
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())

        class Con:                                                    # the routes' connection, kept open for the test
            def __enter__(self): return con
            def __exit__(self, *a): return False
        c = web.app.test_client()
        with mock.patch.object(web, "_clipcon", Con), mock.patch.object(web, "dbmod_connect_ro", Con):
            self.assertEqual(c.post("/clips", data={"url": "not a link"}).status_code, 400)
            r = c.post("/clips", data={"url": "https://example.com/p", "note": "n"}).get_json()
            cid = r["added"][0]
            self.assertEqual(r["clips"][0]["note"], "n")
            with mock.patch.object(web.Path, "is_file", return_value=True), \
                    mock.patch("defecttool.clips.auto_tag", return_value={"clip": {"id": cid, "tags": []}, "problem": "", "cost": 0.0}) as t:
                c.post(f"/clips/{cid}/tag", data={"model": "claude-haiku-5-5"})
            self.assertEqual(t.call_args[0][1:], (cid, "claude-haiku-5-5"))
            r = c.post(f"/clips/{cid}/update", data={"tags": json.dumps([{"name": "later", "by": "you"}])}).get_json()
            self.assertEqual(r["clip"]["tags"], [{"name": "later", "by": "you"}])
            self.assertIn("later", c.get("/clips.csv").get_data(as_text=True))
            c.post(f"/clips/{cid}/delete")
            self.assertEqual(c.get("/clips.json").get_json()["clips"], [])
