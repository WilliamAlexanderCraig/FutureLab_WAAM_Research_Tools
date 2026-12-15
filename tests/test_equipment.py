"""The equipment pass: checking items against the paper, saving them, grouping makers."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, equipment
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
Wire arc additive manufacturing of aluminium walls.
=== PAGE 3 ===
The melt pool was recorded with a Cavitar C300 welding camera at 200 frames per second during deposition.
Walls were deposited with a Fronius TPS 400i CMT power source mounted on a six-axis KUKA KR 16 robot arm.
"""


class Equipment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "text").mkdir()
        (d / "text" / "p1.txt").write_text(PAGES)
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'A paper')")
        self.con.commit()
        self.patches = [mock.patch.object(equipment, "TEXT_DIR", d / "text"),
                        mock.patch.object(equipment, "EQUIP_DIR", d / "equipment")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def item(self, **kw):
        base = {"type": "Welding camera", "category": "sensor", "what": "welding camera", "manufacturer": "Cavitar", "model": "C300",
                "details": "200 fps", "used_for": "melt pool monitoring", "sensor": "Welding Camera",
                "evidence": [{"page": 3, "quote": "The melt pool was recorded with a Cavitar C300 welding camera at 200 frames"}]}
        return base | kw

    def test_real_item_is_verified(self):
        got = equipment.check("p1", [self.item()])
        self.assertEqual(got[0]["status"], "verified", got[0]["problems"])

    def test_made_up_model_number_is_flagged(self):
        got = equipment.check("p1", [self.item(model="C400")])
        self.assertEqual(got[0]["status"], "flagged")
        self.assertIn('model "C400"', got[0]["problems"][0])

    def test_invented_quote_is_flagged(self):
        got = equipment.check("p1", [self.item(evidence=[{"page": 3, "quote": "a Xiris XVC-1000 camera filmed the arc from the side"}])])
        self.assertIn("quote not found in the paper", got[0]["problems"])

    def test_save_and_reingest_replace_rows(self):
        reply = json.dumps({"equipment": [self.item(), self.item(type="Welding power source", category="sensor", what="GMAW power source",
            manufacturer="Fronius International GmbH", model="TPS 400i", sensor=None,
            evidence=[{"page": 3, "quote": "Walls were deposited with a Fronius TPS 400i CMT power source"}])]})
        self.assertTrue(equipment.save_reply(self.con, "p1", reply, {"extractor": "test"}, "x", log=lambda m: None))
        rows = self.con.execute("SELECT * FROM equipment ORDER BY id").fetchall()
        self.assertEqual([(r["maker"], r["model"], r["status"], r["type"], r["category"]) for r in rows],
                         [("Cavitar", "C300", "verified", "Welding camera", "sensor"),
                          ("Fronius", "TPS 400i", "verified", "Welding power source", "power_source")])
        self.assertIsNotNone(rows[0]["sensor_id"])
        self.assertEqual(self.con.execute("SELECT equipment_by FROM papers").fetchone()[0], "test")
        equipment.save_reply(self.con, "p1", json.dumps({"equipment": []}), {"extractor": "test"}, "x", log=lambda m: None)
        self.assertEqual(self.con.execute("SELECT count(*) FROM equipment").fetchone()[0], 0)
        self.assertEqual(equipment.to_do(self.con), [])

    def test_bad_reply_kept_not_saved(self):
        self.assertFalse(equipment.save_reply(self.con, "p1", "not json", {}, "x", log=lambda m: None))
        self.assertTrue((equipment.EQUIP_DIR / "p1.reply.txt").exists())
        self.assertEqual(equipment.to_do(self.con), ["p1"])

    def test_type_decides_the_kind(self):
        self.assertEqual(equipment.kind_of("Welding power source", "sensor"), "power_source")   # the model's slip
        self.assertEqual(equipment.kind_of("Other sensor", "inspection"), "inspection")       # "Other": its own choice
        self.assertEqual(equipment.kind_of("Other equipment", None), "other")
        self.assertEqual(equipment.kind_of("Nonsense", "bogus"), "other")
        for ty, kind in equipment.TYPES.items():
            self.assertIn(kind, equipment.CATEGORIES, ty)

    def test_company_names(self):
        self.assertEqual(equipment.company("Fronius International GmbH"), "Fronius")
        self.assertEqual(equipment.company("KUKA Roboter GmbH"), "KUKA Roboter")
        self.assertEqual(equipment.company("Keyence Corporation"), "Keyence")
        self.assertEqual(equipment.company("ABB"), "ABB")
        self.assertIsNone(equipment.company(None))

    def test_schema_is_strict(self):
        props = equipment.SCHEMA["properties"]["equipment"]["items"]
        self.assertEqual(set(props["required"]), set(props["properties"]))
        self.assertFalse(props["additionalProperties"])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(__import__("defecttool").DB_PATH.exists(), "needs the paper database")
class Views(unittest.TestCase):
    def test_every_view_and_sort_renders(self):
        from defecttool.web import app
        c = app.test_client()
        for q in ["", "?view=type", "?view=list"] + [f"?view=list&sort={s}" for s in ("type", "make", "model", "papers")] \
                + ["?view=list&sort=make&desc=1", "?view=nonsense&sort=nonsense"]:
            self.assertEqual(c.get("/equipment" + q).status_code, 200, q)


class SameMakeOrModel(unittest.TestCase):
    def test_brand_spellings_meet(self):
        from defecttool.equipment import brand_key
        for names in (["FLIR", "Flir", "FILR", "Flyr"], ["Brüel & Kjær", "Bruel&Kjear", "B&K"], ["KUKA", "Kuka"],
                      ["Kempy", "Kemppi"], ["Carl Zeiss", "Zeiss"], ["Zwick/Roell", "ZwickRoell", "Zwick"]):
            self.assertEqual(len({brand_key(n) for n in names}), 1, names)
        self.assertNotEqual(brand_key("Fronius"), brand_key("Fanuc"))

    def test_model_spellings_meet_but_variants_stay_apart(self):
        from defecttool.equipment import model_key
        same = [("fronius", ["TPS400i", "TPS 400i"]), ("fronius", ["TPS 4000", "TransPuls Synergic 4000", "TPS-4000"]),
                ("fronius", ["CMT 4000 advanced", "CMT Advanced 4000"]), ("redman", ["MC500", "MC500 Weld Camera"]),
                ("photron", ["FASTCAM Mini WX50", "Mini WX50"])]
        for bk, names in same:
            self.assertEqual(len({model_key(bk, n) for n in names}), 1, names)
        apart = [("redman", "MC500", "MC500S"), ("basler", "acA1920-40gm", "acA1920-40gc"),
                 ("fronius", "CMT Advanced 4000 R", "CMT Advanced 4000Rnc")]
        for bk, a, b in apart:
            self.assertNotEqual(model_key(bk, a), model_key(bk, b), (a, b))

    def test_maker_written_in_the_model_is_split_off(self):
        from defecttool.equipment import split_brand
        self.assertEqual(split_brand("", "Phantom VEO 410L", {"phantom"}), ("Phantom", "VEO 410L"))
        self.assertEqual(split_brand("", "Mako G-040B", {"phantom"}), ("", "Mako G-040B"))
        self.assertEqual(split_brand("Basler", "Phantom X", {"phantom"}), ("Basler", "Phantom X"))
