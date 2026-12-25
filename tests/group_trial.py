"""Synthetic Ethernet frames, router counters and three OpenThread CLI logs."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from test_mdns_pcap import frame, header, record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import group_trial as trial

GROUP = "ff35:40:fd12:3456:789a:bcde::1234"
ARGS = ["fd31:42::20", "fd31:42::21", GROUP, "1234567890abcdef"]
PACKETS = trial.probes(*ARGS)


def wire(packets=PACKETS, start=0):
    data = header()
    for i, (src, dst, sport, dport, hops, payload) in enumerate(packets):
        raw = frame(payload, src, dst, (sport, dport), hops)
        data += record(b"\x33\x33" + dst.packed[-4:] + raw[6:], sec=1700000000 + start + i * 2)
    return data


def router(n):
    return ("open-br> lab btmf status\nbtmf requested=1 prepared=1 owned=1 subscribed=1 tx=2 rx=3 drops=0\n"
            "open-br> ot bbr state\nPrimary\nDone\nopen-br> ot bbr mgmt mlr listener\n"
            f"{GROUP} 123\nDone\nopen-br> lab group status\n"
            f"group active=1 joined=1 port=49170 queued={10+2*n} sent={8+2*n} dropped=2 "
            f"ethernet=0 errors=0 rejected={4+3*n} pending=0\n")


def receipt(i):
    src, _, port, _, _, data = PACKETS[i]
    return f"> {len(data)} bytes from {src} {port} {data.decode()}\n"


def drain(start, end):
    return "".join(f"> counters mac\nTxDataPoll: {n}\nDone\n" for n in (start, end))


def receiver(i, offset=0):
    def snapshot(n):
        rows = ["child", "-" if i == 2 else "rdn", "ff03::1" + ("\n" + GROUP if i != 3 else ""),
                f"| Local Address | Peer Address |\n| [{GROUP}]:49170    | [::]:0    |",
                f"TxTotal: 54\n   TxDataPoll: {offset + n if i == 2 else 0}"]
        return "".join(f"> {cmd}\n{row}\nDone\n" for cmd, row in zip(
            ["state", "mode", "ipmaddr", "netstat", "counters mac"], rows))
    bracket = f"> extaddr\n{i:016x}\nDone\n"
    return snapshot(2) + bracket + (receipt(0) + receipt(5) if i != 3 else "") + bracket + snapshot(9)


class Trial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "wired.pcap").write_bytes(wire())
        (self.root / "router.log").write_text(router(0) + router(1))
        for i, name in enumerate(("awake", "sleepy", "control"), 1):
            (self.root / f"{name}.log").write_text(receiver(i))

    def test_replay(self):
        self.assertEqual(trial.replay(self.root, PACKETS),
                         dict(wired_packets=6, router_sent=2, router_rejected=3, awake=2, sleepy=2, control=0))
        (self.root / "trial.json").write_text(json.dumps(dict(zip(("host", "other", "group", "run"), ARGS))))
        with patch.object(sys, "argv", ["group_trial.py", "check", str(self.root)]), patch("builtins.print") as out:
            trial.main()
            self.assertEqual(json.loads(out.call_args.args[0])["sleepy"], 2)

    def test_paired(self):
        second = self.root / "second"
        second.mkdir()
        keys = ("host", "other", "group", "run")

        def populate(directory, marker, primary, start):
            args = [*ARGS[:3], marker]
            (directory / "trial.json").write_text(json.dumps(dict(zip(keys, args))))
            (directory / "wired.pcap").write_bytes(wire(trial.probes(*args), start))
            ext = f"open-br> ot extaddr\n{primary:016x}\nDone\n"
            (directory / "router.log").write_text(ext + router(0) + router(1) + ext)
            for i, name in enumerate(("awake", "sleepy", "control"), 1):
                (directory / f"{name}.log").write_text(receiver(i, start).replace(ARGS[3], marker))

        populate(self.root, ARGS[3], 4, 0)
        for marker, primary, start in ((ARGS[3], 5, 20), ("a"*16, 4, 20), ("a"*16, 2, 20), ("a"*16, 5, 0)):
            populate(second, marker, primary, start)
            with self.assertRaises(ValueError):
                trial.compare(self.root, second)
        populate(second, "a"*16, 5, 20)
        result = trial.compare(self.root, second)
        self.assertTrue(result["primary_changed"])
        self.assertEqual(result["marker_gap_ns"], 10_000_000_000)
        self.assertEqual(result["before"], trial.replay(self.root, PACKETS))
        self.assertEqual(result["before"], result["after"])
        for name, old, new, count in (("router.log", b"0000000000000005", b"0000000000000006", 1),
                                      ("awake.log", b"0000000000000001", b"0000000000000006", 2),
                                      ("wired.pcap", bytes.fromhex("020000000001"), bytes.fromhex("020000000002"), 6),
                                      ("trial.json", b"{", b'{"run":"1111111111111111",', 1)):
            path = second / name
            original = path.read_bytes()
            path.write_bytes(original.replace(old, new, count))
            with self.subTest(file=name), self.assertRaises(ValueError):
                trial.compare(self.root, second)
            path.write_bytes(original)

        for directory, offset in ((self.root, 0), (second, 20)):
            with self.assertRaises(ValueError):
                trial.compare(self.root, second, require_drain=True)
            path = directory / "sleepy.log"
            path.write_text(path.read_text().replace("-5\n", "-5\n" + drain(offset + 4, offset + 8)))
        paired = trial.compare(self.root, second, require_drain=True)
        for phase in ("before", "after"):
            self.assertTrue(paired[phase]["sleepy_drain_verified"])
        argv = ["group_trial.py", "check", str(self.root), "--after", str(second), "--require-drain"]
        with patch.object(sys, "argv", argv), patch("builtins.print") as out:
            trial.main()
            self.assertEqual(json.loads(out.call_args.args[0]), paired)

        # A reset during takeover can leave both phases internally consistent.
        path = second / "sleepy.log"
        original = path.read_text()
        path.write_text(original.replace("TxDataPoll: 22", "TxDataPoll: 9"))
        trial.compare(self.root, second, require_drain=True)
        path.write_text(original.replace("TxDataPoll: 22", "TxDataPoll: 8"))
        trial.replay(second, trial.manifest(second), require_drain=True)
        with self.assertRaisesRegex(ValueError, "counter decreased across handoff"):
            trial.compare(self.root, second, require_drain=True)

    def test_four_polls_after_both_receipts(self):
        path = self.root / "sleepy.log"
        baseline = path.read_text()
        for start, end in ((1, 8), (4, 7), (6, 10), (8, 4)):
            path.write_text(baseline.replace(receipt(5), receipt(5) + drain(start, end)))
            with self.assertRaisesRegex(ValueError, "four sleepy polls"):
                trial.replay(self.root, PACKETS, require_drain=True)
        for shifted in (drain(3, 8) + receipt(5),
                        drain(3, 8).replace("TxDataPoll: 3", receipt(5) + "TxDataPoll: 3")):
            path.write_text(baseline.replace(receipt(5), shifted))
            with self.assertRaises(ValueError):
                trial.replay(self.root, PACKETS, require_drain=True)
        path.write_text(baseline.replace("TxDataPoll: 9", "TxDataPoll: 5"))
        with self.assertRaisesRegex(ValueError, "insufficient"):
            trial.replay(self.root, PACKETS)

    def test_mutations(self):
        for field in ("tx=1", "rx=0", "drops=1", "tx=4294967296"):
            name = field.split("=")[0]
            old = {"tx": "tx=2", "rx": "rx=3", "drops": "drops=0"}[name]
            with self.subTest(field=field), self.assertRaises(ValueError):
                trial.check_router((router(0) + router(1).replace(old, field)).splitlines(), PACKETS[0][1])
        trial.check_router((router(0) + router(1).replace("tx=2 rx=3", "tx=3 rx=4")).splitlines(),
                           PACKETS[0][1])
        for board, old, new in (
                ("router", "Primary", "Secondary"), ("router", "owned=1", "owned=0"),
                ("router", GROUP+" 123", GROUP+" 0"), ("router", GROUP, "ff35:40:fd01::5"),
                ("router", "rejected=7", "rejected=6"), ("router", "sent=10", "sent=9"),
                ("router", "dropped=2", "dropped=3"), ("router", "pending=0", "pending=1"),
                ("awake", receipt(0), ""), ("awake", receipt(0), receipt(0)*2),
                ("awake", "rdn", "-"), ("sleepy", "child", "detached"),
                ("sleepy", "TxDataPoll: 9", "TxDataPoll: 2"), ("sleepy", ":49170", ":49171"),
                ("sleepy", GROUP+"\nDone", "ff03::2\nDone"),
                ("control", "ff03::1", GROUP), ("control", "ff03::1", ""),
                ("control", "0000000000000003\nDone\n", "0000000000000003\nDone\n"+receipt(1)),
                ("control", "0000000000000003", "0000000000000001")):
            path = self.root / f"{board}.log"
            original = path.read_text()
            self.assertIn(old, original)
            path.write_text(original.replace(old, new, 2 if old == "0000000000000003" else 1))
            with self.subTest(board=board, item=old), self.assertRaises(ValueError):
                trial.replay(self.root, PACKETS)
            path.write_text(original)
        with self.assertRaises(ValueError):
            trial.replay(self.root, trial.probes(*ARGS[:3], "a"*16))

    def test_send_offline(self):
        sent = []

        def socket(*args):
            sock = MagicMock()
            sock.__enter__.return_value = sock

            def sendto(data, target):
                self.assertEqual(target[2:], (0, 9))
                sent.append((sock.bind.call_args.args[0], target[:2], sock.setsockopt.call_args.args[2], data))
                return len(data)
            sock.sendto.side_effect = sendto
            return sock

        with patch.object(trial.socket, "socket", socket), patch.object(trial.socket, "if_nametoindex",
                                                                       return_value=9), patch.object(trial.time, "sleep"):
            trial.send("synthetic", PACKETS)
        self.assertEqual(sent, [((str(s), sp), (str(d), dp), hops, data)
                                for s, d, sp, dp, hops, data in PACKETS])
        self.assertEqual([p[4] for p in PACKETS], [8, 8, 8, 1, 8, 8])
        self.assertEqual([p[3] for p in PACKETS], [49170, 49170, 49171, 49170, 49170, 49170])
        self.assertEqual(str(PACKETS[4][1]), "ff12::1234")

    def test_manifest_is_exclusive(self):
        argv = ["group_trial.py", "send", str(self.root), "--host", ARGS[0],
                "--other", ARGS[1], "--group", GROUP, "--interface", "synthetic"]
        with patch.object(sys, "argv", argv), patch.object(trial, "send") as submit, \
                patch.object(trial.secrets, "token_hex", return_value=ARGS[3]), \
                patch("builtins.print"), patch("sys.stderr.write"):
            trial.main()
            path = self.root / "trial.json"
            saved = path.read_bytes()
            self.assertEqual(json.loads(saved)["run"], ARGS[3])
            with self.assertRaises(SystemExit) as error:
                trial.main()
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(path.read_bytes(), saved)
            submit.assert_called_once_with("synthetic", PACKETS)

    def test_invalid_inputs(self):
        for i, replacement in [(0, ARGS[1]), (0, "fd31:42::"), (1, "fd00::1"), (1, "fe80::1"), (2, "ff02::1"),
                               (2, GROUP+"%en0"), (2, "ff35:40:fd00::"), (3, "bogus")]:
            with self.assertRaises(ValueError):
                trial.probes(*ARGS[:i], replacement, *ARGS[i+1:])


if __name__ == "__main__":
    unittest.main()
