"""Synthetic file-only transitions and failure behavior for the soak observer."""
from pathlib import Path
import json
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import watch_soak as monitor


class Observer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.one, self.two, self.out = [self.home / name for name in ("soak", "week", "reports")]
        self.one.mkdir()
        self.first = self.one / "timeline.jsonl"
        self.second = self.two / "timeline.jsonl"
        self.start = "2099-01-01T00:00:00+00:00"

    def test_order(self):
        self.first.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n{"utc":"2099-01-03T00:00:03Z","completed":tr')
        events = []
        def advance(_):
            events.append(1)
            if len(events) == 1:
                with self.first.open("a") as file:
                    file.write('ue}\n')
                self.two.mkdir()
                self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":0}\n{"utc":"2099-01-03T00:05:09Z","sample":')
            elif len(events) == 2:
                with self.second.open("a") as file:
                    file.write('1}\n')
            elif len(events) == 3:
                self.assertTrue((self.out / "handoff.json").is_file())
                self.assertFalse((self.out / "final.json").exists())
                with self.second.open("a") as file:
                    file.write('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
            else:
                self.fail("missed an event")
        snapshot = dict(start=self.start, health_issues=[], passed=False)
        interim = dict(passed=False, diagnostic_only=True, endurance=dict(start=self.start))
        complete = dict(passed=True, diagnostic_only=False)
        with patch.object(monitor.time, "sleep", side_effect=advance), \
             patch.object(monitor, "report", return_value=snapshot), \
             patch.object(monitor, "transition", side_effect=[interim, complete]) as check:
            monitor.observe(self.one, self.two, self.out, self.home, btmf=True)
        self.assertEqual(check.call_count, 2)
        self.assertTrue(check.call_args_list[0].kwargs["progress"])
        self.assertFalse(check.call_args_list[1].kwargs.get("progress", False))
        self.assertTrue(all(c.kwargs["btmf"] for c in check.call_args_list))
        for name, expected in (("checkpoint", snapshot), ("handoff", interim), ("final", complete)):
            self.assertEqual(json.loads((self.out / (name + ".json")).read_text()), expected)
        with self.assertRaises(FileExistsError):
            monitor.observe(self.one, self.two, self.out, self.home)

    def test_deadline(self):
        self.first.write_text('{"utc":"2026-01-01T00:00:00Z","completed":true}\n')
        deadline = monitor.datetime.fromisoformat("2026-01-01T00:00:00+00:00").timestamp()
        monitor.wait_for(self.one, deadline)
        with self.assertRaisesRegex(ValueError, "late"):
            monitor.wait_for(self.one, deadline - 1)

    def test_retry_after_sample(self):
        self.first.write_text('{"sample":1}\n')
        def advance(_):
            with self.first.open("a") as stream:
                stream.write('{"sample":2}\n')
        with patch.object(monitor.time, "sleep", side_effect=advance), \
             patch.object(monitor, "report", side_effect=[ValueError("partial"), 42]) as replay:
            self.assertEqual(monitor.diagnostic(self.one, replay), 42)
        with patch.object(monitor.time, "sleep") as wait, \
             patch.object(monitor, "report", side_effect=ValueError("bad")) as replay:
            with self.assertRaisesRegex(ValueError, "bad"):
                monitor.diagnostic(self.one, replay)
            replay.assert_called_once()
            self.assertEqual(wait.call_count, 31)
        # Partial timeline lines cannot trigger replay, and the second
        # validation error must propagate without another wait.
        def append(_):
            with self.first.open("a") as stream:
                stream.write('{"sample":3}' if pause.call_count == 1 else "\n")
        with patch.object(monitor.time, "sleep", side_effect=append) as pause, \
             patch.object(monitor, "report", side_effect=[ValueError("partial"), ValueError("invalid")]) as replay:
            with self.assertRaisesRegex(ValueError, "invalid"):
                monitor.diagnostic(self.one, replay)
            self.assertEqual(pause.call_count, 2)
            self.assertEqual(replay.call_count, 2)

    def test_incomplete_or_failed(self):
        with self.assertRaises(ValueError):
            monitor.wait_for(self.two, time.time() - 1)
        self.first.write_text('{"utc":"2099-01-03T00:05:09Z","sample":0}\n')
        with patch.object(monitor.time, "time", return_value=time.time() + 400), self.assertRaises(ValueError):
            monitor.wait_for(self.one, self.home.stat().st_mtime + 500)
        with self.assertRaises(ValueError):
            monitor.observe(self.one, self.two, self.two, self.home)
        self.assertFalse(self.two.exists())
        self.first.write_text('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
        self.two.mkdir()
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n')
        with patch.object(monitor.time, "sleep"), patch.object(monitor, "report", return_value=dict(start=self.start, health_issues=[])), \
             patch.object(monitor, "transition", side_effect=ValueError("gap")), self.assertRaises(ValueError):
            monitor.observe(self.one, self.two, self.out, self.home)
        self.assertFalse((self.out / "handoff.json").exists())
        self.assertFalse((self.out / "final.json").exists())


if __name__ == "__main__":
    unittest.main()
