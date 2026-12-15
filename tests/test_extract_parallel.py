"""Parallel and batch extraction, with the Claude API replaced by fakes (no requests, no cost)."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from defecttool import batches, extract
from defecttool.vocab import Vocab


def fake_prepare(con, slug, vocab, log=print):
    return {"id": int(slug[1:]), "slug": slug}, "SYSTEM PROMPT", f"text of {slug}"


class Parallel(unittest.TestCase):
    def run_many(self, n=8, workers=4, should_stop=None):
        live, peak, lock = [0], [0], threading.Lock()
        saved_on, order = [], []

        def reply(system, user, slug, log):
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
                order.append(slug)
            time.sleep(0.05)
            with lock:
                live[0] -= 1
            return '{"paper": {}}', {"backend": "claude"}, "$0.10"

        def save(con, slug, vocab, p, backend, text, meta, summary, log=print):
            saved_on.append((slug, threading.current_thread() is threading.main_thread()))
            return True

        with mock.patch.object(extract, "prepare", fake_prepare), \
                mock.patch.object(extract, "_claude_reply", reply), \
                mock.patch.object(extract, "save_reply", save), \
                mock.patch.object(extract, "has_credentials", lambda: True):
            stats = extract.extract_many(None, [f"p{i}" for i in range(n)], Vocab.load(), log=lambda m: None,
                                         workers=workers, should_stop=should_stop)
        return stats, peak[0], saved_on, order

    def test_runs_several_at_once_and_saves_on_one_thread(self):
        stats, peak, saved_on, order = self.run_many()
        self.assertEqual(stats["done"], 8)
        self.assertGreater(peak, 1)                                  # really in parallel
        self.assertLessEqual(peak, 4)
        self.assertTrue(all(main for _, main in saved_on))           # every database write on the calling thread
        self.assertEqual(order[0], "p0")                              # first paper alone, to warm the cache

    def test_stop_sends_no_more(self):
        stats, _, saved_on, order = self.run_many(n=20, workers=2, should_stop=lambda: True)
        self.assertGreater(stats["stopped"], 10)
        self.assertLess(len(order), 8)
        self.assertEqual(len(saved_on), len(order))                  # everything sent was saved


class FakeBatches:
    def __init__(self):
        self.created = None
        self.state = "in_progress"
        self.results_list = []

    def create(self, requests):
        self.created = requests
        return NS(id="msgbatch_test123")

    def retrieve(self, batch_id):
        n = len(self.created or [])
        return NS(processing_status=self.state,
                  request_counts=NS(processing=0 if self.state == "ended" else n, succeeded=2, errored=1, canceled=0, expired=0))

    def results(self, batch_id):
        return iter(self.results_list)


class Batch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeBatches()
        self.retries = []
        client = NS(messages=NS(batches=self.fake))
        client.with_options = lambda **kw: (self.retries.append(kw.get("max_retries")), client)[1]
        self.patches = [mock.patch.object(batches, "BATCH_DIR", Path(self.tmp.name)),
                        mock.patch.object(batches, "_client", lambda: client),
                        mock.patch.object(extract, "prepare", fake_prepare),
                        mock.patch.object(extract, "has_credentials", lambda: True),
                        mock.patch.object(extract, "estimate", lambda slugs: (1000 * len(slugs), 0.2 * len(slugs)))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_submit_builds_valid_requests_and_records_them(self):
        batch_id = batches.submit(None, ["p1", "p2", "p3"], Vocab.load(), log=lambda m: None)
        self.assertEqual(batch_id, "msgbatch_test123")
        self.assertEqual(len(self.fake.created), 3)
        req = self.fake.created[0]
        params = req["params"]
        self.assertRegex(req["custom_id"], r"^[A-Za-z0-9_-]{1,64}$")
        self.assertNotIn("stream", params)
        self.assertNotIn("fallbacks", params)                        # rejected by the Batches API
        self.assertEqual(params["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(params["output_config"]["format"]["type"], "json_schema")
        self.assertEqual(batches.pending_slugs(), {"p1", "p2", "p3"})
        self.assertEqual(self.retries, [0])                           # a lost reply must not make a second batch
        rec = json.loads((Path(self.tmp.name) / "msgbatch_test123.json").read_text())
        self.assertEqual(rec["estimate_usd"], 0.3)                    # half of the live estimate

    def test_papers_in_an_open_batch_are_not_sent_twice(self):
        batches.submit(None, ["p1", "p2"], Vocab.load(), log=lambda m: None)
        self.fake.created = None
        batches.submit(None, ["p2", "p3"], Vocab.load(), log=lambda m: None)
        self.assertEqual([r["custom_id"] for r in self.fake.created], ["paper-3"])

    def test_collect_waits_until_ended_then_saves(self):
        batches.submit(None, ["p1", "p2", "p3"], Vocab.load(), log=lambda m: None)
        saved = []
        con = mock.MagicMock()
        con.execute.return_value.fetchone.return_value = {"slug": "x"}
        with mock.patch.object(extract, "save_reply", lambda *a, **k: saved.append(a[1]) or True):
            stats = batches.collect(con, Vocab.load(), log=lambda m: None)
            self.assertEqual(stats["still_running"], 1)
            self.assertEqual(saved, [])

            usage = NS(input_tokens=1000, output_tokens=500, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                       to_dict=lambda: {})
            ok = NS(stop_reason="end_turn", model="claude-opus-5-5", id="msg_1", usage=usage,
                    content=[NS(type="text", text='{"paper": {}}')])
            refused = NS(stop_reason="refusal", stop_details=NS(category="bio"), usage=usage, content=[])
            self.fake.state = "ended"
            self.fake.results_list = [
                NS(custom_id="paper-1", result=NS(type="succeeded", message=ok)),
                NS(custom_id="paper-2", result=NS(type="succeeded", message=refused)),
                NS(custom_id="paper-3", result=NS(type="errored", error=NS(type="overloaded_error"))),
            ]
            stats = batches.collect(con, Vocab.load(), log=lambda m: None)
        self.assertEqual(saved, ["p1"])
        self.assertEqual((stats["saved"], stats["failed"]), (1, 2))
        self.assertEqual(batches.pending_slugs(), set())               # collected: off the open list
        rec = json.loads((Path(self.tmp.name) / "msgbatch_test123.json").read_text())
        self.assertEqual(rec["outcomes"]["p2"], "declined")


if __name__ == "__main__":
    unittest.main()
