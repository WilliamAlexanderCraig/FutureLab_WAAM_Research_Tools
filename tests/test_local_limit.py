"""A local reply cut off at the output limit: kept, the paper marked, skipped by later local runs, never extracted."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import defecttool
from defecttool import extract, localllm


class LocalLimit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reports = Path(self.tmp.name)
        self.patch = mock.patch.object(defecttool, "REPORT_DIR", self.reports)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_cut_off_reply_is_kept_and_the_paper_marked(self):
        st = {"reachable": True, "loaded": [{"id": "m", "context": 100000}], "available": ["m"]}
        with mock.patch.object(localllm, "status", return_value=st), \
                mock.patch("defecttool.localprompt.augment", side_effect=lambda s, slug: s), \
                mock.patch.object(localllm, "complete", side_effect=localllm.OutputLimit("cut off", '{"examples": [{"a": 1}, {"a": 1}')):
            got = extract._lmstudio_reply("system", "user", "p1", log=lambda *_: None)
        self.assertIsNone(got)                                  # nothing to save, so the paper stays to extract
        self.assertTrue(extract.hit_local_limit("p1"))
        self.assertIn('{"examples"', (self.reports / f"p1.{extract.CUTOFF_SUFFIX}").read_text())

    def test_local_runs_skip_marked_papers(self):
        extract.mark_local_limit("p1", "x")
        seen = []
        with mock.patch.object(extract, "prepare", side_effect=lambda con, s, v, log: seen.append(s) or None):
            extract.extract_many(None, ["p1", "p2"], None, log=lambda *_: None, backend="lmstudio")
        self.assertEqual(seen, ["p2"])
        seen.clear()
        with mock.patch.object(extract, "prepare", side_effect=lambda con, s, v, log: seen.append(s) or None), \
                mock.patch.object(extract, "has_credentials", return_value=True):
            extract.extract_many(None, ["p1", "p2"], None, log=lambda *_: None, backend="claude")
        self.assertEqual(seen, ["p1", "p2"])                    # Claude still takes them

    def test_output_limit_is_a_runtime_error(self):
        self.assertTrue(issubclass(localllm.OutputLimit, RuntimeError))   # the other passes treat it as a failure


if __name__ == "__main__":
    unittest.main()
