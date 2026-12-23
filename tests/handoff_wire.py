"""Synthetic Ethernet evidence for a scheduled ICMPv6 gateway handoff."""
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

# Use the same Ethernet/ICMPv6 encoding and nanosecond pcap as leader trials.
fixture = run_path(str(Path(__file__).with_name("leader_trial.py")))
HOST, PEER, MACS, A, B, BASE, MS, S, echo, pcap = (
    fixture[k] for k in ("HOST", "PEER", "MACS", "A", "B", "BASE", "MS", "S", "echo", "pcap"))
from handoff_wire import analyze
capture = run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]


def timeline(requests="BBBAAAAA", replies="B-AB-AAA", *, size=8, step=S):
    assert len(requests) == len(replies)
    rows = {}
    for seq, pair in enumerate(zip(requests, replies)):
        data = pack("!II", BASE // S + seq, 0) + bytes(size - 8)
        for reply, path in enumerate(pair):
            if path == "-":
                continue
            raw = echo(seq, reply, gateway={"A": A, "B": B}[path], data=data)
            rows[seq, reply] = BASE + seq * step + reply * 25 * MS, raw
    return rows


def check(rows, count=8, size=8):
    return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, count, size)


class Handoff(unittest.TestCase):
    def test_cli_same_host_loss_two_possible_ingresses(self):
        # Identical host observations can be consistent with two wired paths.
        with tempfile.TemporaryDirectory() as tmp:
            tap, ping = Path(tmp) / "tap.pcap", Path(tmp) / "host.ping"
            rtts = [25] * 24
            rtts[9] = None
            text = capture(8, BASE // S % 86400 - 43200, rtts)
            ping.write_text(text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)))
            cmd = [sys.executable, str(fixture["TOOLS"] / "handoff_wire.py"), str(tap), str(HOST), str(PEER),
                   "--macs", *MACS, "--count", "24", "--ping", str(ping),
                   "--withdraw-ns", str(BASE + 8 * S + 500 * MS)]
            for switch in (9, 10):
                paths = "B" * switch + "A" * (24 - switch)
                tap.write_bytes(pcap(timeline(paths, "B" * 9 + "-" + "A" * 14)))
                result = subprocess.run(cmd, text=True, capture_output=True, check=True)
                self.assertFalse(any(s in result.stdout + result.stderr for s in (str(HOST), str(PEER), *MACS)))
                report = json.loads(result.stdout)
                self.assertEqual(report["missing_old"], [9] if switch == 10 else [])
                self.assertEqual(report["missing_new"], [9] if switch == 9 else [])
                self.assertFalse(report["probes"][9]["sent_before_withdrawal"])
            result = subprocess.run(cmd + ["--zone", "invalid/private-marker"], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private-marker", result.stderr)

    def test_host_comparison(self):
        for size in (8, 1232):
            def host_log(start=0, delay=25, missing=(1, 4)):
                rtts = [None if i in missing else delay for i in range(8)]
                text = capture(size, BASE // S % 86400 - 43200 + start, rtts)
                return text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER))

            def compare(log, zone="UTC"):
                return analyze(BytesIO(pcap(timeline(size=size))), HOST, PEER, MACS, 8, size,
                               ping=log, zone=zone)["host_comparison"]

            self.assertEqual(compare(host_log()), dict(max_arrival_difference_us=0, max_rtt_difference_us=0))
            self.assertEqual(compare(host_log(-8 * 3600), "America/Los_Angeles")["max_arrival_difference_us"], 0)
            self.assertEqual(compare(host_log(.08, 45))["max_arrival_difference_us"], 100000)
            for log in (host_log(missing=(1, 5)), host_log(.101), host_log(delay=46),
                        host_log().replace(str(PEER), "fd02::123"), host_log().replace("25.000/", "26.000/")):
                with self.assertRaises(ValueError):
                    compare(log)

    def test_both_directions_with_reordered_replies(self):
        for size in (8, 1232):
            rows = timeline(size=size)
            # Reply to old ingress probe 2 arrives via new after probe 3's old return.
            rows[2, 1] = BASE + 3200 * MS, rows[2, 1][1]
            report = check(rows, size=size)
            self.assertEqual(report["first_new_request"], 3)
            self.assertEqual(report["missing_old"], [1])
            self.assertEqual(report["missing_new"], [4])
            self.assertEqual(report["paths"], {"old->old": 1, "old->new": 1, "new->old": 1, "new->new": 3})
            self.assertIs(report["sustained"], True)

    def test_no_handoff(self):
        for path, first, key in (("A", 0, "new->new"), ("B", None, "old->old")):
            for count in (1, 8):
                report = check(timeline(path * count, path * count), count)
                self.assertEqual(report["paths"], {key: count})
                self.assertEqual(report["first_new_request"], first)
                self.assertIs(report["sustained"], False)

    def test_withdrawal_between_request_and_reply(self):
        rows = timeline()
        rows[2, 1] = BASE + 3200 * MS, rows[2, 1][1]

        def observed(stamp):
            return analyze(BytesIO(pcap(rows)), HOST, PEER, MACS, 8, 8, withdraw_ns=stamp)

        report = observed(BASE + 2500 * MS)
        self.assertEqual(report["changes"], [3])
        self.assertEqual([p["seq"] for p in report["probes"] if p["sent_before_withdrawal"]], [0, 1, 2])
        self.assertEqual([p["seq"] for p in report["probes"] if p["crossed_withdrawal"]], [2])
        self.assertEqual(report["probes"][2]["rtt_ns"], 1200 * MS)
        self.assertIsNone(report["probes"][1]["rtt_ns"])
        for stamp in (BASE - MS, BASE + 8 * S, BASE + 2 * S, BASE + 3200 * MS):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                observed(stamp)

    def test_reversal_or_insufficient_final_evidence(self):
        for requests, replies in (("BBABAAAA", "BBABAAAA"), ("BBBBBBBA", "BBBBBBBA"),
                                  ("BBBBAAAA", "BBBBAA-A"), ("BBBBAAAA", "BBBBAAAB"),
                                  ("BBBBAAAA", "BBBBAABA"), ("BBBBAAAA", "BBBBAAA-")):
            with self.subTest(requests=requests, replies=replies):
                self.assertIs(check(timeline(requests, replies))["sustained"], False)

    def test_spacing_boundaries(self):
        for step in (900 * MS, 1100 * MS):
            self.assertTrue(check(timeline(step=step))["sustained"])
        for step in (900 * MS - 1, 1100 * MS + 1):
            with self.subTest(step=step), self.assertRaises(ValueError):
                check(timeline(step=step))

    def test_count_size_sequence(self):
        for count, size in ((0, 8), (65537, 8), (7, 8), (9, 8), (8, 1232), (8, 56)):
            with self.subTest(count=count, size=size), self.assertRaises(ValueError):
                check(timeline(), count, size)
        with self.assertRaises(ValueError):
            check(timeline(size=56), size=56)
        for seq in (0, 2, 7):
            rows = timeline()
            del rows[seq, 0]
            with self.subTest(missing=seq), self.assertRaises(ValueError):
                check(rows)
        for seq in (1, 8):
            rows = timeline()
            rows[2, 0] = rows[2, 0][0], echo(2, gateway=B, seq=seq, data=bytes(8))
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                check(rows)

    def test_echo_integrity(self):
        for reply in (0, 1):
            key = (2, reply)
            stamp, raw = timeline()[key]
            rows = timeline()
            rows["duplicate"] = stamp + MS, raw
            with self.assertRaises(ValueError):
                check(rows)
            for changed in (raw[:-1] + bytes([raw[-1] ^ 1]),
                            echo(2, reply, gateway=B, data=bytes(8)),
                            echo(2, reply, gateway=B, data=bytes(1232)),
                            echo(2, reply, gateway=B, data=raw[-8:], ident=42),
                            echo(2, reply, gateway=bytes.fromhex("0200000000ff"), data=raw[-8:])):
                rows = timeline()
                rows[key] = stamp, changed
                with self.subTest(reply=reply, changed=changed[:14]), self.assertRaises(ValueError):
                    check(rows)


if __name__ == "__main__":
    unittest.main()
