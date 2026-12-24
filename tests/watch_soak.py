"""Synthetic file-only transitions and failure behavior for the soak observer."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import watch_soak as monitor


class Observer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.one, self.two, self.out = [self.home / name for name in ("soak", "week", "reports")]
        self.capture(self.one)
        self.first = self.one / "timeline.jsonl"
        self.second = self.two / "timeline.jsonl"
        self.start = "2099-01-01T00:00:00+00:00"

    def capture(self, directory):
        directory.mkdir()
        for name in monitor.INPUTS:
            if name != "timeline.jsonl":
                (directory / name).write_bytes(b"original\n")

    def test_capture_history(self):
        self.first.write_bytes(b"partial")
        history = monitor.CaptureHistory(self.one)
        history.check()
        with self.first.open("ab") as stream:
            stream.write(b" line\n" + b"x" * 1048576)
        history.check(seal=True)
        history.check()
        for name in monitor.INPUTS:
            path = self.one / name
            saved = path.read_bytes()
            for changed in (saved[:-1], b"!" + saved[1:], saved + b"extra"):
                path.write_bytes(changed)
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "changed"):
                    history.check()
                path.write_bytes(saved)

    def test_history_across_replays(self):
        self.first.write_text('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
        self.capture(self.two)
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n'
                               '{"utc":"2099-01-08T00:00:03Z","completed":true}\n')
        snapshot = dict(start=self.start, health_issues=[])
        qualified = dict(start=self.start, passed=True, diagnostic_only=False)
        def replay(*args, progress=False, **kwargs):
            if progress:
                replacement = self.home / "replacement"
                replacement.write_bytes(self.second.read_bytes())
                replacement.replace(self.second)
            return dict(soak=qualified, endurance=dict(start=self.start), passed=not progress,
                        diagnostic_only=progress)
        with patch.object(monitor, "report", side_effect=[snapshot, qualified]), \
             patch.object(monitor, "transition", side_effect=replay), self.assertRaisesRegex(ValueError, "replaced"):
            monitor.observe(self.one, self.two, self.out, self.home)
        self.assertFalse((self.out / "handoff.json").exists())
        self.assertFalse((self.out / "final.json").exists())

    def test_order(self):
        self.first.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n{"utc":"2099-01-03T00:00:03Z","completed":tr')
        events = []
        def advance(_):
            events.append(1)
            if len(events) == 1:
                with self.first.open("a") as file:
                    file.write('ue}\n')
                self.capture(self.two)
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
        qualified = dict(start=self.start, passed=True, diagnostic_only=False)
        interim = dict(passed=False, diagnostic_only=True, soak=qualified, endurance=dict(start=self.start))
        complete = dict(passed=True, diagnostic_only=False, soak=qualified, endurance=dict(start=self.start))
        with patch.object(monitor.time, "sleep", side_effect=advance), \
             patch.object(monitor, "report", side_effect=[snapshot, qualified]), \
             patch.object(monitor, "transition", side_effect=[interim, complete]) as check:
            monitor.observe(self.one, self.two, self.out, self.home, btmf=True)
        self.assertEqual(check.call_count, 2)
        self.assertTrue(check.call_args_list[0].kwargs["progress"])
        self.assertFalse(check.call_args_list[1].kwargs.get("progress", False))
        self.assertTrue(all(c.kwargs["btmf"] for c in check.call_args_list))
        for name, expected in (("checkpoint", snapshot), ("soak", qualified), ("handoff", interim), ("final", complete)):
            self.assertEqual(json.loads((self.out / (name + ".json")).read_text()), expected)
        with self.assertRaises(FileExistsError):
            monitor.observe(self.one, self.two, self.out, self.home)

    def failed_run(self):
        span, interval = monitor.MODES["soak"]
        self.prior = self.home / "failed"
        self.capture(self.prior)
        self.footer = self.prior / "timeline.jsonl"
        self.footer.write_text('{}\n' * (2 + span // interval + span // 30)
                               + '{"utc":"2099-01-03T00:00:08Z","completed":true,"probe_anomalies":1}\n')
        self.first.write_text('{"utc":"2099-01-03T00:05:16Z","sample":1}\n')
        return dict(start=self.start, end="2099-01-03T00:00:07+00:00", samples=577,
                    passed=False, diagnostic_only=True, health_issues=[], observed_span_s=span+3,
                    clocks={"p4": dict(uptime_span_s=span+1)},
                    probes=dict(mesh_losses=[dict(round=981, direction="m")]))

    def test_retry_observer(self):
        prior = self.failed_run()
        self.out.mkdir()
        with patch.object(monitor, "report", return_value=prior) as read:
            end = monitor.wait_for_retry(self.prior, self.one, self.out, self.home, btmf=True)
        self.assertEqual(end.isoformat(), "2099-01-03T00:00:08+00:00")
        self.assertEqual(read.call_count, 2)
        for call in read.call_args_list:
            self.assertEqual(call.args, (self.prior, self.home, "soak"))
            self.assertEqual(call.kwargs, dict(progress=True, diagnose_loss=True, btmf=True))
        for name in ("prior-checkpoint.json", "prior-failed.json"):
            self.assertEqual(json.loads((self.out / name).read_text()), prior)
        self.assertFalse((self.out / "final.json").exists())

    def test_reject_changed_history(self):
        prior = self.failed_run()
        for i, change in enumerate((
                dict(probes={}), dict(probes=dict(mesh_losses=[dict(round=982, direction="m")])),
                dict(probes=dict(mesh_losses=prior["probes"]["mesh_losses"] * 2)),
                dict(start="2099-01-01T00:00:01+00:00"), dict(samples=576),
                dict(clocks={"p4": dict(uptime_span_s=172799)}), dict(health_issues=["s3"]),
                dict(observed_span_s=172799), dict(passed=True), dict(diagnostic_only=False))):
            directory = self.home / str(i)
            with patch.object(monitor, "report", side_effect=[prior, dict(prior, **change)]), \
                 self.assertRaises(ValueError):
                monitor.observe(self.one, self.two, directory, self.home, after_loss=self.prior)
            self.assertFalse((directory / "prior-failed.json").exists())
        original = self.footer.read_text()
        for i, bad in enumerate((original.replace('":1}', '":true}'), original + '{}\n',
                                 original.replace('":1}', '":0}'), original[3:])):
            self.footer.write_text(bad)
            with patch.object(monitor, "report", return_value=prior), self.assertRaises(ValueError):
                monitor.observe(self.one, self.two, self.home / f"footer{i}", self.home, after_loss=self.prior)

    def test_retry_window_and_independent_gate(self):
        prior = self.failed_run()
        with self.first.open("a") as stream:
            stream.write('{"utc":"2099-01-05T00:00:17Z","completed":true}\n')
        for i, stamp in enumerate(("00:00:07", "00:05:08", "00:00:09")):
            retry = dict(start=f"2099-01-03T{stamp}+00:00", health_issues=[])
            directory = self.home / str(i)
            with patch.object(monitor, "report", side_effect=[prior, prior, retry,
                              dict(passed=False, diagnostic_only=False)]), \
                 patch.object(monitor, "transition") as pair, self.assertRaises(ValueError):
                monitor.observe(self.one, self.two, directory, self.home, after_loss=self.prior)
            pair.assert_not_called()
            self.assertEqual((directory / "checkpoint.json").exists(), i == 2)
            self.assertFalse((directory / "soak.json").exists())
        with self.assertRaises(ValueError):
            monitor.observe(self.one, self.two, self.out, self.home, after_loss=self.one)

    def test_timeline_disappears_after_probe(self):
        self.first.write_text('{"sample":1}\n{"probes":10')
        def disappear(_):
            if not self.first.exists():
                self.fail("observer kept waiting after a collector timeline disappeared")
            self.first.unlink()
        with patch.object(monitor.time, "sleep", side_effect=disappear), \
             self.assertRaisesRegex(ValueError, "disappeared"):
            monitor.wait_for(self.one, time.time() + 172800)

    def test_partial_probe_does_not_keep_collector_alive(self):
        self.first.write_text('{"sample":1}\n{"probes":10')
        elapsed = 0
        def touch(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLessEqual(elapsed, 360)
            with self.first.open("a") as file:
                file.write(" ")
        with patch.object(monitor.time, "sleep", side_effect=touch), \
             patch.object(monitor.time, "monotonic", side_effect=lambda: elapsed), \
             self.assertRaisesRegex(ValueError, "stopped advancing"):
            monitor.wait_for(self.one, time.time() + 172800)
        self.assertGreaterEqual(elapsed, 330)

    def test_cli_rejects_existing_output_without_disclosing_path(self):
        self.out.mkdir()
        result = subprocess.run([sys.executable, monitor.__file__, self.one, self.two, self.out],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Observer stopped: FileExistsError", result.stderr)
        self.assertNotIn(str(self.home), result.stderr)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_week_loss_after_handoff(self):
        self.first.write_text('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
        self.capture(self.two)
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n'
                               '{"probes":2762,"results":{"p":false,"m":true,"s1232":false,"w8":true}}\n')
        snapshot = dict(start=self.start, health_issues=[])
        qualified = dict(start=self.start, passed=True, diagnostic_only=False)
        interim = dict(soak=qualified, endurance=dict(start=self.start), diagnostic_only=True, passed=False)
        with patch.object(monitor, "report", side_effect=[snapshot, qualified]), \
             patch.object(monitor, "transition", return_value=interim) as replay, \
             self.assertRaisesRegex(ValueError, "round 2762: P4 to MP10 failed, wired S3 1232 bytes failed"):
            monitor.observe(self.one, self.two, self.out, self.home)
        replay.assert_called_once()
        self.assertEqual({p.name for p in self.out.iterdir()}, {"checkpoint.json", "soak.json", "handoff.json"})

    def test_probe_failure_after_checkpoint(self):
        # The diagnostic checkpoint covers only closed sample intervals.
        # A new failure can otherwise sit unseen for the entire week.
        self.first.write_text('{"sample":1}\n{"probes":10,"results":{"m":true,"p":true,"w8":false')
        def finish(_):
            self.assertEqual(pause.call_count, 1)
            with self.first.open("a") as file:
                file.write(',"s1232":true}}\n')
        with patch.object(monitor, "report", return_value=dict(start=self.start, health_issues=[])), \
             patch.object(monitor.time, "sleep", side_effect=finish) as pause, \
             self.assertRaisesRegex(ValueError, "round 10: wired Waveshare 8 bytes failed"):
            monitor.observe(self.one, self.two, self.out, self.home)
        self.assertTrue((self.out / "checkpoint.json").exists())
        self.assertFalse((self.out / "soak.json").exists())
        self.assertFalse((self.out / "final.json").exists())

    def test_probe_results_match_round_on_both_stages(self):
        even = dict(m=True, p=True, s1232=True, w8=True)
        odd = dict(m=True, p=True, s8=True, w1232=True)
        bad = [dict(probes=i, results=even) for i in (True, False, -2, 10.0, "10", 11)]
        bad += [dict(probes=10, results=results) for results in (
            None, [], dict(m=True), odd, dict(even, p=1), dict(even, s8=True))]
        bad += [dict(results=even), dict(probes=10)]
        self.capture(self.two)
        for path in (self.first, self.second):
            def scan(*events, prior_loss=None):
                path.write_text('{"sample":1}\n' + "".join(json.dumps(row) + "\n" for row in events)
                                + '{"utc":"2099-01-03T00:06:00Z","completed":true}\n')
                monitor.wait_for(path.parent, monitor.datetime.fromisoformat(self.start).timestamp() + 604800,
                                 prior_loss=prior_loss)
            scan(dict(probes=10, results=even), dict(probes=11, results=odd))
            for event in bad:
                with self.subTest(stage=path.parent.name, event=event), self.assertRaisesRegex(ValueError, "probe"):
                    scan(event)
            for value in (True, 0):
                with self.subTest(prior=value), self.assertRaisesRegex(ValueError, "probe"):
                    scan(dict(probes=10, results=dict(even, p=value)), prior_loss=(10, "p"))
            scan(dict(probes=10, results=dict(even, p=False)), prior_loss=(10, "p"))

    def test_only_confirmed_mesh_loss_can_be_ignored(self):
        prior = self.failed_run()
        event = dict(probes=981, results=dict(m=False, p=True, s8=True, w1232=True))
        rows = self.footer.read_text().splitlines()
        rows[0] = json.dumps(event)
        self.footer.write_text("\n".join(rows) + "\n")
        with patch.object(monitor, "report", return_value=prior):
            self.out.mkdir()
            monitor.wait_for_retry(self.prior, self.one, self.out, self.home)
            for i, other in enumerate((event, dict(event, probes=982),
                                       dict(event, results=dict(event["results"], p=False)),
                                       dict(event, results=dict(event["results"], w1232=False)))):
                rows[1] = json.dumps(other)
                self.footer.write_text("\n".join(rows) + "\n")
                target = self.home / f"retry{i}"
                target.mkdir()
                with self.subTest(i=i), self.assertRaisesRegex(ValueError, "probe"):
                    monitor.wait_for_retry(self.prior, self.one, target, self.home)
                self.assertFalse((target / "prior-failed.json").exists())

    def test_timeline_replaced_between_reads(self):
        self.first.write_text('{"sample":0}\n')
        def replace(_):
            alternate = self.home / "alternate"
            alternate.write_text('{"sample":0}\n{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
            alternate.replace(self.first)
        with patch.object(monitor.time, "sleep", side_effect=replace), self.assertRaisesRegex(ValueError, "replaced"):
            monitor.wait_for(self.one, time.time() + 30)

    def test_require_boot_ids_at_each_checkpoint(self):
        self.first.write_text('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
        self.capture(self.two)
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n'
                               '{"utc":"2099-01-10T00:00:03Z","completed":true}\n')
        snapshot = dict(start=self.start, health_issues=[])
        qualified = dict(start=self.start, passed=True, diagnostic_only=False)
        interim = dict(soak=qualified, endurance=dict(start="2099-01-03T00:00:08+00:00"),
                       passed=False, diagnostic_only=True)
        coverage = dict(s3=True, waveshare=True, mp10=True, p4=True)
        final = dict(interim, passed=True, diagnostic_only=False, boot_id_coverage=coverage)
        stages = ["checkpoint", "soak", "handoff", "final"]
        good = [dict(stage, boot_id_coverage=coverage) for stage in (snapshot, qualified, interim, final)]
        calls = [call(self.one, self.home, "soak", followup=follow, btmf=True, progress=progress)
                 for follow in (None, self.two) for progress in (True, False)]
        for stop in range(5):
            out = self.home / f"strict-{stop}"
            results = good.copy()
            if stop < 4:
                results[stop] = dict(good[stop], boot_id_coverage=dict(coverage, s3=False))
            with self.subTest(stop=stop), patch.object(monitor, "inspect", side_effect=results) as strict, \
                 patch.object(monitor, "diagnostic", side_effect=lambda folder, fn: fn()), \
                 patch.object(monitor, "wait_for") as wait:
                if stop == 4:
                    monitor.observe(self.one, self.two, out, self.home, btmf=True, require_boot_ids=True)
                else:
                    with self.assertRaisesRegex(ValueError, "incomplete host boot ID"):
                        monitor.observe(self.one, self.two, out, self.home, btmf=True, require_boot_ids=True)
                self.assertEqual(strict.call_args_list, calls[:stop+1])
                self.assertEqual(wait.call_count, min(stop, 3))
                for i, stage in enumerate(stages):
                    path = out / f"{stage}.json"
                    self.assertEqual(path.exists(), i < stop)
                    if i < stop:
                        self.assertEqual(json.loads(path.read_text()), good[i])

    def test_paired_identity(self):
        self.first.write_text('{"utc":"2099-01-03T00:00:03Z","completed":true}\n')
        self.capture(self.two)
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n'
                               '{"utc":"2099-01-08T00:00:03Z","completed":true}\n')
        snapshot = dict(start=self.start, health_issues=[])
        qualified = dict(start=self.start, passed=True, diagnostic_only=False)
        early = dict(soak=qualified, endurance=dict(start=self.start))
        final = dict(early, passed=True, diagnostic_only=False)
        for i, stages in enumerate(([dict(early, soak={})], [early, dict(final, soak={})],
                                    [early, dict(final, endurance=dict(start="changed"))])):
            out = self.home / str(i)
            with patch.object(monitor, "report", side_effect=[snapshot, qualified]), \
                 patch.object(monitor, "transition", side_effect=stages), self.assertRaisesRegex(ValueError, "changed"):
                monitor.observe(self.one, self.two, out, self.home)
            self.assertFalse((out / "final.json").exists())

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
        self.capture(self.two)
        self.second.write_text('{"utc":"2099-01-03T00:05:09Z","sample":1}\n')
        with patch.object(monitor.time, "sleep"), patch.object(monitor, "report", side_effect=[dict(start=self.start, health_issues=[]),
                dict(start=self.start, passed=True, diagnostic_only=False)]), \
             patch.object(monitor, "transition", side_effect=ValueError("gap")), self.assertRaises(ValueError):
            monitor.observe(self.one, self.two, self.out, self.home)
        self.assertFalse((self.out / "handoff.json").exists())
        self.assertFalse((self.out / "final.json").exists())


if __name__ == "__main__":
    unittest.main()
