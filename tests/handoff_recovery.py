"""Simulated failures after a board has already accepted withdrawal."""
from pathlib import Path
import runpy
import tempfile
import unittest

fixture = runpy.run_path(str(Path(__file__).with_name("handoff_trial.py")))
Lab, run, schedule = (fixture[k] for k in ("Lab", "run", "schedule"))


class Recovery(unittest.TestCase):
    def collect(self, mode, edge, *, fail_return=False, lost_clears=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "session"
        lab = Lab(mode, True)
        clears = []
        recovery = []
        survivors = []

        def exchange(k, command):
            if len(lab.departures) == edge:
                if command.endswith("prf clear"):
                    clears.append((k, command))
                    if command in lost_clears:
                        # Clear took effect but its acknowledgement was lost.
                        lab.exchange(k, command)
                        raise TimeoutError("clear acknowledgement lost")
                if command == "lab auto":
                    recovery.append(k)
                    if fail_return and k == "m":
                        raise TimeoutError("MP10 unavailable")
            reply = lab.exchange(k, command)
            if command == "lab stop":
                survivors.append(set(lab.fleet.enabled))
                if lab.start is not None and len(lab.departures) == edge and not lost_clears:
                    raise TimeoutError("withdrawal acknowledgement lost")
            return reply

        message = ("MP10 unavailable" if fail_return else
                   "clear acknowledgement lost" if lost_clears else "withdrawal acknowledgement lost")
        with self.assertRaisesRegex(TimeoutError, message):
            run(root, mode, alternate=True, exchange=exchange, host=lab, clock=lab,
                builds=lab.builds(root.parent), preflight=lambda: True)
        edges = schedule(True)[:edge]
        self.assertEqual(lab.departures, [a for a, _, _ in edges])
        self.assertTrue(all(survivors))
        self.assertFalse(lab.fleet.low)
        if mode == "staged":
            self.assertCountEqual(clears, [(edges[-1][0], f"ot br {key} clear") for key in ("routeprf", "rioprf")])
        transcript = (root / "runner.txt").read_text()
        self.assertEqual(transcript.count(" final "), edge - 1)
        if fail_return:
            self.assertEqual(recovery, ["m", "p"])
            self.assertEqual(lab.fleet.enabled, {"p", edges[-1][1]})
            self.assertIn(edges[-1][1], lab.custom)
            self.assertNotIn("restored True", transcript)
            self.assertFalse((root / "restored.large").exists())
        else:
            self.assertEqual(lab.fleet.enabled, set("mp"))
            self.assertTrue(transcript.endswith(f"restored {not lost_clears}\n"))
            self.assertTrue((root / "restored.large").is_file())

    def test_lost_withdrawal_reply(self):
        for edge in (1, 7):
            for mode in ("immediate", "staged"):
                with self.subTest(mode=mode, edge=edge):
                    self.collect(mode, edge)

    def test_failed_mp10_return_preserves_s3(self):
        # Edge seven takes P4 down with only S3 left to carry traffic.
        self.collect("staged", 7, fail_return=True)

    def test_clear_timeouts_still_attempt_both_and_restore(self):
        route, rio = "ot br routeprf clear", "ot br rioprf clear"
        for lost in ((route,), (rio,), (route, rio)):
            with self.subTest(lost=lost):
                self.collect("staged", 1, lost_clears=lost)


if __name__ == "__main__":
    unittest.main()
