"""Use only validated rounds for failback deadlines and mesh timeout windows."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import sys
import tempfile
import unittest

from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_deadlines import analyze, mesh_context, mesh_windows, paired_windows, windows, wired_context
from soak_fixtures import mesh
from soak_gaps import intervals
import soak_routes


def round_times(n):
    start = datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc)
    return [start + timedelta(seconds=i*30) for i in range(n)]


def wired_round(i, s3, waveshare, *, spacing_us=1_000_000):
    pairs = []
    start = round_times(1)[0] + timedelta(seconds=i * 30)
    for j, (board, rtts) in enumerate((("s3", s3), ("waveshare", waveshare))):
        first = start + timedelta(seconds=5*j)
        sent = [first, first + timedelta(microseconds=spacing_us)]
        received = {n: sent[n] + timedelta(milliseconds=t) for n, t in enumerate(rtts)}
        pairs.append(SimpleNamespace(index=i, board=board, size=1232 if i % 2 == j else 8,
                                     rtts=rtts, notice=rtts[0] >= 1000, sent=sent,
                                     received=received, hops={0: 254, 1: 254}))
    return pairs


class Deadlines(unittest.TestCase):
    def test_gaps(self):
        rounds = [t + timedelta(seconds=9) for t in round_times(261)]
        pairs = []
        for i in range(len(rounds)):
            a, b = wired_round(i, (10, 20), (30, 40))
            if i == 0:
                a.rtts = (1000, 20)
                a.received[0] = b.sent[0] + timedelta(microseconds=2)
            if i == 10:
                a.sent = []
                a.rtts = (None, 20)
                del a.received[0]
            pairs.extend((a, b))
        rows = intervals(pairs, rounds, "soak", {20})
        first, lost = rows["events"]
        # Match every tenth round through 240 inclusive, excluding both losses.
        self.assertEqual(first["controls"], dict(count=22, median_us=3980000,
                                                p95_us=3980000, at_least_as_large=22))
        self.assertEqual(first["gap_us"], -2)
        self.assertTrue(first["truncated_before"])
        self.assertFalse(first["truncated_after"])
        self.assertTrue(lost["wired_loss"])
        self.assertEqual(lost["controls"]["count"], 23)
        self.assertIsNone(intervals(pairs[:2], rounds[:1], "soak", set())["events"][0]["controls"])
        with self.assertRaises(ValueError):
            intervals(pairs[:-1], rounds, "soak", set())

    def test_wired_outstanding(self):
        # The measured send spacing differs from the nominal one-second interval.
        for offset, label in ((-5001, "no"), (-5000, "uncertain"), (0, "uncertain"),
                              (5000, "uncertain"), (5001, "yes")):
            with self.subTest(offset=offset):
                pairs = wired_round(0, (1010, 32), (999.999, 8), spacing_us=1_010_000-offset)
                event, = wired_context(pairs, "soak")
                self.assertEqual(event["outstanding"], label)
                self.assertEqual(event["receipt_gap_us"], 32_000-offset)
                self.assertEqual(event["slow_sequences"], [0])
                self.assertFalse(event["hop_change"])
                self.assertIsNone(event["matched"]["seq0"]["controls"])

    def test_wired_all_events(self):
        pairs = []
        for i in range(7):
            a, b = wired_round(i, (1040, 30), (40, 1000) if i else (1050, 1100))
            a.hops[1] = 253
            pairs.extend((a, b))
        events = wired_context(pairs, "smoke")
        self.assertEqual([(e["round"], e["board"], e["payload"]) for e in events],
                         [(p.index, p.board, p.size) for p in pairs])
        self.assertEqual(events[0]["receipt_gap_us"], -10_000)
        self.assertTrue(events[0]["hop_change"])
        self.assertEqual(events[1]["slow_sequences"], [0, 1])
        self.assertEqual(events[-1]["slow_sequences"], [1])
        self.assertEqual(events[-1]["outstanding"], "no")
        self.assertEqual(events[-1]["matched"]["other0"]["rtt_ms"], 1040)

    def test_wired_matched_controls(self):
        # Only rounds 0 and 30 are clean controls for the phase at 10 and 20.
        rows = {0: ((10, 30), (60, 80)), 10: ((1000, 40), (90, 70)),
                20: ((90, 40), (20, 1200)), 30: ((50, 40), (80, 60))}
        pairs = []
        for i in range(31):
            pairs.extend(wired_round(i, *rows.get(i, ((900, 900), (900, 900)))))
        a, b = wired_context(pairs, "soak")
        self.assertEqual((a["round"], b["round"]), (10, 20))
        self.assertEqual(set(a["matched"]), {"seq0", "seq1", "other0", "other1", "peak_other"})
        self.assertEqual(a["matched"]["seq0"], dict(rtt_ms=1000, controls=dict(
            count=2, median_ms=30, p95_ms=50, at_least_as_large=0)))
        self.assertEqual(a["matched"]["seq1"]["controls"]["at_least_as_large"], 1)
        self.assertEqual(a["matched"]["peak_other"], dict(rtt_ms=90, controls=dict(
            count=2, median_ms=80, p95_ms=80, at_least_as_large=0)))
        self.assertEqual(b["matched"]["seq0"]["controls"]["median_ms"], 70)
        self.assertEqual(b["matched"]["other1"]["controls"]["median_ms"], 35)
        self.assertEqual(b["matched"]["peak_other"]["controls"]["median_ms"], 40)

    def test_inclusive_boundaries(self):
        values = [n + offset for n in (500, 1000, 1500, 2000) for offset in (-0.001, 0, 0.001)]
        self.assertEqual(windows(values)["later_than_ms"], {"500": 10, "1000": 7, "1500": 4, "2000": 1})

    def test_pairs(self):
        summary = paired_windows([(500, 500), (500.001, 1), (1, 1000), (1500, 2000.001)])
        bins = summary["pairs_later_than_ms"]
        self.assertEqual(bins["500"], dict(neither=1, first_only=1, second_only=1, both=1))
        self.assertEqual(bins["1000"], dict(neither=3, first_only=0, second_only=0, both=1))
        self.assertEqual(bins["1500"], dict(neither=3, first_only=0, second_only=1, both=0))
        self.assertEqual(bins["2000"], bins["1500"])

    def test_matched_controls(self):
        start = datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc)
        rounds, pairs = [], []
        for i in range(71):
            end = start + timedelta(seconds=i*30)
            rounds.append(end)
            last = end - timedelta(milliseconds=3000 if i == 10 else 2800 + i)
            # Sequence zero arrives last. Match both timeout notices separately.
            pairs.extend([SimpleNamespace(index=i, notice=i == 40, rtts=(1, i)),
                          SimpleNamespace(index=i, board="waveshare", notice=i == 50,
                                          rtts=(100 if i == 10 else 5, 3),
                                          received={0: last, 1: last - timedelta(milliseconds=400)})])
        losses = [dict(round=i, direction=k) for i, k in ((10, "p"), (20, "m"), (20, "p"))]
        first, second = mesh_windows(losses, pairs, rounds, "soak")
        self.assertEqual(first["window_us"], 3000000)
        self.assertEqual(first["controls"], dict(count=4, min_us=2800000, median_us=2845000,
                         p95_us=2870000, max_us=2870000, at_least_as_large=0, excess_over_median_us=155000))
        self.assertEqual(second["lost"], ["m", "p"])
        self.assertEqual(second["controls"]["at_least_as_large"], 3)
        wired = first["preceding_wired"]
        self.assertEqual(wired["peak"], dict(rtt_ms=100, controls=dict(
            count=4, median_ms=45, p95_ms=70, at_least_as_large=0)))
        self.assertEqual(wired["waveshare_seq0"]["rtt_ms"], 100)
        self.assertEqual(wired["s3_seq1"]["controls"]["at_least_as_large"], 3)
        self.assertEqual(wired["waveshare_seq1"]["controls"]["at_least_as_large"], 4)
        # A short matched control invalidates the comparison even if seq 1 arrived early.
        pairs[1].received[0] = rounds[0] - timedelta(microseconds=2_594_999)
        with self.assertRaisesRegex(ValueError, "round 0 too short"):
            mesh_windows(losses, pairs, rounds, "soak", fixed_waits=True)

    def test_mesh_context(self):
        pairs = [SimpleNamespace(notice=False) for _ in range(102)]
        rtts = [(34, 35)] * 51
        rtts[9:12] = [(47, 37), (36, None), (37, 34)]
        rtts[19] = (47, 36)
        pairs[2*29].notice = True  # Exclude the window centered at 30.
        event = mesh_context(rtts, pairs, "soak", round_times(len(rtts)))[10]["nearby_mesh"]
        self.assertEqual(event["adjacent_peak"], dict(rtt_ms=47, controls=dict(
            count=2, median_ms=41, p95_ms=47, at_least_as_large=1)))
        self.assertEqual(event["current_mp10_to_p4"]["controls"]["at_least_as_large"], 0)
        self.assertNotIn("current_p4_to_mp10", event)
        rtts[9] = (None, 34)
        self.assertEqual(mesh_context(rtts, pairs, "soak", round_times(len(rtts))), {})

    def test_mesh_context_overlap(self):
        pairs = [SimpleNamespace(notice=False) for _ in range(18)]
        rtts = [(34, 35)] * 9
        rtts[4] = (None, None)
        event = mesh_context(rtts, pairs, "smoke", round_times(len(rtts)))[4]["nearby_mesh"]
        self.assertIsNone(event["adjacent_peak"]["controls"])
        self.assertFalse(any(key.startswith("current_") for key in event))

    def test_local_mesh(self):
        # The centers at 10 and 490 are exactly two hours from the event.
        rounds = round_times(501)
        pairs = [SimpleNamespace(notice=False) for _ in range(2*len(rounds))]
        rtts = [(34, 35)] * len(rounds)
        rtts[9] = (50, 35)
        rtts[249:251] = [(47, 37), (36, None)]
        rtts[489] = (46, 35)
        pairs[2*21].notice = True  # Reject the otherwise matching center at 20.
        context = mesh_context(rtts, pairs, "soak", rounds)[250]
        local = context["local_mesh"]
        self.assertEqual(local["window_s"], 7200)
        for side, count, high in (("before", 23, 1), ("after", 24, 0)):
            self.assertFalse(local[side]["truncated"])
            slots = local[side]["slots"]
            self.assertNotIn("current_p4_to_mp10", slots)
            self.assertEqual(slots["adjacent_peak"], dict(rtt_ms=47, controls=dict(
                count=count, median_ms=35, p95_ms=35, at_least_as_large=high)))
        # Shift by one microsecond to rule out index-based membership.
        rounds[10] -= timedelta(microseconds=1)
        rounds[490] += timedelta(microseconds=1)
        shifted = mesh_context(rtts, pairs, "soak", rounds)[250]
        self.assertEqual(context["nearby_mesh"], shifted["nearby_mesh"])
        for side, count in (("before", 22), ("after", 23)):
            stats = shifted["local_mesh"][side]["slots"]["previous_mp10_to_p4"]["controls"]
            self.assertEqual((stats["count"], stats["at_least_as_large"]), (count, 0))

    def test_local_prefix(self):
        rounds = round_times(501)
        pairs = []
        for i, stamp in enumerate(rounds):
            for board in ("s3", "waveshare"):
                pairs.append(SimpleNamespace(index=i, board=board, notice=False, rtts=(1, 2),
                                             received={0: stamp - timedelta(seconds=3)}, size=8))
        result = dict(probes=dict(rounds=len(rounds), mesh_losses=[dict(round=240, direction="p")]))

        def replay(*args, mesh_rtts):
            mesh_rtts.extend([(34, 35)] * len(rounds))
            mesh_rtts[240] = (36, None)
            return result, pairs, rounds

        with patch("soak_deadlines.diagnostic_pairs", replay):
            for limit, truncated in ((242, True), (480, True), (481, False)):
                event, = analyze(None, None, "soak", limit=limit)["mesh_timeout_windows"]
                local = event["local_mesh"]
                self.assertFalse(local["before"]["truncated"])
                self.assertEqual(local["after"]["truncated"], truncated)
                if limit == 242:
                    self.assertIsNone(local["after"]["slots"]["adjacent_peak"]["controls"])
            rounds[0] += timedelta(microseconds=1)
            event, = analyze(None, None, "soak")["mesh_timeout_windows"]
            self.assertTrue(event["local_mesh"]["before"]["truncated"])
            rounds[0] = rounds[1]
            with self.assertRaisesRegex(ValueError, "unordered mesh"):
                analyze(None, None, "soak")

    def test_real_parser(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            timeline, _ = run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
            lines = timeline.read_text().splitlines()
            entry = json.loads(lines[4])
            entry["results"]["p"] = False
            lines[4] = json.dumps(entry)
            timeline.write_text("\n".join(lines) + "\n")
            log = root / "mesh.txt"
            with self.assertRaises(ValueError):
                analyze(root, root, "smoke")
            timeout = ("ot ping fd33::2 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
                       "Packet loss = 100.0%.\nDone\nopen-br> ")
            log.write_text(log.read_text().replace(mesh("fd33::2", 1), timeout))
            self.assertEqual(analyze(root, root, "smoke", limit=1)["mesh_timeout_windows"], [])
            event, = analyze(root, root, "smoke")["mesh_timeout_windows"]
            self.assertEqual(event["window_us"], 2000000)
            self.assertEqual(event["lost"], ["p"])
            self.assertIsNone(event["nearby_mesh"])
            self.assertIsNone(event["local_mesh"])
            self.assertIsNone(event["controls"])
            self.assertIsNone(event["preceding_wired"]["peak"]["controls"])
            lines[2] = lines[2].replace("10Z", "10.595Z")
            lines[4] = lines[4].replace("40Z", "40.594999Z")
            timeline.write_text("\n".join(lines) + "\n")
            self.assertEqual(analyze(root, root, "smoke", fixed_waits=True, limit=1)["rounds"], 1)
            with self.assertRaisesRegex(ValueError, "round 1 too short"):
                analyze(root, root, "smoke", fixed_waits=True)
            lines[4] = lines[4].replace("40.594999Z", "40.595Z")
            timeline.write_text("\n".join(lines) + "\n")
            event, = analyze(root, root, "smoke", fixed_waits=True)["mesh_timeout_windows"]
            self.assertEqual(event["window_us"], 2_595_000)
            original = soak_routes.report

            def changed(*args, **kwargs):
                result = original(*args, **kwargs)
                log.write_text(log.read_text().replace("100.0%", "0.0%"))
                return result

            collected = []
            with patch.object(soak_routes, "report", changed), self.assertRaisesRegex(ValueError, "changed"):
                soak_routes.diagnostic_pairs(root, root, "smoke", False, mesh_rtts=collected)
            self.assertEqual(collected, [])

    def test_prefix(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            run_path(str(Path(__file__).with_name("soak_paths.py")))["smoke"](root)
            summary = analyze(root, root, "smoke", limit=1)
            self.assertTrue(summary["diagnostic_only"])
            self.assertEqual(summary["validated_rounds"], 2)
            self.assertEqual(set(summary["wired"]), {"wired_s3_1232", "wired_waveshare_8"})
            self.assertEqual(sum(row["replies"] for row in summary["wired"].values()), 4)
            with self.assertRaisesRegex(ValueError, "round 0 too short"):
                analyze(root, root, "smoke", fixed_waits=True)
            for limit in (0, 3):
                with self.assertRaises(ValueError):
                    analyze(root, root, "smoke", limit=limit)
            # Corruption outside the requested prefix must still fail replay.
            log = root / "wired.txt"
            log.write_text(log.read_text()[:-30])
            with self.assertRaises(ValueError):
                analyze(root, root, "smoke", limit=1)


if __name__ == "__main__":
    unittest.main()
