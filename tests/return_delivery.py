"""Synthetic host logs and independent Ethernet observations of automatic return."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from runpy import run_path
import json
import subprocess
import sys
import tempfile
import unittest

trial = run_path(str(Path(__file__).with_name("renumber_return.py")))
host = run_path(str(Path(__file__).with_name("handoff_preflight.py")))
from return_delivery import analyze

A, B, RA, RB, MACS, NEW, BASE, S = (trial[k] for k in
    ("A", "B", "RA", "RB", "MACS", "NEW", "BASE", "S"))
PEER = NEW.network_address + 2
HOST = trial["HOST"]
HOST_IP = IPv6Address(host["HOST"])
TOOL = trial["cut"]["wire"]["TOOLS"] / "return_delivery.py"
STREAMS = ((8, 5.25, 34, 40), (1232, 33.5, 5, 80))


def fixture(*, lost=None, streams=STREAMS, switch=True):
    old, new = [trial["cut"]["samples"](network, 41) for network in (trial["OLD"], NEW)]
    for i, (left, right) in enumerate(zip(old, new)):
        left["gateways"] = []
        # Both routes at 24 s bracket the last B and first A requests.
        right["gateways"] = [str(RB)] if not switch or i <= 24 else []
        if switch and i >= 24:
            right["gateways"].append(str(RA))
    lan = trial["frames"]()
    lan["after"] = 42*S, trial["echo"](42, True, gateway=B)
    packets, logs = {}, []
    for size, start, count, ms in streams:
        delays = []
        for seq in range(count):
            sent = int((start + seq)*S)
            missing = lost == (size, seq)
            delays.append(None if missing else ms)
            for reply in (False, True):
                if reply and missing:
                    continue
                # Replies still use B after the outbound path changes to A.
                gateway = A if switch and sent > 24*S and not reply else B
                raw = trial["echo"](seq, reply, gateway=gateway, ident=size, peer=PEER,
                                    host=HOST_IP, data=bytes(size), hops=254 if reply else 64)
                packets[size, seq, reply] = sent + int(reply)*ms*10**6, raw
                if reply:
                    lan[size, seq] = packets[size, seq, reply]
        # capture() uses noon as the origin. Apple timestamps omit the date.
        offset = BASE % 86400 - 43200 + start
        logs.append(host["capture"](size, offset, delays).replace(host["PEER"], str(PEER)))
    return lan, packets, old, new, trial["marks"](), *logs


def check(lan, tap, old, new, events, ping, final):
    return analyze(BytesIO(trial["capture"](lan)), BytesIO(trial["capture"](tap)),
                   old, new, events, MACS, (RA, RB), HOST, PEER, ping, final, "UTC")


class Delivery(unittest.TestCase):
    def test_stable_and_asymmetric_paths(self):
        for switch in (False, True):
            with self.subTest(switch=switch):
                result = check(*fixture(switch=switch))
                self.assertIs(result["passed"], True)
                self.assertEqual(result["continuous"]["paths"], {"BB": 19, "AB": 15} if switch else {"BB": 34})
                self.assertEqual(result["full"]["paths"], {"AB" if switch else "BB": 5})

    def test_repeated_reversals_with_no_loss(self):
        for reply in (False, True):
            case = fixture(switch=False)
            # Make both next hops valid. B -> A -> B is a single reversal.
            for row in case[3][24:]:
                row["gateways"].append(str(RA))
            for seq in (19, 21):
                key = (8, seq, reply)
                stamp, raw = case[1][key]
                changed = raw[:6] + A + raw[12:] if reply else A + raw[6:]
                case[1][key] = stamp, changed
                if reply:
                    case[0][8, seq] = stamp, changed
                report = check(*case)
                self.assertEqual(report["passed"], seq == 19)
                detail = report["continuous"]
                self.assertEqual(detail["repeated_reversal"], seq == 21)
                self.assertEqual(detail["replies"], 34)
                self.assertFalse(detail["unsupported_requests"])
                switches = detail["reply_changes" if reply else "outbound_changes"]
                self.assertEqual([r["seq"] for r in switches], list(range(19, seq+2)))
                self.assertEqual(switches[0]["offset_ns"], 14*S + (290 if reply else 250)*10**6)
                self.assertEqual(detail["first_post_window_reply_ns"], 2*S + 290*10**6)

    def test_ambiguous_route_or_cadence(self):
        for stamp in (13*S, 13*S + 400_000_000):
            case = fixture(lost=(8, 8))
            key = (8, 8, False)
            case[1][key] = stamp, case[1][key][1]
            with self.assertRaises(ValueError):
                check(*case)
        case = fixture()
        for side in case[2:4]:
            side[14]["at"] = BASE + 14.25
        with self.assertRaises(ValueError):
            check(*case)

    def test_matched_losses(self):
        for lost in ((8, 10), (1232, 2)):
            with self.subTest(lost=lost):
                result = check(*fixture(lost=lost))
                self.assertIs(result["passed"], False)
                self.assertEqual(result["continuous" if lost[0] == 8 else "full"]["unanswered"], [lost[1]])

    def test_gateway_needs_both_samples(self):
        for remaining in (RA, RB):
            case = fixture()
            case[3][24]["gateways"] = [str(remaining)]
            with self.subTest(remaining=remaining):
                result = check(*case)
                self.assertIs(result["passed"], False)
                self.assertEqual(result["continuous"]["unsupported_requests"], [18 if remaining == RA else 19])
        case = fixture()
        # A valid request to a different known router is a path mismatch.
        tap = case[1]
        key = (1232, 3, False)
        stamp, raw = tap[key]
        tap[key] = stamp, B + raw[6:]
        self.assertIs(check(*case)["passed"], False)

    def test_stale_old_route_fails_with_complete_echoes(self):
        case = fixture()
        case[2][26]["gateways"] = [str(RA)]
        self.assertIs(check(*case)["passed"], False)

    def test_unknown_mac_or_corrupt_echo(self):
        for key, offset in (((8, 9, False), 0), ((1232, 3, True), 6),
                            ((8, 5, False), 6), ((1232, 4, True), -1)):
            case = fixture()
            stamp, raw = case[1][key]
            changed = bytearray(raw)
            changed[offset] ^= 0x40
            case[1][key] = stamp, bytes(changed)
            with self.subTest(key=key, offset=offset), self.assertRaises(ValueError):
                check(*case)

    def test_host_and_tap_disagreement(self):
        for index, replacement in ((5, fixture()[5].replace("hlim=254", "hlim=253", 1)),
                                   (5, fixture(lost=(8, 10))[5]),
                                   (6, fixture(lost=(1232, 2))[6]),
                                   (5, fixture()[5].replace(str(PEER), str(PEER + 1))),
                                   (6, fixture()[6].replace(host["HOST"], "fd01::9"))):
            case = list(fixture())
            case[index] = replacement
            with self.subTest(log=index), self.assertRaises(ValueError):
                check(*case)
        for key, delay in (((8, 11, True), 50), ((1232, 1, True), 200)):
            case = fixture()
            stamp, raw = case[1][key]
            case[1][key] = stamp + delay*10**6, raw
            case[0][key[:2]] = case[1][key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                check(*case)

    def test_lan_reply_binding(self):
        for key in ((8, 7), (1232, 1)):
            case = fixture()
            stamp, raw = case[0].pop(key)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check(*case)
            case[0][key] = stamp + 150*10**6, raw
            with self.subTest(late=key), self.assertRaises(ValueError):
                check(*case)
            case[0][key] = stamp, raw[:6] + A + raw[12:]
            with self.subTest(changed=key), self.assertRaises(ValueError):
                check(*case)
            case[0][key] = stamp + 100*10**6, raw
            self.assertIs(check(*case)["passed"], True)

    def test_incomplete_windows_or_wrong_count(self):
        small, large = STREAMS
        for streams in (((8, 8.25, 31, 40), large), ((8, 5.25, 30, 40), large),
                        (small, (1232, 32.5, 5, 80)), (small, (1232, 33.5, 4, 80)),
                        (small, (1232, 37.5, 5, 80))):
            with self.subTest(streams=streams), self.assertRaises(ValueError):
                check(*fixture(streams=streams))

    def test_cli_status_and_privacy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lan, tap, old, new, events, ping, final = [root / name for name in
                ("lan.pcap", "tap.pcap", "old", "new", "events", "ping", "final")]
            cmd = [sys.executable, str(TOOL), lan, tap, old, new, events, str(PEER), ping, final,
                   "--macs", *MACS, "--routers", str(RA), str(RB), "--host-mac", HOST, "--zone", "UTC"]
            for code in (0, 1, 2):
                left, right, a, b, marks, continuous, full = fixture(lost=(8, 10) if code else None)
                lan.write_bytes(trial["capture"](left))
                tap.write_bytes(trial["capture"](right))
                for path, records in ((old, a), (new, b)):
                    path.write_text("".join(json.dumps(row) + "\n" for row in records))
                events.write_text(marks)
                ping.write_text(continuous if code != 2 else fixture()[5])
                final.write_text(full)
                result = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
                for token in (*MACS, HOST, str(RA), str(RB), str(PEER), host["HOST"], folder, "Traceback"):
                    self.assertNotIn(token, result.stdout + result.stderr)
                if code == 2:
                    self.assertFalse(result.stdout)
                else:
                    self.assertIs(json.loads(result.stdout)["passed"], code == 0)


if __name__ == "__main__":
    unittest.main()
