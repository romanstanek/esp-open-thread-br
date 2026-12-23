"""Two simultaneous wired probe streams and a separate full-size test."""
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

fixture = run_path(str(Path(__file__).with_name("leader_trial.py")))
HOST, OLD, LOCAL, A, B, BASE, MS, S, echo, pcap = (
    fixture[k] for k in ("HOST", "PEER", "LOCAL", "A", "B", "BASE", "MS", "S", "echo", "pcap"))
from renumber_wire import analyze

MACS = [mac.hex(":") for mac in (LOCAL, A, B)]
RA, RB, NEW, FRESH = map(IPv6Address, ("fe80::a", "fe80::b", "fd03::1", "fd04::2"))


def samples(old):
    return [dict(sample=i, at=BASE // S + i, interface="en0",
                 prefix="fd01:abcd::/64" if old else "fd03::/64",
                 gateways=([str(RA)] if i < 5 else []) if old else ([str(RB)] if i >= 3 else []))
            for i in range(11)]


def trial(fresh=FRESH):
    frames = {}
    for seq in range(8):
        for reply in (0, 1):
            if seq == 2 and reply:
                continue
            delay = 1200 if seq == 4 else 30
            frames["old", seq, reply] = (BASE + seq*S + (100+reply*delay)*MS,
                                        echo(seq, reply, gateway=A, data=bytes(8)))
    for size in (8, 1232):
        for seq in range(5):
            for reply in (0, 1):
                frames[size, seq, reply] = (BASE + (3+seq)*S + (200+reply*60+int(size == 1232)*20)*MS,
                    echo(seq, reply, gateway=B, ident=size, data=bytes(size), peer=NEW,
                         host=fresh if size == 1232 else HOST))
    return frames


def check(frames):
    return analyze(BytesIO(pcap(frames)), samples(True), samples(False), OLD, NEW, MACS, [RA, RB])


class Renumber(unittest.TestCase):
    def test_overlap_and_stale_control(self):
        report = check(trial())
        self.assertEqual(report["old_baseline_replies"], 2)
        self.assertEqual(report["source_addresses"], 2)
        self.assertEqual(report["source_prefixes"], 2)
        self.assertEqual(report["new_only_round_trips_via_b"], {"8": 3, "1232": 3})
        self.assertEqual(report["new_round_trips_via_b"], {"8": 5, "1232": 5})
        self.assertEqual(report["old_replies_crossing_removal"], 1)
        self.assertEqual(report["old_requests_after_removal"], 3)
        self.assertEqual(report["old_round_trips_after_removal"], 3)
        self.assertEqual(report["new_first_send_minus_presence_ns"], 200*MS)
        self.assertEqual(report["new_first_reply_minus_send_ns"], 60*MS)
        old, small, large = report["streams"]
        self.assertEqual(old["unanswered"], [2])
        self.assertEqual(old["late"], [4])
        self.assertEqual(old["longest_reply_gap_ns"], 2*S)
        self.assertEqual(old["paths"], {"AA": 7, "A-": 1})
        self.assertEqual(small["source"], old["source"])
        self.assertNotEqual(small["source"], large["source"])

    def test_same_source_prefix_and_sample_tie(self):
        frames = trial(IPv6Address(int(HOST)+1))
        frames[8, 2, 0] = BASE + 5*S, frames[8, 2, 0][1]
        report = check(frames)
        self.assertEqual(report["source_addresses"], 2)
        self.assertEqual(report["source_prefixes"], 1)
        self.assertEqual(report["new_round_trips_via_b"], {"8": 4, "1232": 5})
        self.assertEqual(report["new_only_round_trips_via_b"], {"8": 2, "1232": 3})

    def test_new_timing_excludes_unrelated_traffic(self):
        frames = trial()
        for reply in (0, 1):
            frames["early", reply] = (BASE - 10*S + reply*MS,
                echo(0, reply, gateway=B, ident=33, data=bytes(8), peer=NEW))
        r = check(frames)
        self.assertEqual(r["new_first_send_minus_presence_ns"], 200*MS)
        self.assertEqual(r["new_first_reply_minus_send_ns"], 60*MS)
        for key in list(frames):
            if key[0] in (8, 1232) and key[2]:
                del frames[key]
        frames[8, 4, 1] = BASE + 11*S, trial()[8, 4, 1][1]
        self.assertIsNone(check(frames)["new_first_reply_minus_send_ns"])

    def test_missing_or_asymmetric(self):
        frames = trial()
        del frames[8, 0, 1]
        frames[1232, 1, 1] = (frames[1232, 1, 1][0], echo(1, True, gateway=A, ident=1232,
                                                            data=bytes(1232), peer=NEW, host=FRESH))
        r = check(frames)
        self.assertEqual(r["new_round_trips_via_b"], {"8": 4, "1232": 4})
        self.assertEqual(r["new_first_reply_minus_send_ns"], 80*MS)
        self.assertEqual(r["streams"][2]["paths"]["BA"], 1)

    def test_route_context(self):
        new = samples(False)
        new[4]["gateways"] = [str(RA)]
        r = analyze(BytesIO(pcap(trial())), samples(True), new, OLD, NEW, MACS, [RA, RB])
        self.assertEqual(r["new_round_trips_via_b"], {"8": 3, "1232": 3})
        frames = trial()
        frames["old", 7, 1] = BASE + 11*S, frames["old", 7, 1][1]
        r = check(frames)
        self.assertEqual(r["old_replies_after_sampling"], 1)
        self.assertEqual(r["old_round_trips_after_removal"], 2)
        frames["old", 5, 0] = BASE + 5*S, frames["old", 5, 0][1]
        with self.assertRaises(ValueError):
            check(frames)
        for row in new:
            row["at"] += 60
        old = samples(True)
        for row in old:
            row["at"] += 60
        with self.assertRaises(ValueError):
            analyze(BytesIO(pcap(trial())), old, new, OLD, NEW, MACS, [RA, RB])

    def test_rejections(self):
        for change in ("checksum", "gap", "duplicate", "payload", "sequence", "mac", "vlan", "tie"):
            frames = trial()
            t, raw = frames[8, 2, 1]
            if change == "gap":
                del frames[8, 2, 0]
                del frames[8, 2, 1]
            elif change == "duplicate":
                frames["extra"] = t, raw
            elif change == "checksum":
                frames[8, 2, 1] = t, raw[:-1] + b"x"
            elif change == "mac":
                frames[8, 2, 1] = t, raw[:6] + bytes(6) + raw[12:]
            elif change == "vlan":
                frames[8, 2, 1] = t, raw[:12] + bytes.fromhex("81000001") + raw[12:]
            elif change == "tie":
                frames[8, 2, 1] = frames[8, 2, 0][0], raw
            else:
                frames[8, 2, 1] = t, echo(2, True, gateway=B, ident=8, peer=NEW,
                                           data=b"x"*8 if change == "payload" else bytes(8),
                                           seq=3 if change == "sequence" else 2)
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(frames)

    def test_private_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path/"tap").write_bytes(pcap(trial()))
            for side in ("old", "new"):
                (path/side).write_text("".join(json.dumps(row)+"\n" for row in samples(side == "old")))
            args = [sys.executable, str(fixture["TOOLS"]/"renumber_wire.py"), "tap", "old", "new",
                    str(OLD), str(NEW), "--macs", *MACS, "--routers", str(RA), str(RB)]
            for last, code in ((str(RB), 0), ("fe80::c", 2), ("PRIVATE", 2)):
                p = subprocess.run(args[:-1]+[last], text=True, cwd=path, capture_output=True)
                self.assertEqual(p.returncode, code, p.stderr)
                for item in (str(OLD), str(NEW), str(RA), *MACS, "PRIVATE", "Traceback"):
                    self.assertNotIn(item, p.stdout+p.stderr)
            samples_text = (path/"old").read_text()
            for bad in ('null', '{"at":"PRIVATE",' + samples_text[1:]):
                (path/"old").write_text(bad)
                p = subprocess.run(args, text=True, cwd=path, capture_output=True)
                self.assertEqual(p.returncode, 2)
                self.assertNotIn("PRIVATE", p.stderr)
                self.assertNotIn("Traceback", p.stderr)


if __name__ == "__main__":
    unittest.main()
