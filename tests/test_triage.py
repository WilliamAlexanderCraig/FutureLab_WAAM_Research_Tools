"""The quick check (triage): storing verdicts, choosing what goes on to full extraction, retrying rate limits."""

import json
import sqlite3
import unittest
from unittest import mock

from defecttool import db, triage
from defecttool.vocab import Vocab


def reply(verdict, reason="r"):
    return json.dumps({"verdict": verdict, "own_experiments": True, "process": "CMT", "defects": ["Porosity"],
                       "reason": reason, "quote": None, "page": None})


class Triage(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        for s, extracted in (("a", 0), ("b", 0), ("c", 0), ("d", 1)):
            self.con.execute("INSERT INTO papers (slug, title, extracted) VALUES (?, ?, ?)", (s, s, extracted))
        self.con.commit()

    def test_verdicts_decide_what_goes_on(self):
        self.assertEqual(triage.to_do(self.con), ["a", "b", "c"])          # extracted papers aren't checked
        triage.save(self.con, "a", reply("yes"), "haiku")
        triage.save(self.con, "b", reply("unsure"), "haiku")
        triage.save(self.con, "c", reply("no", "a review"), "haiku")
        self.assertEqual(triage.worth_extracting(self.con), ["a", "b"])     # unsure goes on: losing a paper costs more
        self.assertEqual(triage.to_do(self.con), [])
        note = json.loads(self.con.execute("SELECT triage_note FROM papers WHERE slug = 'c'").fetchone()[0])
        self.assertEqual(note["reason"], "a review")

    def test_bad_replies_are_not_saved(self):
        self.assertIsNone(triage.save(self.con, "a", "not json", "x"))
        self.assertIsNone(triage.save(self.con, "a", json.dumps({"verdict": "maybe"}), "x"))
        self.assertEqual(triage.to_do(self.con), ["a", "b", "c"])

    def test_run_with_a_fake_model(self):
        answers = {"a": reply("yes"), "b": reply("no"), "c": None}
        with mock.patch.object(triage, "prepare", lambda con, s, v, log=print: ({"title": s}, "sys", s)), \
                mock.patch.object(triage, "_claude_reply",
                                  lambda system, user, slug, log: (answers[user], "fake", 0.001) if answers[user] else None):
            stats = triage.run(self.con, ["a", "b", "c"], Vocab.load(), log=lambda m: None)
        self.assertEqual((stats["yes"], stats["no"], stats["failed"]), (1, 1, 1))
        self.assertEqual(triage.to_do(self.con), ["c"])                     # the failed one stays to do

    def test_rate_limits_are_waited_out(self):
        import anthropic
        calls = []

        def call():
            calls.append(1)
            if len(calls) < 3:
                raise anthropic.RateLimitError("slow down", response=mock.Mock(headers={"retry-after": "1"}), body=None)
            return "ok"
        with mock.patch("time.sleep") as sleep:
            self.assertEqual(triage.call_with_retry(call, "a", log=lambda m: None), "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_prompt_counts_distortion_and_sensor_detected_defects(self):
        p = triage.build_prompt(Vocab.load())
        for phrase in ("distortion", "machine-learning model classified", "When in doubt", "review"):
            self.assertIn(phrase, p)


if __name__ == "__main__":
    unittest.main()
