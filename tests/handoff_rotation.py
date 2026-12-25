"""Offline rotation schedule, runner transcript and timing checks."""
from itertools import permutations
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_rotation import BOARDS, MODES, review, review_campaign, schedule
from handoff_wire import check_path_traces

capture = runpy.run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]


class Rotation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stem = self.root / "session"
        self.summary = self.root / "runner.txt"
        self.addresses = {c: f"fd02::{i}" for i, c in enumerate("swmp", 2)}
        self.mapping = self.root / "peer.json"
        self.mapping.write_text(json.dumps(self.addresses))

    def build(self, mode="staged", alternate=False, *, slow=False):
        summary = []
        for index, (a, b, peer) in enumerate(schedule(alternate)):
            log = self.root / f"session-{a}{b}.log"
            polls = []
            for i in range(MODES[mode]):
                if i == 8:
                    event = "steer" if mode == "staged" else "withdraw"
                    polls.append(f"8.1 {event} {a}")
                if i == 22 and mode == "staged":
                    polls.append(f"22.1 withdraw {a}")
                n = max(i - 10, 0)
                polls.append(f"{i}.2 {a if i < 10 else b} {n} {n} 0")
            log.write_text("\n".join(polls))
            start = 43195 + 60 * index  # include crossing midnight
            delays = [40] * MODES[mode]
            if slow:
                delays[18] = 1000
            for suffix, size, offset, times in ((".large", 1232, 0, [420]*3), (".ping", 8, 3, delays)):
                text = capture(size, start + offset, times).replace("fd02::2", self.addresses[peer])
                log.with_suffix(suffix).write_text(text)
            summary += [f"{a}->{b} peer {peer} arming", f"{a}{b} final {b} {[text.splitlines()[-2]]!r}"]
        summary += [repr([(board, "router", board in "mp") for board in "swmp"]), "restored True"]
        self.summary.write_text("\n".join(summary))

    def test_schedule(self):
        self.assertCountEqual(schedule(False) + schedule(True), permutations("swmp", 3))
        for alt in (False, True):
            edges = schedule(alt)
            self.assertEqual([a for a, _, _ in edges], [b for _, b, _ in edges[-1:] + edges[:-1]])

    def test_restored_roles_match_health(self):
        all_passes = runpy.run_path(str(Path(__file__).with_name("handoff_trial.py")))["all_passes"]
        all_passes(self.root)
        campaign = self.root / "campaign"
        session = campaign / "immediate-first"
        runner = session / "runner.txt"
        original = runner.read_text()
        # Both altered summaries are individually valid topologies. Neither
        # agrees with the radio snapshots bracketing this pass.
        self.assertIn("('s', 'leader', False)", original)
        no_leader = original.replace("('s', 'leader', False)", "('s', 'router', False)")
        for altered in (no_leader, no_leader.replace("('w', 'router', False)", "('w', 'leader', False)")):
            runner.write_text(altered)
            with self.subTest(summary=altered.splitlines()[-2], campaign=False):
                with self.assertRaisesRegex(ValueError, "restored roles"):
                    review(runner, session / "session", "immediate", peer_map=session / "peers.json")
            with self.subTest(summary=altered.splitlines()[-2], campaign=True):
                with self.assertRaisesRegex(ValueError, "restored roles"):
                    review_campaign(campaign, self.root)

    def test_return_coverage(self):
        all_passes = runpy.run_path(str(Path(__file__).with_name("handoff_trial.py")))["all_passes"]
        live = all_passes(self.root, admissions=BOARDS, returns="mp")
        campaign = self.root / "campaign"
        self.assertEqual(live["return_trials"], 24)
        self.assertEqual(review_campaign(campaign, self.root), live)
        session = campaign / "staged-first"

        def replay(builds=None):
            return review(session / "runner.txt", session / "session", "staged",
                          peer_map=session / "peers.json", builds=builds)

        path = session / "session-mp.return"
        other = session / "session-pw.return"
        self.assertEqual(replay()["return_trials"], 6)
        path.rename(other)
        with self.assertRaisesRegex(ValueError, "return evidence disagrees"):
            replay(self.root)
        other.rename(path)
        other.write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, "return evidence disagrees"):
            replay(self.root)
        other.unlink()
        other.symlink_to(path)
        with self.assertRaisesRegex(ValueError, "linked return evidence"):
            replay()
        other.unlink()
        for suffix in (".peer", ".second", ".drop"):
            path.with_suffix(suffix).unlink()
        with self.assertRaisesRegex(ValueError, "requires full path"):
            replay()

    def test_local_return_evidence(self):
        stem = self.root / "session-mp"
        stem.with_suffix(".ping").write_text(capture(8, 0, [40, None, 40, 40]))
        stem.with_suffix(".admit").write_text(
            "admit_trace=armed\nadmit_trace=end x_id=123 x_payload=8 x=000000000000000c "
            "y_id=0 y_payload=0 y=0000000000000000 elapsed_us=4000000 conflict=0\n")
        peer = ("peer_trace=armed\npeer_trace=end id=123 payload=8 rx=000000000000000f "
                "ok=000000000000000f err=0000000000000000 conflict=0\n")
        stem.with_suffix(".peer").write_text(peer)
        drop = stem.with_suffix(".drop")
        drop.write_text("drop_trace=armed\ndrop_trace=end id=0 payload=0 rejected=0000000000000000 "
                        "first_seq=0 first_us=0 conflict=0\n")
        # Sequence 1 entered elsewhere and was seen but rejected here.
        text = ("return_trace=armed\nreturn_trace=end id=123 payload=8 seen=0000000000000006 "
                "admitted=0000000000000004 accepted=0000000000000004 failed=0000000000000000 "
                "elapsed_us=3040000 conflict=0\n")

        def check(record):
            stem.with_suffix(".return").write_text(record)
            return check_path_traces(stem, 4, False)

        self.assertEqual(len(check(text)), 5)
        for bad in (text.replace("3040000", "3039999"), text.replace("3040000", "4000001"),
                    text.replace("id=123", "id=124"), text.replace("accepted=0000000000000004",
                                                                 "accepted=0000000000000000")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check(bad)
        stem.with_suffix(".peer").write_text(peer.replace("ok=000000000000000f", "ok=000000000000000d"))
        with self.assertRaisesRegex(ValueError, "survivor return"):
            check(text)
        stem.with_suffix(".peer").write_text(peer)
        drop.write_text("drop_trace=armed\ndrop_trace=end id=123 payload=8 rejected=0000000000000002 "
                        "first_seq=1 first_us=50000 conflict=0\n")
        with self.assertRaisesRegex(ValueError, "survivor return"):
            check(text)
        # The drop still fits inside the outer admission window, but
        # cannot be more than 100 ms beyond the nested return window.
        disjoint = text.replace("seen=0000000000000006", "seen=0000000000000004")
        drop.write_text(drop.read_text().replace("first_us=50000", "first_us=3140000"))
        check(disjoint)
        drop.write_text(drop.read_text().replace("first_us=3140000", "first_us=3140001"))
        with self.assertRaisesRegex(ValueError, "return trace window"):
            check(disjoint)

    def test_modes_and_labels(self):
        for mode, length in MODES.items():
            self.build(mode)
            result = review(self.summary, self.stem, mode)
            self.assertEqual(result["totals"]["received"], 12 * length)
            self.assertEqual(result["peer_evidence"], "runner_labels")
            self.assertEqual(result["by_peer"]["p"]["trials"], 0)
            self.assertEqual(len(result["survivor_windows"]), 12)
            self.assertNotIn("fd02", json.dumps(result))
            self.build(mode, True)
            with self.assertRaises(ValueError):
                review(self.summary, self.stem, mode, alternate=True)
            result = review(self.summary, self.stem, mode, alternate=True, peer_map=self.mapping)
            self.assertEqual(result["by_peer"]["p"]["trials"], 6)
            self.assertEqual(result["peer_evidence"], "mapped")

    def test_restoration_capture_and_counters(self):
        self.build()
        old = self.summary.read_text().splitlines()
        old.insert(-2, "transit sw")
        self.summary.write_text("\n".join(old))
        def replay():
            return review(self.summary, self.stem, "staged", peer_map=self.mapping)

        first = self.root / "restored.large"
        second = self.root / "restored-w.large"
        counters = self.root / "restored.jsonl"
        zero = [[0, 0, 0], [0, 0, 0]]
        mid = [[3, 0, 0], [0, 3, 0]]
        end = [[3, 2, 0], [3, 4, 0]]
        rows = [["s", "fd01::/64", "m", zero, "m", mid],
                ["w", "fd01::/64", "p", mid, "p", end]]
        payload = "\n".join(map(json.dumps, rows))
        counters.write_text(payload)
        first.write_text(capture(1232, 43915, [50]*3))
        with self.assertRaises(OSError):
            replay()
        # Leave a full second between trains even with the slowest final
        # S3 reply. Overlap rejection must not mask the per-reply deadline.
        other = capture(1232, 43919, [60]*3).replace("fd02::2", self.addresses["w"])
        second.write_text(other)
        report = replay()
        self.assertEqual(report["restored_transit"]["w"]["replies"], {"m": 2, "p": 1})
        self.assertNotIn("fd01", json.dumps(report))
        for path, peer, start in ((first, "s", 43915), (second, "w", 43919)):
            saved = path.read_text()
            for seq in range(3):
                with self.subTest(peer=peer, seq=seq):
                    delays = [50]*3
                    for rtt in (999.999, 1000):
                        delays[seq] = rtt
                        path.write_text(capture(1232, start, delays).replace("fd02::2", self.addresses[peer]))
                        if rtt < 1000:
                            self.assertEqual(replay()["restored_transit"][peer]["max_ms"], rtt)
                        else:
                            with self.assertRaises(ValueError):
                                replay()
            path.write_text(saved)
        for path, bad in (
            (first, (self.root / "session-mp.large").read_text()),
            (second, other.replace("fd01::1", "fd01::9")),
            (second, other.replace(self.addresses["w"], self.addresses["s"])),
            (second, capture(1232, 43916, [60]*3).replace("fd02::2", self.addresses["w"])),
            (counters, payload.splitlines()[0]),
            (counters, payload.replace('"p"', '"m"', 1)),
            (counters, payload.replace("[0, 0, 0]", "[false, 0, 0]", 1)),
            (counters, payload.replace("[3, 0, 0]", "[3, 0, 1]")),
            (counters, payload.replace("fd01::/64", "fd09::/64")),
            (counters, payload.splitlines()[0] + "\n" + payload.splitlines()[1].replace(
                "[3, 0, 0]", "[4, 0, 0]").replace("[3, 2, 0]", "[4, 2, 0]")),
        ):
            original = path.read_text()
            path.write_text(bad)
            with self.subTest(file=path.name), self.assertRaises(ValueError):
                replay()
            path.write_text(original)

    def test_bad_transcript_or_schedule(self):
        self.build()
        log = self.root / "session-mp.log"
        for file, old, new in (
            (self.summary, "restored True", "restored False"),
            (self.summary, "m->p peer s", "m->p peer w"),
            (self.summary, "mp final p", "mp final m"),
            (self.summary, "36 packets received", "35 packets received"),
            (self.summary, "'p', 'router', True", "'p', 'router', False"),
            (log, "8.1 steer", "7.9 steer"),
            (log, "21.2 p 11 11", "21.2 p 11 10"),
            (log, "35.2 p", "42.2 p"),
            (log, "35.2 p 25 25 0", "35.2 p 25 25 1"),
        ):
            with self.subTest(old=old):
                original = file.read_text()
                self.assertIn(old, original)
                file.write_text(original.replace(old, new, 1))
                with self.assertRaises(ValueError):
                    review(self.summary, self.stem, "staged")
                file.write_text(original)
        self.build(slow=True)
        with self.assertRaisesRegex(ValueError, "guard"):
            review(self.summary, self.stem, "staged")

    def test_guard_freshness_and_leaders(self):
        self.build()
        original = self.summary.read_text()
        self.summary.write_text(original.replace("router", "leader"))
        with self.assertRaisesRegex(ValueError, "restoration"):
            review(self.summary, self.stem, "staged")
        self.summary.write_text(original)
        log = self.root / "session-mp.log"
        content = log.read_text()
        log.write_text(content.replace("21.2 p", "20.9 p"))
        with self.assertRaisesRegex(ValueError, "schedule"):
            review(self.summary, self.stem, "staged")
        log.write_text(content)
        ping = log.with_suffix(".ping")
        delays = [40] * 36
        delays[21] = 900
        text = capture(8, 43198, delays)
        from datetime import datetime, timedelta
        for i in range(21, 36):
            arrival = datetime(2026, 1, 1, 12) + timedelta(seconds=43198 + i, milliseconds=delays[i])
            shifted = arrival + timedelta(milliseconds=400)
            text = text.replace(f"{arrival:%H:%M:%S.%f}", f"{shifted:%H:%M:%S.%f}")
        ping.write_text(text)
        with self.assertRaisesRegex(ValueError, "too late"):
            review(self.summary, self.stem, "staged")

    def test_initial_replies_by_first_event(self):
        for mode, length in MODES.items():
            self.build(mode)
            ping = self.root / "session-mp.ping"

            def delayed(six):
                # Sequence 8 arrives first but cannot substitute for 6 or 7.
                # The first event occurs at 8.1 s across midnight.
                delays = [40]*6 + [six, 1600] + [40]*(length-8)
                lines = capture(8, 43198, delays).splitlines()
                lines[7:10] = lines[9], lines[7], lines[8]
                ping.write_text("\n".join(lines) + "\n")

            delayed(2105)
            review(self.summary, self.stem, mode)
            for delay in (2105.001, 2500):
                delayed(delay)
                with self.subTest(mode=mode, delay=delay), self.assertRaisesRegex(ValueError, "initial replies"):
                    review(self.summary, self.stem, mode)
            # Even seven other replies cannot replace the live clock anchor.
            lines = capture(8, 43198, [8200] + [40]*(length-1)).splitlines()
            lines.insert(9, lines.pop(1))
            ping.write_text("\n".join(lines) + "\n")
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "initial reply"):
                review(self.summary, self.stem, mode)

    def test_initial_old_route_counters(self):
        for mode in MODES:
            self.build(mode)
            path = self.root / "session-mp.log"
            lines = path.read_text().splitlines()
            # Preserve all later deltas. At poll 7 only 8 packets could
            # have been sent, even if the gateway switch is much later.
            for excess in (8, 9):
                rows = lines.copy()
                for i in range(7, len(rows)):
                    row = rows[i].split()
                    if len(row) == 5:
                        row[2] = str(int(row[2]) + excess)
                        rows[i] = " ".join(row)
                path.write_text("\n".join(rows))
                if excess == 8:
                    review(self.summary, self.stem, mode)
                else:
                    with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "more survivor traffic"):
                        review(self.summary, self.stem, mode)

    def test_swapped_capture_order(self):
        self.build()
        # Both directions used the same peer, so addresses alone do not catch this.
        for ext in ("large", "ping"):
            a, b = [self.root / f"session-{pair}.{ext}" for pair in ("pw", "mw")]
            left, right = a.read_bytes(), b.read_bytes()
            a.write_bytes(right)
            b.write_bytes(left)
        with self.assertRaisesRegex(ValueError, "capture order"):
            review(self.summary, self.stem, "staged")


if __name__ == "__main__":
    unittest.main()
