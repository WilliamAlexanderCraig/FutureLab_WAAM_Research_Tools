"""The shared runner: Stop works at once, hung items are given up on, and a dropped connection pauses the run
instead of saving wrong 'nothing found' answers."""

import threading
import time
import unittest

from defecttool import parallel


class Runner(unittest.TestCase):
    def test_all_results_arrive_on_the_calling_thread(self):
        seen, me = [], threading.get_ident()
        stats = parallel.run(list(range(10)), lambda x: x * 2, lambda i, r: seen.append((i, r, threading.get_ident())),
                             workers=3, log=lambda m: None)
        self.assertEqual(sorted((i, r) for i, r, _ in seen), [(i, 2 * i) for i in range(10)])
        self.assertTrue(all(t == me for _, _, t in seen))
        self.assertEqual(stats, {"stopped": 0, "abandoned": 0})

    def test_stop_returns_within_seconds_even_with_hung_work(self):
        release = threading.Event()
        stop = {"now": False}
        threading.Timer(0.5, lambda: stop.update(now=True)).start()
        t0 = time.monotonic()
        stats = parallel.run([1, 2, 3, 4, 5], lambda x: release.wait(30), lambda i, r: None, workers=2,
                             log=lambda m: None, should_stop=lambda: stop["now"])
        release.set()
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(stats["stopped"], 5)

    def test_hung_item_is_given_up_on(self):
        release = threading.Event()
        got = {}
        stats = parallel.run(["slow", "fast"], lambda x: release.wait(30) if x == "slow" else "ok",
                             lambda i, r: got.__setitem__(i, r), workers=2, log=lambda m: None, item_timeout=1)
        release.set()
        self.assertEqual(got["fast"], "ok")
        self.assertIsInstance(got["slow"], TimeoutError)
        self.assertEqual(stats["abandoned"], 1)

    def test_offline_negative_answers_are_retried_not_saved(self):
        net = {"up": False, "checks": 0}

        def check(max_age=10.0):
            net["checks"] += 1
            if net["checks"] > 4:
                net["up"] = True            # the connection comes back
            return net["up"]

        def work(x):
            return "found" if net["up"] else "nothing"   # offline, every lookup "finds nothing"

        got, logs = {}, []
        with unittest.mock.patch.object(parallel, "_sleep", lambda s, stop: False):
            parallel.run(["a", "b"], work, lambda i, r: got.__setitem__(i, r), workers=1, log=logs.append,
                         is_negative=lambda r: r == "nothing", online_check=check, pause_after=1)
        self.assertEqual(got, {"a": "found", "b": "found"})
        self.assertTrue(any("Internet connection lost" in m for m in logs))
        self.assertTrue(any("Back online" in m for m in logs))

    def test_network_down_is_never_saved_as_an_answer(self):
        got = {}

        def work(x):
            raise parallel.NetworkDown("no route")
        with unittest.mock.patch.object(parallel, "_sleep", lambda s, stop: False):
            parallel.run(["a"], work, lambda i, r: got.__setitem__(i, r), workers=1, log=lambda m: None,
                         online_check=lambda max_age=10.0: True)
        self.assertIsInstance(got["a"], parallel.NetworkDown)     # reported as an error, so the caller skips it

    def test_on_result_can_stop_the_run(self):
        got = []
        stats = parallel.run(list(range(20)), lambda x: x, lambda i, r: (got.append(i), "stop")[1], workers=1,
                             log=lambda m: None)
        self.assertEqual(len(got), 1)
        self.assertGreater(stats["stopped"], 0)


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
