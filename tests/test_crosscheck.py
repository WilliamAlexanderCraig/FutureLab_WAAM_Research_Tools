"""Second opinions: lining up two blind answers, scoring a checker's verdicts against the paper, hiding who wrote what
from the judge, and a whole run with the models faked (nothing is sent to LM Studio or Claude)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from defecttool import crosscheck as x, db
from defecttool.vocab import Vocab

PAGES = {1: "Porosity was observed in the aluminium walls built by cold metal transfer in this study.",
         2: "Hydrogen from the wire surface caused the pores, as the gas could not escape before solidification.",
         3: "Acoustic emission recorded bursts while the arc was on whenever a pore formed in the layer.",
         4: "Cleaning the wire with acetone removed most of the porosity in the second set of walls."}


def ev(page, quote):
    return [{"page": page, "quote": quote}]


def fact(text, page, quote):
    return {"text": text, "evidence": ev(page, quote)}


def det(sensor, timing="in_situ", result="detected", page=3,
        quote="Acoustic emission recorded bursts while the arc was on whenever a pore formed"):
    return {"sensor": sensor, "timing": timing, "purpose": "detection", "result": result, "signal": "bursts",
            "evidence": ev(page, quote)}


def example(kind="Porosity", material="Aluminium Alloys", **lists):
    e = {"defect_type": kind, "mechanism": None, "material": material, "material_detail": None,
         "process": "Cold Metal Transfer (CMT)", "shielding_gas": None, "induced": False,
         "defect": [], "causes": [], "detections": [], "mitigations": []}
    e.update(lists)
    return e


FIRST = {"paper": {"title": "t", "authors": [], "year": 2024, "doi": None, "pdf_file": "p.pdf", "paper_type": "experiment"},
         "_meta": {"extractor": "google/gemma-4-26b-a4b via LM Studio (local)"},
         "examples": [example(
             defect=[fact("Pores in the walls", 1, "Porosity was observed in the aluminium walls built by cold metal transfer")],
             causes=[fact("Hydrogen from the wire surface", 2, "Hydrogen from the wire surface caused the pores, as the gas could not escape"),
                     fact("Too much heat input", 2, "as the gas could not escape before solidification")],
             detections=[det("Acoustic Emission Sensor")])]}
SECOND = {"paper": dict(FIRST["paper"]), "examples": [
    example(kind="pores",
            defect=[fact("Porous aluminium walls", 1, "Porosity was observed in the aluminium walls built by cold metal transfer")],
            causes=[fact("Hydrogen on the wire's surface caused the pores", 2,
                         "Hydrogen from the wire surface caused the pores, as the gas could not escape")],
            detections=[det("acoustic emission", timing="between_layers")],
            mitigations=[{"text": "Clean the wire with acetone", "tested": True,
                          "evidence": ev(4, "Cleaning the wire with acetone removed most of the porosity")}]),
    example(kind="Cracking", defect=[fact("Cracks", 3, "whenever a pore formed in the layer and the arc was on")], causes=[fact("Hot cracking", 1, "Porosity was observed in the aluminium walls built by")])]}


class Compare(unittest.TestCase):
    def setUp(self):
        self.vocab = Vocab.load()

    def test_lines_up_the_two_answers(self):
        cmp = x.compare(FIRST, SECOND, self.vocab)
        c = cmp["counts"]
        pair = next(r for r in cmp["examples"] if r["a"] == 1)
        self.assertEqual(pair["b"], 1)                                     # "pores" is Porosity
        self.assertEqual(pair["lists"]["causes"]["agreed"][0][:2], ["ex1.causes.1", "b:ex1.causes.1"])   # same quote
        self.assertEqual(pair["lists"]["causes"]["only_a"], ["ex1.causes.2"])
        self.assertEqual(pair["lists"]["detections"]["differ"][0][3], {"timing": ["in_situ", "between_layers"]})
        self.assertEqual(pair["lists"]["mitigations"]["only_b"], ["b:ex1.mitigations.1"])
        self.assertEqual(pair["lists"]["defect"]["agreed"][0][:2], ["ex1.defect.1", "b:ex1.defect.1"])
        crack = next(r for r in cmp["examples"] if r["b"] == 2)
        self.assertIsNone(crack["a"])
        self.assertEqual(crack["only_b"], ["b:ex2.defect.1", "b:ex2.causes.1"])
        self.assertEqual((c["examples_matched"], c["agreed"], c["differ"]), (1, 2, 1))
        self.assertTrue(0 < c["agreement"] < 1)

    def test_overlapping_quotes_and_spacing(self):
        a = fact("Width grows", 1, "The molten pool widths increase as the temperature rises. This penetration width increase causes the deposited metal")
        b = fact("Height falls", 1, "This penetra- tion width increase causes the deposited metal width to increase and the height to fall")
        self.assertEqual(x.fact_similarity("defect", a, b, self.vocab), 1.0)     # one sentence, quoted from two ends
        one = dict(FIRST, examples=[dict(FIRST["examples"][0], shielding_gas="Ar + 20 % CO2")])
        two = dict(FIRST, examples=[dict(FIRST["examples"][0], shielding_gas="Ar + 20% CO2")])
        self.assertEqual(x.compare(one, two, self.vocab)["examples"][0]["fields"], {})

    def test_the_judge_cant_tell_who_wrote_what(self):
        cmp = x.compare(FIRST, SECOND, self.vocab)
        groups, fact_keys, example_keys, labels = x.disputed(cmp, FIRST, SECOND)
        self.assertFalse([k for k in fact_keys + example_keys if "b:" in k])
        self.assertIn("ex1.causes.2", labels.values())
        self.assertIn("b:ex1.mitigations.1", labels.values())
        self.assertIn("b:ex2", labels.values())                          # the cracking example only the second had
        self.assertNotIn("b:", x.notes_text(groups))


class Scoring(unittest.TestCase):
    def test_quotes_decide_a_confirmation(self):
        keys = ["ex1.causes.1", "ex1.causes.2", "ex1.defect.1"]
        reply = {"facts": [
            {"key": "ex1.causes.1", "verdict": "confirmed", "reason": "", "correction": "",
             "evidence": ev(2, "Hydrogen from the wire surface caused the pores, as the gas could not escape")},
            {"key": "ex1.causes.2", "verdict": "confirmed", "reason": "", "correction": "",
             "evidence": ev(2, "The heat input was far too high in every one of the walls")},
            {"key": "nonsense", "verdict": "confirmed", "reason": "", "correction": "", "evidence": []}],
            "examples": [{"example": "ex1", "observed": "yes", "labels": "right", "note": ""}],
            "missed": [{"defect_type": "Humping", "what": "made up", "evidence": ev(1, "humps formed along every layer of the wall")}]}
        s = x.score_check(reply, keys, ["ex1"], PAGES)
        self.assertEqual(s["facts"]["ex1.causes.1"]["status"], "confirmed")
        self.assertEqual(s["facts"]["ex1.causes.2"]["status"], "confirmed_unquoted")
        self.assertEqual(s["facts"]["ex1.defect.1"]["status"], "no_answer")
        self.assertNotIn("nonsense", s["facts"])
        c = x.check_counts(s)
        self.assertEqual((c["confirmed"], c["confirmed_unquoted"], c["no_answer"], c["missed"]), (1, 1, 1, 0))

    def test_schemas(self):
        local = x.check_schema(["ex1.causes.1"], ["ex1"])
        facts = local["properties"]["facts"]
        self.assertEqual(facts["items"]["properties"]["key"]["enum"], ["ex1.causes.1"])
        self.assertEqual((facts["minItems"], facts["maxItems"]), (1, 1))
        remote = json.dumps(x.check_schema(["ex1.causes.1"], ["ex1"], local=False))
        self.assertNotIn("minLength", remote)
        self.assertNotIn("minItems", remote)
        self.assertEqual(list(x.check_schema([], [], missed=True)["properties"]), ["missed"])   # a "none" paper


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "drafts").mkdir()
        (self.tmp / "drafts" / "p1.json").write_text(json.dumps(FIRST))
        self.con = sqlite3.connect(":memory:", check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        db.init(self.con, Vocab.load())
        self.con.execute("INSERT INTO papers (slug, title) VALUES ('p1', 'A paper')")
        for target, value in (("DRAFT_DIR", self.tmp / "drafts"), ("CROSS_DIR", self.tmp / "cross")):
            p = mock.patch.object(x, target, value); p.start(); self.addCleanup(p.stop)
        for target, value in (("_pages", lambda slug, d: PAGES),):
            p = mock.patch.object(x, target, value); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(x.ex, "paper_text", lambda slug: "\n".join(f"=== PAGE {k} ===\n{v}" for k, v in PAGES.items()))
        p.start(); self.addCleanup(p.stop)
        self.loaded = [{"id": "google/gemma-4-26b-a4b", "context": 65536}]
        self.switches = []
        from defecttool import localllm
        def use_model(m, log=None, context=None):
            self.switches.append(m); self.loaded = [{"id": m, "context": 65536}]; return self.loaded[0]

        def restore(prev, log=None):
            self.switches.append("restore:" + prev[0]["id"]); self.loaded = prev
        for name, fn in (("status", lambda: {"reachable": True, "loaded": self.loaded, "available": []}),
                         ("use_model", use_model), ("restore", restore)):
            p = mock.patch.object(localllm, name, fn); p.start(); self.addCleanup(p.stop)

    def test_check_saves_its_verdicts_and_puts_the_model_back(self):
        reply = {"facts": [{"key": k, "verdict": "confirmed", "reason": "", "correction": "",
                            "evidence": ev(2, "Hydrogen from the wire surface caused the pores, as the gas could not escape")}
                           for k in ("ex1.defect.1", "ex1.causes.1", "ex1.causes.2", "ex1.detections.1")],
                 "examples": [{"example": "ex1", "observed": "yes", "labels": "right", "note": ""}], "missed": []}
        with mock.patch.object(x, "ask", return_value=(reply, {"model": "qwen/qwen4-35b-a3b", "seconds": 1, "cost_usd": 0})) as ask:
            stats = x.run(self.con, ["p1"], Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None)
        self.assertEqual(stats["done"], 1)
        self.assertIn("ex1.causes.2", ask.call_args.args[1])                      # the notes are in the message
        self.assertEqual(self.switches, ["qwen/qwen4-35b-a3b", "restore:google/gemma-4-26b-a4b"])
        row = self.con.execute("SELECT * FROM crosschecks").fetchone()
        self.assertEqual((row["mode"], json.loads(row["counts"])["confirmed"]), ("check", 4))
        self.assertFalse(x.summary(self.con)[0]["stale"])
        draft = dict(FIRST, examples=[])                                          # re-extracted: out of date
        (self.tmp / "drafts" / "p1.json").write_text(json.dumps(draft))
        self.assertTrue(x.summary(self.con)[0]["stale"])

    def test_the_same_model_cant_check_itself(self):
        with mock.patch.object(x, "ask") as ask:
            stats = x.run(self.con, ["p1"], Vocab.load(), "check", "google/gemma-4-26b-a4b", log=lambda *_: None)
        ask.assert_not_called()
        self.assertEqual(stats["skipped"], 1)

    def test_blind_then_judge(self):
        prep = (None, "instructions", "paper")
        judged = {"facts": [], "examples": []}

        def fake_ask(system, user, slug, log, model, *schemas):
            if model == "qwen/qwen4-35b-a3b":
                return SECOND, {"model": model, "seconds": 1, "cost_usd": 0}
            props = schemas[0]["properties"]
            judged["facts"] = props["facts"]["items"]["properties"]["key"]["enum"]
            return ({"facts": [{"key": k, "verdict": "not_found", "reason": "", "correction": "", "evidence": []}
                               for k in judged["facts"]],
                     "examples": [{"example": k, "observed": "no", "labels": "unsure", "note": ""}
                                  for k in (props.get("examples") or {"items": {"properties": {"example": {"enum": []}}}})
                                  ["items"]["properties"]["example"]["enum"]]},
                    {"model": model, "seconds": 1, "cost_usd": 0})
        with mock.patch.object(x, "ask", side_effect=fake_ask), mock.patch.object(x.ex, "prepare", return_value=prep), \
                mock.patch("defecttool.localprompt.augment", lambda s, slug=None: s):
            stats = x.run(self.con, ["p1"], Vocab.load(), "blind", "qwen/qwen4-35b-a3b", judge="prism-ml/bonsai-27b",
                          log=lambda *_: None)
        self.assertEqual(stats["done"], 1)
        self.assertEqual(self.switches, ["qwen/qwen4-35b-a3b", "prism-ml/bonsai-27b", "restore:google/gemma-4-26b-a4b"])
        data = x.load("p1")["blind"]
        self.assertEqual(data["judge"]["counts"]["a_confirmed"], 0)
        self.assertIn("ex1.causes.2", data["judge"]["facts"])                 # mapped back to the real keys
        self.assertEqual(data["judge"]["examples"]["b:ex2"]["observed"], "no")
        d = x.detail("p1")
        self.assertIn("b:ex1.mitigations.1", d["second_facts"])

        # judge again only, a few points per call: same verdicts, both answers kept, and gemma (which wrote the
        # first answer) may judge
        calls = []
        def counting_ask(system, user, slug, log, model, *schemas):
            calls.append(len(schemas[0]["properties"]["facts"]["items"]["properties"]["key"]["enum"]))
            return fake_ask(system, user, slug, log, model, *schemas)
        with mock.patch.object(x, "ask", side_effect=counting_ask), mock.patch.object(x, "JUDGE_BATCH", 2):
            stats = x.run(self.con, ["p1"], Vocab.load(), "judge", "google/gemma-4-26b-a4b", log=lambda *_: None)
        self.assertEqual(stats["done"], 1)
        self.assertTrue(len(calls) > 1 and max(calls) <= 2)
        again = x.load("p1")["blind"]
        self.assertEqual(set(again["judge"]["facts"]), set(data["judge"]["facts"]))
        self.assertEqual(again["judge"]["examples"]["b:ex2"]["observed"], "no")
        self.assertEqual(again["second"], data["second"])
        self.assertEqual(again["earlier_judges"]["prism-ml/bonsai-27b"]["facts"], data["judge"]["facts"])
        js, split = x.judges(again)
        self.assertEqual([j["short"] for j in js], ["gemma-4-26b-a4b", "bonsai-27b"])      # the latest first
        self.assertEqual(split, set())                                                   # same verdicts
        again["judge"]["facts"]["ex1.causes.2"] = {"status": "confirmed"}
        self.assertEqual(x.judges(again)[1], {"ex1.causes.2"})

    def _papers(self, n):
        slugs = [f"p{i}" for i in range(1, n + 1)]
        for sl in slugs[1:]:
            (self.tmp / "drafts" / f"{sl}.json").write_text(json.dumps(FIRST))
            self.con.execute("INSERT INTO papers (slug, title) VALUES (?, 'A paper')", (sl,))
        return slugs

    def _slow_check(self, state):
        import threading, time
        lock = threading.Lock()
        reply = {"facts": [{"key": "ex1.defect.1", "verdict": "confirmed", "reason": "", "correction": "",
                            "evidence": ev(2, "Hydrogen from the wire surface caused the pores, as the gas could not escape")}],
                 "examples": [], "missed": []}

        def fake_ask(system, user, slug, log, model, *schemas):
            with lock:
                state["now"] += 1; state["most"] = max(state["most"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return reply, {"model": model, "seconds": 1, "cost_usd": 0}
        return fake_ask

    def test_several_papers_at_a_time(self):
        slugs = self._papers(7)
        state, steps = {"now": 0, "most": 0}, []
        with mock.patch.object(x, "ask", side_effect=self._slow_check(state)), \
                mock.patch("defecttool.adjlocal.parallel_slots", return_value=4):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None,
                          progress=lambda d, n: steps.append((d, n)), parallel=3)
        self.assertEqual(stats, {"done": 7, "failed": 0, "skipped": 0})
        self.assertEqual(state["most"], 3)                                     # never more than asked for
        self.assertEqual(steps[-1], (7, 7))
        self.assertEqual(self.con.execute("SELECT count(*) FROM crosschecks").fetchone()[0], 7)
        self.assertEqual(self.switches, ["qwen/qwen4-35b-a3b", "restore:google/gemma-4-26b-a4b"])   # loaded once

    def test_stopping_lets_the_started_papers_finish(self):
        slugs = self._papers(8)
        state, asked = {"now": 0, "most": 0}, []
        slow = self._slow_check(state)

        def ask(*a):
            asked.append(a[2]); return slow(*a)
        with mock.patch.object(x, "ask", side_effect=ask), mock.patch("defecttool.adjlocal.parallel_slots", return_value=4):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None,
                          should_stop=lambda: len(asked) >= 2, parallel=2)
        self.assertEqual(stats["done"], len(asked))                            # what started was finished and saved
        self.assertLess(len(asked), 8)

    def test_only_as_many_as_fit_the_context(self):
        slugs = self._papers(6)
        state = {"now": 0, "most": 0}
        need = x.tokens_needed("p1", "check")
        self.loaded = [{"id": "qwen/qwen4-35b-a3b", "context": 2 * need + 10}]      # room for two at a time
        with mock.patch.object(x, "ask", side_effect=self._slow_check(state)), \
                mock.patch("defecttool.adjlocal.parallel_slots", return_value=4), \
                mock.patch("defecttool.localllm.use_model", lambda m, log=None, context=None: self.loaded[0]):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None, parallel=4)
        self.assertEqual(stats["done"], 6)
        self.assertEqual(state["most"], 2)

    def test_small_papers_go_ahead_of_a_big_one(self):
        slugs = self._papers(6)
        state, order = {"now": 0, "most": 0}, []
        slow = self._slow_check(state)
        sizes = {"p1": 40, "p2": 40, "p3": 90, "p4": 40, "p5": 40, "p6": 40}       # p3 needs most of the room
        self.loaded = [{"id": "qwen/qwen4-35b-a3b", "context": 100}]

        def ask(*a):
            order.append(a[2]); return slow(*a)
        with mock.patch.object(x, "ask", side_effect=ask), mock.patch.object(x, "tokens_needed", lambda s, ph: sizes[s]), \
                mock.patch("defecttool.adjlocal.parallel_slots", return_value=4), \
                mock.patch("defecttool.localllm.use_model", lambda m, log=None, context=None: self.loaded[0]):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None, parallel=2)
        self.assertEqual(stats["done"], 6)
        self.assertLess(order.index("p4"), order.index("p3"))                    # p4 didn't wait behind p3
        self.assertEqual(state["most"], 2)
        self.assertLess(order.index("p3"), order.index("p6"))                    # but p3 wasn't left to the end

    def test_a_paper_that_runs_out_of_shared_context_runs_again_alone(self):
        slugs = self._papers(4)
        slow, asked = self._slow_check({"now": 0, "most": 0}), []
        self.loaded = [{"id": "qwen/qwen4-35b-a3b", "context": 1000}]

        def ask(*a):
            asked.append(a[2])
            if a[2] == "p2" and asked.count("p2") == 1:
                raise x.ContextFull("Context size has been exceeded.")
            return slow(*a)
        with mock.patch.object(x, "ask", side_effect=ask), mock.patch.object(x, "tokens_needed", lambda s, ph: 100), \
                mock.patch("defecttool.adjlocal.parallel_slots", return_value=4), \
                mock.patch("defecttool.localllm.use_model", lambda m, log=None, context=None: self.loaded[0]):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lambda *_: None, parallel=4)
        self.assertEqual((stats["done"], stats["failed"]), (4, 0))
        self.assertEqual(asked.count("p2"), 2)

    def test_stops_when_the_model_is_reloaded_smaller(self):
        slugs = self._papers(6)
        asked, lines = [], []
        slow = self._slow_check({"now": 0, "most": 0})

        def ask(*a):
            asked.append(a[2])
            if len(asked) == 2:                                                  # LM Studio reloads it, JIT default
                self.loaded = [{"id": "qwen/qwen4-35b-a3b", "context": 8192}]
            return slow(*a)
        with mock.patch.object(x, "ask", side_effect=ask), mock.patch("defecttool.adjlocal.parallel_slots", return_value=4):
            stats = x.run(self.con, slugs, Vocab.load(), "check", "qwen/qwen4-35b-a3b", log=lines.append, parallel=1)
        self.assertEqual((stats["done"], stats["skipped"]), (2, 4))
        self.assertTrue(any("8,192-token context" in l for l in lines))

    def test_a_model_loaded_with_a_small_context_is_loaded_again(self):
        from defecttool import localllm
        mock.patch.stopall()
        calls, state = [], {"ctx": 8192}
        with mock.patch.object(localllm, "status", lambda: {"reachable": True, "available": [],
                                                            "loaded": [{"id": "q", "context": state["ctx"]}] if state["ctx"] else []}), \
                mock.patch.object(localllm, "lms_cli", return_value="lms"), \
                mock.patch.object(localllm, "_lms", lambda *a, **k: calls.append(a[:2]) or state.update(
                    ctx=None if a[0] == "unload" else 65536) or (True, "")):
            got = localllm.use_model("q", log=lambda *_: None)
        self.assertEqual(calls, [("unload", "q"), ("load", "q")])
        self.assertEqual(got["context"], 65536)

    def test_judge_batches_split_big_examples(self):
        facts = [(f"ex1.causes.{i}", "c", {}) for i in range(1, 6)]
        groups = [("ex1", "head 1", facts), ("ex2", "head 2", [("ex2.defect.1", "d", {})])]
        b = x.judge_batches(groups, ["ex1", "ex2"], size=2)
        self.assertEqual([fks for _, fks, _ in b], [["ex1.causes.1", "ex1.causes.2"], ["ex1.causes.3", "ex1.causes.4"],
                                                    ["ex1.causes.5", "ex2.defect.1"]])
        self.assertEqual([eks for _, _, eks in b], [["ex1"], [], ["ex2"]])
        self.assertEqual(b[1][0][0][1], "head 1")                              # the header goes with every piece


if __name__ == "__main__":
    unittest.main()
