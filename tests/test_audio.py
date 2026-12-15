"""The microphone pass: flattening the model's reply, checking numbers and bands against the paper, saving sensors."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import audio, db
from defecttool.vocab import Vocab

PAGES = """=== PAGE 1 ===
Acoustic monitoring of wire arc additive manufacturing.
=== PAGE 3 ===
The microphone used was a Shure SM57 dynamic microphone, with a cardioid polar pattern and a frequency response in
the range of 40 Hz to 15 kHz. A National Instruments 9234 data acquisition card was used at 25.6 kHz.
The microphone was attached to the torch at a constant distance of 25 cm from the arc, at 20 º to the substrate.
Its sensitivity is 0.025 V/Pa. Prominent frequency ranges were 3.15 – 4 kHz and 5.8 – 7.3 kHz. A total of 1,200 clips
were recorded.
"""


def mic(**kw):
    base = {"role": "arc sound for contamination detection", "sensor_kind": "Dynamic microphone",
            "manufacturer": "Shure", "model": "SM57", "directivity": "cardioid or directional", "timing": "in situ",
            "placement": "tool head", "placement_detail": "attached to the torch", "relative_position": "not stated",
            "distance_to": "arc", "coupling": "", "daq": "National Instruments 9234", "amplifier": "",
            "filtering": "", "synchronisation": "", "noise_handling": "", "fused_with": ["arc voltage"],
            "domains": ["frequency (FFT, PSD)"], "analysis": "signal processing and thresholds", "method": "PSD",
            "use": "offline analysis", "useful_bands": ["3.15 – 4 kHz", "5.8 – 7.3 kHz"], "defects": ["porosity"],
            "issues": ["shielding gas noise overlaps the process bands"],
            "measurements": [
                {"quantity": "freq_low_hz", "printed": "40 Hz to 15 kHz", "value": 40},
                {"quantity": "freq_high_hz", "printed": "40 Hz to 15 kHz", "value": 15000},
                {"quantity": "sample_rate_hz", "printed": "25.6 kHz", "value": 25600},
                {"quantity": "distance_mm", "printed": "25 cm", "value": 250},
                {"quantity": "angle_deg", "printed": "20 º", "value": 20},
                {"quantity": "sensitivity_mv_pa", "printed": "0.025 V/Pa", "value": 25},
                {"quantity": "dataset_samples", "printed": "1,200 clips", "value": 1200}],
            "evidence": [{"page": 3, "quote": "The microphone used was a Shure SM57 dynamic microphone, with a cardioid polar pattern"}]}
    return base | kw


class Shape(unittest.TestCase):
    def test_flatten(self):
        f = audio.flatten(mic())
        self.assertEqual((f["freq_low_hz"], f["freq_high_hz"], f["sample_rate_hz"], f["distance_mm"]),
                         (40, 15000, 25600, 250))
        self.assertEqual(f["frequency_range_printed"], "40 Hz to 15 kHz")
        self.assertIsNone(f["coupling"])
        self.assertEqual(f["_bare"], {"dataset_samples": "1,200 clips"})

    def test_schema_has_no_nullable_fields(self):
        self.assertLessEqual(json.dumps(audio.SCHEMA).count('"null"'), 16)   # the API's limit on union types
        self.assertIn("relative_position", audio.SENSOR["properties"])

    def test_columns_match_the_table(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        db.init(con, Vocab.load())
        cols = {r[1] for r in con.execute("PRAGMA table_info(audio_sensors)")}
        self.assertLessEqual(set(audio.COLUMNS + audio.LISTS), cols)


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
        self.patches = [mock.patch.object(audio, "TEXT_DIR", d / "text"),
                        mock.patch.object(audio, "AUDIO_DIR", d / "audio")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_real_microphone_is_verified_with_unit_conversions(self):
        got = audio.check("p1", [mic()])
        self.assertEqual(got[0]["status"], "verified", got[0]["problems"])

    def test_made_up_sample_rate_is_flagged(self):
        c = mic()
        c["measurements"][2] = {"quantity": "sample_rate_hz", "printed": "48 kHz", "value": 48000}
        self.assertIn('sample rate "48 kHz" isn\'t printed in the paper', audio.check("p1", [c])[0]["problems"])

    def test_wrong_conversion_is_flagged(self):
        c = mic()
        c["measurements"][1] = {"quantity": "freq_high_hz", "printed": "40 Hz to 15 kHz", "value": 20000}
        self.assertIn('freq high 20000 doesn\'t match "40 Hz to 15 kHz"', audio.check("p1", [c])[0]["problems"])

    def test_made_up_band_and_model_are_flagged(self):
        c = mic(model="SM58", useful_bands=["3.15 – 4 kHz", "12 – 14 kHz"])
        problems = audio.check("p1", [c])[0]["problems"]
        self.assertIn('model "SM58" isn\'t printed in the paper', problems)
        self.assertIn('band "12 – 14 kHz" isn\'t printed in the paper', problems)

    def test_save_reply_fills_the_table(self):
        ok = audio.save_reply(self.con, "p1", json.dumps({"sensors": [mic(), mic(model="nope")]}),
                              {"extractor": "test"}, "test", log=lambda *_: None)
        self.assertTrue(ok)
        rows = self.con.execute("SELECT * FROM audio_sensors ORDER BY position").fetchall()
        self.assertEqual([r["status"] for r in rows], ["verified", "flagged"])
        self.assertEqual((rows[0]["sample_rate_hz"], rows[0]["placement"], rows[0]["maker"]), (25600, "tool head", "Shure"))
        self.assertEqual(json.loads(rows[0]["issues"]), ["shielding gas noise overlaps the process bands"])
        self.assertEqual(self.con.execute("SELECT audio_by FROM papers").fetchone()[0], "test")

    def test_bad_reply_is_not_saved(self):
        self.assertFalse(audio.save_reply(self.con, "p1", "not json", {}, "", log=lambda *_: None))
        self.assertFalse(audio.save_reply(self.con, "p1", '{"cameras": []}', {}, "", log=lambda *_: None))


class PdfText(unittest.TestCase):
    def test_space_before_thousands_comma(self):
        from defecttool.vision import paper_numbers
        self.assertIn(20000, paper_numbers("a frequency response ranging from 50 to 20 ,000 Hz"))
        self.assertNotIn(200, paper_numbers("a frequency response ranging from 50 to 20 ,000 Hz"))


class Makers(unittest.TestCase):
    def test_spellings_merge(self):
        from defecttool.equipment import company
        self.assertEqual({company(n) for n in ("G.R.A.S", "G.R.A.S.", "GRAS")}, {"GRAS"})
        self.assertEqual(company("Xiris Automation Inc."), "Xiris")


class Hz(unittest.TestCase):
    def test_hz(self):
        from defecttool.web import hz
        self.assertEqual([hz(20), hz(48000), hz(1.2e6), hz(None)], ["20 Hz", "48 kHz", "1.2 MHz", ""])


if __name__ == "__main__":
    unittest.main()
