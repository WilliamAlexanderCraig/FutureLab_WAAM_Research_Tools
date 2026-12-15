"""The Explore map: the corpus, expanding (no duplicates, no spellings of the same idea), finding connections, and
the saved maps. The embedder is faked with fixed vectors, so no model runs."""

import json
import sqlite3
import unittest
from unittest import mock

import numpy as np

from defecttool import db, explore as x
from defecttool.vocab import Vocab


def fake_vector(text: str) -> np.ndarray:
    """Texts about stress point one way, about cracks another, about pores a third; the rest in between."""
    t = text.lower().replace(x.QUERY.lower(), "")
    v = np.array([("stress" in t) * 3 + 0.1, ("crack" in t) * 3 + 0.1, ("pore" in t or "poros" in t) * 3 + 0.1,
                  ("barkhausen" in t) * 2 + 0.05, len(t) % 7 * 0.01], dtype=np.float32)
    return v / np.linalg.norm(v)


class FakeEmbedder:
    def __init__(self):
        self.cache = {}

    def embed(self, texts):
        for t in texts:
            self.cache.setdefault(t, fake_vector(t))
        return np.stack([self.cache[t] for t in texts]) if texts else np.zeros((0, 5), np.float32)

    def save(self):
        pass


class Explore(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        rows = [("Residual stress by Barkhausen noise in welds", "Measures stress magnetically.",
                 {"methods": ["magnetic barkhausen noise"], "defects": ["residual stress"]}),
                ("Acoustic emission finds cracks during welding", "Listens for cracking.",
                 {"methods": ["acoustic emission"], "defects": ["cracks"]}),
                ("CT of pores in castings", "Finds porosity.", {"methods": ["x ray ct"], "defects": ["porosity"]})]
        for title, summary, tags in rows:
            self.con.execute("INSERT INTO adjacent_items (field, kind, title, summary, tags, status, added_by, added_on) "
                             "VALUES ('Other', 'paper', ?, ?, ?, 'verified', 'test', '2026-12-04')", (title, summary, json.dumps(tags)))
        self.con.execute("INSERT INTO papers (slug, title, year) VALUES ('p1', 'Residual stress in WAAM walls', 2023)")
        for name, value in (("_embedder", FakeEmbedder()), ("_corpus", None), ("SAMPLE", 500)):
            p = mock.patch.object(x, name, value); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(x, "spelling_groups", return_value={}); p.start(); self.addCleanup(p.stop)

    def test_corpus(self):
        C = x.corpus(self.con, log=lambda *_: None)
        self.assertIn("a:1", C.entries)
        self.assertIn("p:1", C.entries)
        self.assertIn("t:method:magnetic barkhausen noise", C.entries)
        self.assertIn("t:defect:cracking", C.entries)                    # "cracks" takes the database's name
        self.assertEqual(C.tagged["t:defect:residual stress"], {1})
        self.assertIs(x.corpus(self.con), C)                              # unchanged data: the same corpus
        self.con.execute("INSERT INTO adjacent_items (field, kind, title, status, added_by, added_on) VALUES ('Other', 'paper', 'New', 'verified', 't', 'd')")
        self.assertIsNot(x.corpus(self.con, log=lambda *_: None), C)      # new item: rebuilt

    def test_expand_a_note_finds_stress_first_and_skips_the_map(self):
        note = {"key": "n:1", "text": "stress sensing"}
        found = x.expand(self.con, note, [], k=2)
        refs = [f for f in found if f["type"] == "ref"]
        self.assertIn(refs[0]["key"], ("a:1", "p:1"))
        self.assertTrue(all(0 <= f["strength"] <= 1 for f in found))
        again = x.expand(self.con, note, [{"key": f["key"]} for f in found], k=2)
        self.assertFalse({f["key"] for f in found} & {f["key"] for f in again})   # nothing already on the map

    def test_expand_only_topics_of_a_kind(self):
        found = x.expand(self.con, {"key": "n:1", "text": "cracks"}, [], k=3, what="topics", subs=["defect"])
        self.assertTrue(found)
        self.assertTrue(all(f["type"] == "topic" and f["sub"] == "defect" for f in found))

    def test_spellings_of_one_idea_count_once(self):
        with mock.patch.object(x, "spelling_groups", return_value={"t:defect:cracking": "g1", "t:defect:cracks": "g1"}):
            x._corpus = None
            found = x.expand(self.con, {"key": "t:defect:cracking"}, [], k=5, what="topics")
        self.assertNotIn("t:defect:cracks", [f["key"] for f in found])

    def test_connect_finds_tagged_and_similar(self):
        nodes = [{"key": "t:defect:residual stress"}, {"key": "a:1"}, {"key": "a:3"}, {"key": "n:1", "text": "stress"}]
        links = x.connect(self.con, nodes, [], min_strength=0.9)
        pairs = {(l["a"], l["b"]): l for l in links}
        self.assertEqual(pairs[("t:defect:residual stress", "a:1")]["how"], "tagged")
        self.assertNotIn(("t:defect:residual stress", "a:3"), pairs)            # pores aren't stress
        joined = x.connect(self.con, nodes, [["a:1", "t:defect:residual stress"]], min_strength=0.9)
        self.assertNotIn(("t:defect:residual stress", "a:1"), {(l["a"], l["b"]) for l in joined})   # already joined

    def test_researched_returns_only_the_topics_new_items(self):
        before = x.researched(self.con, "Stress Sensing")["max_id"]
        lid = self.con.execute("INSERT INTO adjacent_lookups (topic, field, run_on) VALUES ('stress sensing', 'Patents', 'd')").lastrowid
        other = self.con.execute("INSERT INTO adjacent_lookups (topic, field, run_on) VALUES ('something else', 'Patents', 'd')").lastrowid
        for title, l in (("Found by it", lid), ("Found by another", other)):
            self.con.execute("INSERT INTO adjacent_items (lookup_id, field, kind, title, status, added_by, added_on) "
                             "VALUES (?, 'Patents', 'patent', ?, 'verified', 'test', 'd')", (l, title))
        got = x.researched(self.con, "Stress Sensing ", before)              # case and spaces don't matter
        self.assertEqual([i["label"] for i in got["items"]], ["Found by it"])
        self.assertEqual(x.researched(self.con, "stress sensing", got["max_id"])["items"], [])

    def test_details_and_search(self):
        d = x.details(self.con, "t:defect:residual stress")
        self.assertEqual([r["key"] for r in d["refs"]], ["a:1"])
        self.assertEqual(x.details(self.con, "n:zz")["type"], "note")
        self.assertEqual(x.search(self.con, "barkh")[0]["key"], "t:method:magnetic barkhausen noise")


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Maps(unittest.TestCase):
    def test_map_round_trip(self):
        from defecttool.web import app
        c = app.test_client()
        self.assertEqual(c.get("/adjacent/explore").status_code, 200)
        mid = c.post("/adjacent/explore/maps", data={"name": "test map (delete me)"}).get_json()["id"]
        try:
            data = {"nodes": [{"key": "n:a", "label": "idea", "type": "note"}], "edges": []}
            self.assertTrue(c.post(f"/adjacent/explore/maps/{mid}", json={"data": data, "name": "renamed"}).get_json()["ok"])
            got = c.get(f"/adjacent/explore/maps/{mid}").get_json()
            self.assertEqual((got["name"], got["data"]["nodes"][0]["label"]), ("renamed", "idea"))
            self.assertEqual(c.post("/adjacent/explore/expand", json={"node": None}).status_code, 400)
        finally:
            c.post(f"/adjacent/explore/maps/{mid}", json={"delete": True})
        self.assertEqual(c.get(f"/adjacent/explore/maps/{mid}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
