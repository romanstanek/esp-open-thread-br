"""Offline cold-start replay with synthetic Darwin route tables and socket events."""
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
cold = run_path(str(HERE / "cold_taps.py"))
learning = run_path(str(HERE / "cold_learning.py"))["fixture"]
HOST, PEER, NOON = cold["HOST"], cold["PEER"], cold["NOON"]
review = cold["review"]
STATES = dict(s3="relearned", waveshare="retained", mp10="inconclusive", p4="relearned")


def write(routes, board, samples, events):
    for kind, rows in (("routes", samples), ("events", events)):
        (routes / f"{board}.{kind}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def fixture(root, builds, pin, delayed=False):
    paths, taps = cold["fixture"](root, builds, pin, delayed=delayed)
    routes = root / "observations"
    routes.mkdir()
    for board, state in STATES.items():
        write(routes, board, *learning(NOON[board], taps[board]["router"], state))
    return (paths, builds, pin, HOST, PEER, taps), routes


def private(text, root):
    return cold["redacted"](text, root) and all(value not in text for value in
            ("fd22::", "fe80::", "en0", "Traceback", "PRIVATE"))


def rehearse(root, builds, pin, delayed):
    args, routes = fixture(root, builds, pin, delayed)
    report = review(*args, delayed=delayed, routes=routes)
    assert private(json.dumps(report), root)
    assert {b: row["learning"]["state"] for b, row in report["boards"].items()} == STATES
    # Route observations augment the same console and wire evidence.
    for row in report["boards"].values():
        del row["learning"]
    assert report == review(*args, delayed=delayed)


class ColdRoutes(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.pin = cold["candidate"](self.root)

    def test_normal(self):
        rehearse(self.root, self.root, self.pin, False)

    def test_delayed_carrier(self):
        rehearse(self.root, self.root, self.pin, True)

    def test_add_must_follow_latest_possible_rio(self):
        args, routes = fixture(self.root, self.root, self.pin)
        # The same ADD can be decisive on a synchronized tap and
        # ambiguous on another. Echo receipt limits offset to 5 ms
        # even when the declared tap error is larger.
        for delay in (0, 1, 2, 5, 8):
            samples, events = learning(NOON["s3"], args[-1]["s3"]["router"])
            add = next(row for row in events if row["kind"] == "add")
            add["at"] = NOON["s3"] / cold["SECOND"] - 47.5 + delay / 1000
            add["elapsed"] = add["at"] - events[0]["at"]
            write(routes, "s3", samples, events)
            for error in (0, 1, 5, 20, 100):
                args[-1]["s3"]["uncertainty_ns"] = error * 1_000_000
                with self.subTest(delay_ms=delay, error_ms=error):
                    row = review(*args, routes=routes)["boards"]["s3"]["learning"]
                    self.assertTrue(row["diagnostic_only"])
                    state = "relearned" if delay > min(error, 5) else "inconclusive"
                    self.assertEqual(row["state"], state)

    def test_mismatched_trial(self):
        args, routes = fixture(self.root, self.root, self.pin)
        taps = args[-1]
        for when, router in ((NOON["p4"], taps["s3"]["router"]),
                             (NOON["s3"], taps["p4"]["router"])):
            # Internally consistent samples and events, wrong day or gateway.
            write(routes, "s3", *learning(when, router))
            with self.subTest(when=when), self.assertRaises(ValueError):
                review(*args, routes=routes)
        samples, events = learning(NOON["s3"], taps["s3"]["router"])
        events[0]["index"] += 1
        write(routes, "s3", samples, events)
        with self.assertRaises(ValueError):
            review(*args, routes=routes)

    def test_missing_duplicate_and_malformed(self):
        args, routes = fixture(self.root, self.root, self.pin)
        for kind in ("events", "routes"):
            path = routes / f"s3.{kind}.jsonl"
            original = path.read_bytes()
            path.unlink()
            with self.subTest(missing=kind), self.assertRaises(ValueError):
                review(*args, routes=routes)
            path.hardlink_to(routes / f"p4.{kind}.jsonl")
            with self.subTest(duplicate=kind), self.assertRaises(ValueError):
                review(*args, routes=routes)
            path.unlink()
            path.write_bytes(original + b'{"PRIVATE":\n')
            with self.subTest(malformed=kind), self.assertRaises(ValueError):
                review(*args, routes=routes)
            path.write_bytes(original)

    def test_cli(self):
        args, routes = fixture(self.root, self.root, self.pin)
        inventory = self.root / "inventory.json"
        inventory.write_text(json.dumps(cold["INVENTORY"]))
        command = [sys.executable, HERE.parent / "tools/cold_taps.py", args[0]["s3"].parent,
                   "--routes", routes, "--inventory", inventory, "--uncertainty-ns", str(cold["UNCERTAINTY"]),
                   "--host", HOST, "--peer", PEER, "--build-root", self.root, "--report-sha256", self.pin]
        ok = subprocess.run(command, text=True, capture_output=True, check=True)
        self.assertTrue(private(ok.stdout + ok.stderr, self.root))
        self.assertEqual(json.loads(ok.stdout), json.loads(json.dumps(review(*args, routes=routes))))
        (routes / "mp10.events.jsonl").write_text("PRIVATE " + PEER + "\n")
        bad = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(bad.stdout)
        self.assertTrue(private(bad.stderr, self.root))


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        for delayed in (False, True):
            with TemporaryDirectory() as tmp:
                rehearse(Path(tmp).resolve(), Path(sys.argv[2]).resolve(), sys.argv[4], delayed)
        print("PASS  eight simulated cold starts with route observations, normal and delayed carrier")
    else:
        unittest.main()
