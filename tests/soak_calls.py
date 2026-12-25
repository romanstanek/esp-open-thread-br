"""Host-only timing controls for the mixed-traffic collector."""
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from soak_fixtures import mesh
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import soak_calls as calls


def record(index, wave_return=8100):
    epoch = datetime(2026, 12, 22, 20, tzinfo=timezone.utc)
    offsets = (4800, 6020, 6800, wave_return, 8500, 8800, 8900, 9950, 10000)
    stamps = [[(epoch + timedelta(milliseconds=t)).isoformat(), t*1_000_000]
              for t in (30000*index + offset for offset in offsets)]
    stream = io.StringIO()
    probe = calls.Round(index)
    with patch.object(calls, "stamp", side_effect=stamps):
        for board in calls.ORDER:
            reply = SimpleNamespace(returncode=0)
            returned = probe.run(board, lambda: reply)
            assert returned is reply
        done = probe.finish(stream)
        assert done == stamps[-1][0]
    return json.loads(stream.getvalue())


class CallTiming(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
        self.log = root / "calls.jsonl"
        self.rows = [record(0), record(1)]

    def replay(self):
        self.log.write_text("".join(json.dumps(r) + "\n" for r in self.rows))
        return calls.analyze(self.root, self.root, "smoke")

    def test_split(self):
        self.assertEqual(self.replay()["events"], [])
        timeline = self.root / "timeline.jsonl"
        rows = timeline.read_text().splitlines()
        event = json.loads(rows[4])
        event["results"]["p"] = False
        rows[4] = json.dumps(event)
        timeline.write_text("\n".join(rows) + "\n")
        log = self.root / "mesh.txt"
        timeout = ("ot ping fd33::2 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
                   "Packet loss = 100.0%.\nDone\nopen-br> ")
        log.write_text(log.read_text().replace(mesh("fd33::2", 1), timeout))
        for delay in (100, 400):
            self.rows[1] = record(1, 8000 + delay)
            result = self.replay()
            self.assertTrue(result["diagnostic_only"] and not result["passed"])
            event, = result["events"]
            t = event["timings"]
            self.assertEqual(event["round"], 1)
            self.assertEqual(t["waveshare"]["after_receipt_us"], delay * 1000)
            self.assertEqual(t["mp10"]["since_previous_return_us"], (500-delay)*1000)
            self.assertEqual(t["p4"]["duration_us"], 1050000)
            self.assertNotIn("fd33", json.dumps(result))
        # A 900 ms command cannot contain the observed timeout.
        self.rows[1]["calls"]["p4"][1] = ["2026-12-22T20:00:39.800000+00:00", 39800000000]
        with self.assertRaisesRegex(ValueError, "mesh wait"):
            self.replay()

    def test_loss(self):
        timeline = self.root / "timeline.jsonl"
        timeline.write_text(timeline.read_text().replace('"w1232": true', '"w1232": false'))
        lan = self.root / "wired.txt"
        lines = lan.read_text().splitlines()
        lines[-6] = "12:00:38.000000 Request timeout for seq 0"
        lines[-5] = lines[-5].replace("38.000000", "38.032000")
        lines[-2] = "2 packets transmitted, 1 packets received, 50.0% packet loss"
        lines[-1] = "round-trip min/avg/max/std-dev = 32.000/32.000/32.000/nan ms"
        lan.write_text("\n".join(lines) + "\n")
        gateway = self.root / "mp10.log"
        gateway.write_text(gateway.read_text().replace("replies=8", "replies=7"))
        for code in (0, 1):
            self.rows[1]["calls"]["waveshare"][2] = code
            event, = self.replay()["events"]
            self.assertEqual(event["timings"]["waveshare"]["after_receipt_us"], 68000)
        # The collector can append an unfinished row after the validated prefix.
        with self.log.open("a") as stream:
            stream.write('{"index":2')
        self.assertEqual(calls.analyze(self.root, self.root, "smoke")["rounds"], 2)

    def test_invalid(self):
        for change in (lambda r: r.pop(), lambda r: r.reverse(),
                       lambda r: r[0].update(index=False), lambda r: r[0].update(extra=1),
                       lambda r: r[0]["calls"]["s3"].__setitem__(2, 1),
                       lambda r: r[0]["calls"]["mp10"][0].__setitem__(1, 8494999999),
                       lambda r: r[1].update(done=["2026-12-22T20:00:40.001000+00:00", 40001000000]),
                       lambda r: r[0]["calls"]["s3"].__setitem__(1, ["2026-12-22T20:00:05.999Z", 5999000000])):
            self.rows = [record(0), record(1)]
            change(self.rows)
            with self.assertRaises(ValueError):
                self.replay()

    def test_abort(self):
        probe = calls.Round(0)
        with self.assertRaises(ValueError):
            probe.run("p4", lambda: None)
        with self.assertRaises(TimeoutError):
            probe.run("s3", Mock(side_effect=TimeoutError))
        with self.assertRaises(ValueError):
            probe.run("s3", lambda: None)
        with self.assertRaises(ValueError):
            probe.finish(io.StringIO())


if __name__ == "__main__":
    unittest.main()
