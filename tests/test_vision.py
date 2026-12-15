"""The camera pass: flattening the model's reply, checking numbers against the paper, saving cameras."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import db, vision
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
Vision-based monitoring of wire arc additive manufacturing.
=== PAGE 3 ===
A Basler acA1920-155um monochrome camera with a resolution of 1,920 × 1,200 pixels recorded the melt pool at 155 fps.
The camera was fixed to the welding torch at a distance of 0.25 in from the arc, at an angle of 45° to the substrate.
An 850 nm high pass filter was used and the exposure time was 150 µs. A total of 2,100 images in 3 classes were labelled.
"""


def cam(**kw):
    base = {"role": "melt pool monitoring", "camera_type": "Machine-vision or industrial camera",
            "manufacturer": "Basler", "model": "acA1920-155um", "sensor_type": "not stated", "colour": "monochrome",
            "mounting": "tool head", "mounting_detail": "fixed to the welding torch", "distance_to": "arc",
            "view_position": "not stated", "lens": "", "filters": ["850 nm high pass"],
            "illumination": "passive (arc light only)", "illumination_detail": "", "triggering": "",
            "field_of_view": "", "spatial_resolution": "", "imaged": ["melt pool"], "analysis": "machine learning",
            "method": "CNN", "use": "real-time monitoring", "defects": ["porosity"],
            "measurements": [
                {"quantity": "width_px", "printed": "1,920 × 1,200 pixels", "value": 1920},
                {"quantity": "height_px", "printed": "1,920 × 1,200 pixels", "value": 1200},
                {"quantity": "fps", "printed": "155 fps", "value": 155},
                {"quantity": "distance_mm", "printed": "0.25 in", "value": 6.35},
                {"quantity": "view_angle_deg", "printed": "45°", "value": 45},
                {"quantity": "exposure_ms", "printed": "150 µs", "value": 0.15},
                {"quantity": "dataset_images", "printed": "2,100 images", "value": 2100},
                {"quantity": "dataset_classes", "printed": "3 classes", "value": 3}],
            "evidence": [{"page": 3, "quote": "A Basler acA1920-155um monochrome camera with a resolution of 1,920 × 1,200 pixels"}]}
    return base | kw


class Numbers(unittest.TestCase):
    def test_numbers_as_printed(self):
        self.assertEqual(vision.numbers_in("1,920 × 1,200 pixels"), [1920, 1200])
        self.assertEqual(vision.numbers_in("0,15 ms"), [0.15])
        self.assertEqual(vision.numbers_in("1080p at 25 frames per second"), [1080, 25])

    def test_flatten(self):
        f = vision.flatten(cam(lens=""))
        self.assertEqual((f["width_px"], f["height_px"], f["fps"], f["distance_mm"]), (1920, 1200, 155, 6.35))
        self.assertEqual(f["resolution_printed"], "1,920 × 1,200 pixels")
        self.assertIsNone(f["lens"])
        self.assertIsNone(f["sensor_type"])
        self.assertEqual(f["_bare"], {"dataset_images": "2,100 images", "dataset_classes": "3 classes"})

    def test_schema_has_few_nullable_fields(self):
        self.assertLessEqual(json.dumps(vision.SCHEMA).count('"null"'), 16)   # the API's limit on union types


class Check(unittest.TestCase):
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
        self.patches = [mock.patch.object(vision, "TEXT_DIR", d / "text"),
                        mock.patch.object(vision, "VISION_DIR", d / "vision")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_real_camera_is_verified_with_unit_conversions(self):
        got = vision.check("p1", [cam()])
        self.assertEqual(got[0]["status"], "verified", got[0]["problems"])

    def test_made_up_frame_rate_is_flagged(self):
        c = cam()
        c["measurements"][2] = {"quantity": "fps", "printed": "200 fps", "value": 200}
        got = vision.check("p1", [c])
        self.assertIn('frame rate "200 fps" isn\'t printed in the paper', got[0]["problems"])

    def test_number_not_matching_its_printed_value_is_flagged(self):
        c = cam()
        c["measurements"][4] = {"quantity": "view_angle_deg", "printed": "45°", "value": 30}
        got = vision.check("p1", [c])
        self.assertIn('view angle 30 doesn\'t match "45°"', got[0]["problems"])

    def test_made_up_dataset_size_and_model_are_flagged(self):
        c = cam(model="acA2440")
        c["measurements"][6] = {"quantity": "dataset_images", "printed": "5000 images", "value": 5000}
        got = vision.check("p1", [c])
        self.assertIn('model "acA2440" isn\'t printed in the paper', got[0]["problems"])
        self.assertIn("dataset images 5000 isn't printed in the paper", got[0]["problems"])

    def test_save_reply_fills_the_table(self):
        ok = vision.save_reply(self.con, "p1", json.dumps({"cameras": [cam(), cam(model="nope")]}),
                               {"extractor": "test"}, "test", log=lambda *_: None)
        self.assertTrue(ok)
        rows = self.con.execute("SELECT * FROM vision_cameras ORDER BY position").fetchall()
        self.assertEqual([r["status"] for r in rows], ["verified", "flagged"])
        self.assertEqual((rows[0]["fps"], rows[0]["mounting"], rows[0]["maker"]), (155, "tool head", "Basler"))
        self.assertEqual(json.loads(rows[0]["filters"]), ["850 nm high pass"])
        self.assertEqual(self.con.execute("SELECT vision_by FROM papers").fetchone()[0], "test")

    def test_width_and_height_printed_separately(self):
        c = cam()
        c["measurements"][0] = {"quantity": "width_px", "printed": "1,920 pixels", "value": 1920}
        c["measurements"][1] = {"quantity": "height_px", "printed": "1,200 pixels", "value": 1200}
        got = vision.check("p1", [c])
        self.assertEqual(got[0]["status"], "verified", got[0]["problems"])
        self.assertEqual(got[0]["resolution_printed"], "1,920 pixels; 1,200 pixels")

    def test_quote_in_chinese_is_found(self):
        (vision.TEXT_DIR / "p1.txt").write_text(PAGES + "=== PAGE 4 ===\n工件上方同一高度安装两个工业相机，实现双目视觉正面熔池图像采集。\n")
        c = cam(evidence=[{"page": 4, "quote": "工件上方同一高度安装两个工业相机，实现双目视觉正面熔池图像采集"}])
        got = vision.check("p1", [c])
        self.assertEqual(got[0]["quotes"][0]["result"], "found")
        c = cam(evidence=[{"page": 4, "quote": "工件下方安装一个相机采集熔池背面图像"}])
        self.assertEqual(vision.check("p1", [c])[0]["quotes"][0]["result"], "not_found")

    def test_bad_reply_is_not_saved(self):
        self.assertFalse(vision.save_reply(self.con, "p1", "not json", {}, "", log=lambda *_: None))


if __name__ == "__main__":
    unittest.main()
