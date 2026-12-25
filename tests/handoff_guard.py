"""Synthetic in-progress macOS ping6 and survivor snapshots."""
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_guard import guard, initial_guard
from handoff_preflight import scan

capture = runpy.run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]
PEER = "fd02::2"


def stream(delays=None, start=0):
    ping = capture(8, start, delays or [40]*22)
    return ping.split("\n\n")[0] + "\n"


def polls():
    return [(i+.2, "m" if i < 10 else "p", 50+max(i-10, 0), 60+max(i-9, 0), 3)
            for i in range(22)]


class Guard(unittest.TestCase):
    def test_primary_route_reverts_before_stop(self):
        fixture = runpy.run_path(str(Path(__file__).with_name("handoff_trial.py")))
        # Both echo trains succeed through P4. A single lookup selects MP10
        # again, either while probing the other peer or at the final readback.
        for second, reason in ((16, "unexpected gateway change"), (22, "unsafe staged withdrawal")):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as tmp:
                lab = fixture["Lab"]("staged", False)
                selected = lab.gateway
                reverted = []

                def gateway(target):
                    route = selected(target)
                    if (lab.start is not None and target == "fd22::1" and not reverted
                            and int(lab.t - lab.start) == second):
                        self.assertEqual(route, "p")
                        reverted.append(target)
                        return "m"
                    return route

                lab.gateway = gateway
                root = Path(tmp) / "session"
                with self.assertRaisesRegex(ValueError, reason):
                    fixture["run"](root, "staged", alternate=False, exchange=lab.exchange,
                                   host=lab, clock=lab, builds=lab.builds(root.parent), preflight=lambda: True)
                self.assertEqual(reverted, ["fd22::1"])
                self.assertEqual(lab.other_targets, ["fd22::2"])
                self.assertFalse(any(cmd == "lab stop" for _, cmd in lab.commands))
                self.assertEqual((root / "withdrawals.txt").read_text(), "")
                for key in ("routeprf", "rioprf"):
                    self.assertIn(("m", f"ot br {key} clear"), lab.commands)
                self.assertFalse(lab.fleet.low)
                self.assertEqual(lab.fleet.enabled, set("mp"))
                self.assertEqual(lab.restorations, ["fd22::1", "fd22::2"])

    def test_two_peers_across_midnight(self):
        start = 43185
        full = scan(capture(1232, start - 3, [40] * 3), 1232, preflight=True)
        rows = []
        for i, (t, gateway, req, rep, denied) in enumerate(polls()):
            extra = min(4, max(0, i - 14))
            rows.append((t, gateway, req + extra, rep + extra, denied))

        def check(offset, delays, target="fd02::3", *, window=None):
            text = capture(8, start + offset, delays).replace(PEER, target)
            guard(rows, stream(start=start), PEER, "p", preflight=full, secondary=(text, target),
                  secondary_window_us=window)

        check(14, [40] * 4)
        # A delayed primary launch can move the secondary send earlier
        # relative to primary seq 0 than to the collector clock.
        check(13.9, [40, 40, 40, 955], window=(14_050_000, 18_000_000))
        with self.assertRaisesRegex(ValueError, "outside process window"):
            check(13.9, [40, 40, 40, 955], window=(14_050_001, 18_000_000))
        # Each send fits its primary slot, yet the secondary train has
        # a two-second gap between the first and second sends.
        stretched = capture(8, start + 14.5, [40]*4).replace(PEER, "fd02::3")
        stretched = stretched.replace("23:59:59.540000", "23:59:58.540000")
        with self.assertRaises(ValueError):
            guard(rows, stream(start=start), PEER, "p", preflight=full, secondary=(stretched, "fd02::3"))
        for offset, delays in ((13, [40] * 4), (15, [40] * 4), (14, [40, 40, 40, 1000]),
                               (14.25, [40, 40, 40, 800]), (14, [40, None, 40, 40])):
            with self.assertRaises(ValueError):
                check(offset, delays)
        with self.assertRaises(ValueError):
            check(14, [40] * 4, PEER)

    def test_initial_event(self):
        initial_guard(stream([40]*8), PEER)
        initial_guard(stream([40]*7), PEER)
        initial_guard(stream([40]*3 + [None] + [40]*5, 43196), PEER)
        good = stream([40]*8)
        for bad in (stream([None]+[40]*8), stream([40]*6+[None, None, 40]),
                    stream([40]*10), good.replace("icmp_seq=7", "icmp_seq=6"),
                    good.replace("from fd02::2", "from fd02::3", 1)):
            with self.assertRaises(ValueError):
                initial_guard(bad, PEER)

    def test_steady_and_midnight(self):
        guard(polls(), stream(), PEER, "p")
        rows = polls()
        rows[8] = (9.1, *rows[8][1:])
        guard(rows, stream([40]*12 + [None] + [40]*12, 43190), "fd02:0::2", "p")
        guard(rows, stream([40]*21 + [999.999]), PEER, "p")
        late = stream([40]*24 + [999.999])
        guard(rows, late, PEER, "p")
        with self.assertRaises(ValueError):
            guard(rows, stream([40]*24 + [1000]), PEER, "p")

    def test_poll_integrity(self):
        for rows in ([], polls()[:-1], polls()+[polls()[-1]], [None]*22):
            with self.assertRaises(ValueError):
                guard(rows, stream(), PEER, "p")
        for i, col, value in ((2, 0, float("nan")), (8, 0, 9.2), (12, 0, 13), (21, 0, 20.9),
                              (2, 1, "p"), (9, 1, "s"), (11, 1, "m"), (21, 1, "m"),
                              (1, 2, 49), (1, 3, 59), (1, 4, 2), (1, 4, 4), (21, 4, 4),
                              (0, 2, -1), (0, 2, True), (21, 3, 2**32), (21, 2, 61.0)):
            rows = polls()
            row = list(rows[i])
            row[col] = value
            rows[i] = tuple(row)
            with self.subTest(i=i, col=col, value=value), self.assertRaises(ValueError):
                guard(rows, stream(), PEER, "p")
        for survivor in ("m", "s", "", "mp", None):
            with self.assertRaises(ValueError):
                guard(polls(), stream(), PEER, survivor)

    def test_four_polls_and_three_exact_intervals(self):
        for switch in (18, 19):
            rows = [(t, "m" if i < switch else "p", *stats) for i, (t, _, *stats) in enumerate(polls())]
            if switch == 18:
                guard(rows, stream(), PEER, "p")
            else:
                with self.assertRaises(ValueError):
                    guard(rows, stream(), PEER, "p")
        for i in range(19, 22):
            for col in (2, 3):
                for delta in (-1, 1):
                    rows = polls()
                    for j in range(i, 22):
                        row = list(rows[j])
                        row[col] += delta
                        rows[j] = tuple(row)
                    with self.subTest(i=i, col=col, delta=delta), self.assertRaises(ValueError):
                        guard(rows, stream(), PEER, "p")

    def test_timely_tail(self):
        for seq in range(18, 22):
            for delay in (None, 1000):
                delays = [40]*22
                delays[seq] = delay
                with self.subTest(seq=seq, delay=delay), self.assertRaises(ValueError):
                    guard(polls(), stream(delays), PEER, "p")

    def test_new_failure_during_route_readback(self):
        # The required tail succeeded, then the route checks ran long enough
        # for the still-running primary ping to report a new failure.
        for seq in (22, 23):
            prefix = stream([40]*seq)
            warning = f"12:00:{seq+1}.000000 Request timeout for seq {seq}\n"
            observed = (seq+1)*1_000_000 + 200_000
            for text in (prefix + warning, stream([40]*seq + [1000]),
                         stream([40]*seq + [None, 40])):
                with self.subTest(seq=seq, last=text.splitlines()[-1]), self.assertRaisesRegex(
                        ValueError, "missing or late guard reply"):
                    guard(polls(), text, PEER, "p", observed_us=observed)
            # No extra wait for an outstanding probe or a successful tail.
            guard(polls(), prefix, PEER, "p", observed_us=seq*1_000_000 + 20_000)
            guard(polls(), stream([40]*seq + [999.999]), PEER, "p", observed_us=observed)

    def test_stream_integrity(self):
        good = stream()
        for bad in ("", good.rstrip(), good + good.splitlines()[-1] + "\n", stream([None]+[40]*21),
                    stream([40]*26), good.replace("fd02::2", "fd02::3", 1),
                    good.replace("fd01::1", "fd02::1"), good.replace("16 bytes", "1240 bytes", 1),
                    good.replace("from fd02::2", "from fd02::3", 1), good.replace("hlim=254", "hlim=0"),
                    good.replace("12:00:21", "12:00:23"), good.replace("12:00:21", "12:00:19"),
                    good + "\n--- fd02::2 ping6 statistics ---\n"):
            with self.assertRaises(ValueError):
                guard(polls(), bad, PEER, "p")

    def test_interim_timeout(self):
        early = stream([40]*8 + [None] + [40]*13)
        early = early.replace("12:00:09.", "12:00:09.000000 Request timeout for seq 8\n12:00:09.")
        guard(polls(), early, PEER, "p")
        with self.assertRaises(ValueError):
            guard(polls(), early.replace("seq 8", "seq 9"), PEER, "p")
        # A delayed earlier reply can legitimately follow an interim timeout.
        delayed = "12:00:09.050000 16 bytes from fd02::2, icmp_seq=8 hlim=253 time=1050.000 ms\n"
        guard(polls(), early.replace("12:00:10.", delayed + "12:00:10."), PEER, "p")


if __name__ == "__main__":
    unittest.main()
