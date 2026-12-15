"""Similar passages: chunking, the index, searching (with a stand-in for the embedding model)."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from defecttool import similar as sm


class FakeWorker:
    """Bag of words: texts sharing words get similar vectors (enough to test the ranking)."""

    def embed(self, texts):
        out = np.zeros((len(texts), sm.DIMS), np.float32)
        for i, t in enumerate(texts):
            t = t.replace(sm.QUERY, "")
            for w in t.lower().replace(".", " ").split():
                if len(w) > 3:
                    out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % sm.DIMS] += 1
            out[i] /= max(np.linalg.norm(out[i]), 1e-9)
        return out


def sentence(topic, k):
    return f"The {topic} result number {k} was measured carefully with the {topic} sensor during deposition."


class Chunking(unittest.TestCase):
    def test_pages_sentences_and_cleanup(self):
        text = ("=== PAGE 1 ===\nA Study of Porosity\nJane Doe jane.doe@uni.edu\n1\n"
                "Porosity in alumin-\nium deposits comes from hydrogen. As shown in Fig. 3 the pores grow with heat\n"
                "input, as Smith et al. (2020) found. " + " ".join(sentence("porosity", k) for k in range(12)) +
                "\n=== PAGE 2 ===\n" + " ".join(sentence("cracking", k) for k in range(6)) +
                "\n=== PAGE 3 ===\n12.5 13.1 14.2 15.0 16.1 17.3 18.0 19.2 20.4 21.5 22.6\n")
        parts = sm.chunk(text)
        self.assertEqual([c["n"] for c in parts], list(range(len(parts))))
        first = parts[0]["text"]
        self.assertIn("aluminium", first)                                   # hyphenated line break joined
        self.assertIn("Fig. 3 the pores", first)                            # "Fig." isn't a sentence end
        self.assertNotIn("@", " ".join(c["text"] for c in parts))           # the author line is dropped
        self.assertTrue(all(len(c["text"].split()) <= sm.MAX_WORDS + 25 for c in parts))
        self.assertEqual({c["page"] for c in parts}, {1, 2})
        self.assertFalse(any("12.5 13.1" in c["text"] for c in parts))      # a row of numbers isn't a passage
        self.assertTrue(all("cracking" not in c["text"] for c in parts if c["page"] == 1))   # never across pages


class IndexAndSearch(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.texts = {
            "pores": "=== PAGE 1 ===\n" + " ".join(sentence("porosity hydrogen", k) for k in range(10)),
            "cracks": "=== PAGE 1 ===\n" + " ".join(sentence("cracking solidification", k) for k in range(10)),
            "pores2": "=== PAGE 3 ===\n" + " ".join(sentence("porosity hydrogen moisture", k) for k in range(10)),
        }
        (tmp / "text").mkdir()
        for s, t in self.texts.items():
            (tmp / "text" / f"{s}.txt").write_text(t)
        for target, value in (("TEXT_DIR", tmp / "text"), ("paper_text", lambda s: self.texts.get(s)),
                              ("_worker", FakeWorker()), ("_index", None)):
            p = mock.patch.object(sm, target, value); p.start(); self.addCleanup(p.stop)
        self.icon = sm.connect(tmp / "index.db")
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE papers (id INTEGER PRIMARY KEY, slug TEXT, title TEXT, year INT, extracted INT)")
        self.con.executemany("INSERT INTO papers (slug, title, year, extracted) VALUES (?, ?, 2024, ?)",
                             [("cracks", "On cracks", 1), ("pores", "On pores", 1), ("pores2", "More pores", 0),
                              ("notext", "No text", 1)])

    def test_embed_then_find(self):
        todo = sm.to_embed(self.con, self.icon)
        self.assertEqual(todo, ["cracks", "pores", "pores2"])               # extracted first, only those with text
        stats = sm.embed_papers(todo, log=lambda *_: None, icon=self.icon)
        self.assertEqual(stats["papers"], 3)
        self.assertEqual(sm.to_embed(self.con, self.icon), [])              # nothing left
        r = sm.find(self.icon, self.con, text="hydrogen porosity in the deposit", exclude="pores", per_paper=2)
        slugs = [x["slug"] for x in r["results"]]
        self.assertEqual(slugs[0], "pores2")                                # the same idea, in another paper
        self.assertNotIn("pores", slugs)                                    # not the paper you're reading
        self.assertLessEqual(slugs.count("pores2"), 2)                      # at most per_paper from one paper
        self.assertEqual(r["results"][0]["title"], "More pores")
        self.assertEqual(r["results"][0]["page"], 3)

        # comparing a stored passage uses its own vector, no model call
        cid = sm.passages_of(self.icon, "cracks")[0]
        with mock.patch.object(sm, "_worker", None), mock.patch.object(sm, "worker", side_effect=AssertionError):
            r = sm.find(self.icon, self.con, chunk_id=cid, exclude="cracks")
        self.assertTrue(r["results"])

    def test_changed_text_is_embedded_again_and_the_index_reloads(self):
        sm.embed_papers(["pores", "cracks"], log=lambda *_: None, icon=self.icon)
        ix = sm.index()
        ix.refresh(self.icon)
        old = set(ix.ids.tolist())
        self.texts["cracks"] = "=== PAGE 2 ===\n" + " ".join(sentence("hydrogen porosity", k) for k in range(10))
        self.assertEqual(sm.to_embed(self.con, self.icon, slugs=["pores", "cracks"]), ["cracks"])
        sm.embed_paper(self.icon, "cracks")
        ix.refresh(self.icon)                                               # passages replaced: everything reloads
        self.assertEqual(len(ix.ids), self.icon.execute("SELECT count(*) FROM chunks").fetchone()[0])
        self.assertFalse(set(sm.passages_of(self.icon, "cracks").values()) & old)
        r = sm.find(self.icon, self.con, text="hydrogen porosity", exclude="pores")
        self.assertEqual(r["results"][0]["slug"], "cracks")

    def test_short_query_is_refused(self):
        with self.assertRaises(ValueError):
            sm.find(self.icon, self.con, text="  ")


class Page(unittest.TestCase):
    def test_job_needs_a_count_and_picks_papers(self):
        from defecttool import web
        c = web.app.test_client()
        self.assertEqual(c.post("/jobs", data={"action": "similar_embed"}).status_code, 400)
        with mock.patch.object(sm, "to_embed", return_value=["a-paper", "b-paper"]), \
                mock.patch.object(sm, "connect", return_value=sqlite3.connect(":memory:")), \
                mock.patch.object(web.threading, "Thread"), mock.patch.object(web, "_save_job"):
            r = c.post("/jobs", data={"action": "similar_embed", "count": "2"})
        self.assertEqual(r.status_code, 200)
        job = web.JOBS.pop(r.get_json()["id"])
        self.assertEqual((job["slugs"], job["n"]), (["a-paper", "b-paper"], 2))
        self.assertIn("Embed 2 papers", job["label"])

    def test_search_route(self):
        from defecttool import web
        c = web.app.test_client()
        hit = {"results": [{"id": 1, "slug": "p", "n": 0, "page": 2, "text": "t", "score": 0.9, "title": "T", "year": 2020}],
               "passages": 10}
        with mock.patch.object(sm, "find", return_value=hit) as find, \
                mock.patch.object(sm, "connect", return_value=sqlite3.connect(":memory:")):
            r = c.post("/similar/search", data={"text": "hydrogen porosity", "exclude": "x", "per_paper": "2"})
        self.assertEqual(r.get_json()["results"][0]["score"], 0.9)
        self.assertEqual((find.call_args.kwargs["exclude"], find.call_args.kwargs["per_paper"]), ("x", 2))


if __name__ == "__main__":
    unittest.main()
