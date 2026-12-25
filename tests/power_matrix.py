"""Synthetic cold returns with distinct wire and poll epochs for all 24 trials."""
from ipaddress import IPv6Address
from itertools import permutations
import json
from pathlib import Path
import re
from runpy import run_path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
case = run_path(str(HERE / "power_return.py"))
from power_matrix import verify
from fleet_endurance import extended_mac

boards = tuple(case["LABELS"].values())
trial = case["prior"]["Survivor"]()
S, BASE = case["S"], case["BASE"]
gateways = {board: dict(mac=f"02:00:00:00:00:{i:02x}", router=f"fe80::{i}") for i, board in enumerate(boards, 2)}


def cell(directory, root, builds, pin, a, b, size, day):
    # Shifting by whole UTC days preserves the numeric ping logs' local times.
    offset = day * 86400 * S
    path = directory / f"{a}-{b}-{size}"
    path.mkdir(exist_ok=True)
    polls = case["fixture"](root, (a, b), builds, report_sha256=pin)
    for name, lines in zip(("polls.jsonl", "return.jsonl"), polls):
        with (path / name).open("w") as stream:
            for line in lines:
                row = json.loads(line)
                for key in ("start", "end"):
                    row[key][0] += offset
                    row[key][1] += offset
                print(json.dumps(row), file=stream)
    (path / "ping.log").write_text(case["ping"](size, [25 if r != "-" else None for r in trial.replies]))
    (path / "return-ping.log").write_text(case["log"](size))
    macs = {name: bytes.fromhex(gateways[name]["mac"].replace(":", "")) for name in (a, b)}
    for returning, name in enumerate(("tap.pcap", "return.pcap")):
        frames = {}
        for board, seconds in ((a, 330 if returning else -2), (b, 255 if returning else -1)):
            frames[board] = BASE + offset + seconds*S, case["advertise"](
                macs[board], source=IPv6Address(gateways[board]["router"]))
        requests, replies = trial.requests, trial.replies
        if returning:
            requests, replies = "B"*90 + "A"*62, "B"*100 + "A"*52
        for seq, pair in enumerate(zip(requests, replies)):
            start = BASE + offset + (260*returning + seq)*S
            payload = pack("!II", start//S, 0) + bytes(size-8)
            for reply, gateway in enumerate(pair):
                if gateway != "-":
                    packet = case["echo"](seq, reply, gateway=macs[a if gateway == "A" else b], data=payload)
                    frames[seq, reply] = start + reply*25*case["MS"], packet
        (path / name).write_bytes(case["pcap"](frames))
    return dict(departing=a, surviving=b, size=size, cut_count=len(trial.requests), count=case["COUNT"],
                cut_ns=trial.cut + offset, return_ns=case["RETURN"] + offset)


def generate(directory, root, builds, pin):
    rows = []
    for a, b in permutations(boards, 2):
        for size in (8, 1232):
            rows.append(cell(directory, root, builds, pin, a, b, size, len(rows)))
    manifest = dict(host=str(case["HOST"]), peer=str(case["PEER"]), host_mac=case["MACS"][0],
                    zone="UTC", gateways=gateways, trials=rows)
    (directory / "matrix.json").write_text(json.dumps(manifest))
    return manifest


class Matrix(unittest.TestCase):
    def test_raw_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builds, pin = case["candidate"](root)
            manifest = generate(root, root, builds, pin)
            report = verify(root, root, pin)
            self.assertEqual(report["candidate"]["app_elf_sha256"], builds)
            self.assertEqual(len(report["trials"]), 24)
            self.assertIs(report["lossless"], False)
            for result in report["trials"]:
                self.assertNotIn("cut_mac", result["errors"])
                self.assertNotIn("return_mac", result["errors"])
                self.assertEqual(result["cut_missing"], 26)
                self.assertEqual(result["return_missing"], 0)
                self.assertEqual(result["first_transmission_after_power_ns"], 30*S + S//2)
                self.assertEqual(result["first_returning_request_after_positive"],
                                 dict(seq=90, after_positive_ns=20*S, reply="survivor", rtt_ns=S//40))
                self.assertEqual(result["cut_max_reply_gap_ns"], 17*S)
            for field in ("host", "peer", "host_mac"):
                self.assertNotIn(manifest[field], json.dumps(report))
            with self.assertRaises(ValueError):
                verify(root, root, "0"*64)
            rows = manifest["trials"]
            path = root / "matrix.json"
            for bad in (rows[:-1], [rows[1], *rows[1:]], [dict(rows[0], size=9), *rows[1:]]):
                path.write_text(json.dumps(dict(manifest, trials=bad)))
                with self.assertRaises(ValueError):
                    verify(root, root, pin)
            for field in ("mac", "router"):
                changed = {name: dict(identity) for name, identity in gateways.items()}
                changed[boards[0]][field] = changed[boards[1]][field]
                path.write_text(json.dumps(dict(manifest, gateways=changed)))
                with self.assertRaisesRegex(ValueError, "duplicate Ethernet"):
                    verify(root, root, pin)
            # Two internally valid trials cannot use the same physical cut.
            rows[1] = cell(root, root, builds, pin, boards[0], boards[1], 1232, 0)
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "overlapping power trials"):
                verify(root, root, pin)
            cli = [sys.executable, HERE.parent / "tools/power_matrix.py", root,
                   "--build-root", root, "--report-sha256", pin]
            bad = subprocess.run(cli, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertFalse(bad.stdout)
            self.assertNotIn(manifest["peer"], bad.stderr)


def check_mac(root, builds, pin, trials):
    extended = {board for board in boards if extended_mac(
        (root / case["build_directory"](board, True) / "open_br_ping.elf").read_bytes())}
    for row in trials:
        active = row["surviving"] in extended
        assert row["errors"].get("cut_mac") == (dict(mac_unknown=2, mac_sec=3) if active else None)
        assert row["errors"].get("return_mac") == (dict(mac_unknown=4, mac_sec=6) if active else None)
    if not extended:
        return
    b = sorted(extended)[0]
    pair = next(a for a in boards if a != b), b
    before, after = case["fixture"](root, pair, builds, report_sha256=pin)

    def replay(cut, returned):
        return case["replay"](root, (cut, returned), pair, btmf=True, report_sha256=pin)

    # A reset inside the return interval prevents a delta even if the
    # closing counts exceed the opening ones. The cut is still observed.
    reset = after.copy()
    reset[1] = reset[1].replace("mac_sec=9 ", "mac_sec=0 ")
    result = replay(before, reset)
    assert result["console"]["health"]["mac_errors"] is None
    assert result["cut"]["survivor"]["health"]["mac_errors"] == dict(mac_unknown=2, mac_sec=3)
    for phase, index in ((0, 4), (1, 2), (1, 4)):
        if index == 4 and phase and pair[0] not in extended:
            continue
        bad = [before.copy(), after.copy()]
        bad[phase][index], n = re.subn(r" mac_unknown=\d+ mac_sec=\d+", "", bad[phase][index])
        assert n == 1
        with trial.assertRaisesRegex(ValueError, "MAC counter"):
            replay(*bad)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        from handoff_peers import qualified_candidate
        root = Path(sys.argv[2]).resolve()
        pin = sys.argv[4]
        candidate = qualified_candidate(root, pin)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            generate(directory, root, candidate["app_elf_sha256"], pin)
            report = verify(directory, root, pin)
            assert report["candidate"] == candidate and len(report["trials"]) == 24
            check_mac(root, candidate["app_elf_sha256"], pin, report["trials"])
            for row in report["trials"]:
                assert row["first_transmission_after_power_ns"] == 30*S + S//2
                pair = row["departing"], row["surviving"]
                logs = case["fixture"](root, pair, candidate["app_elf_sha256"], report_sha256=pin)
                frames, returned = case["premature_return"](row["size"], logs[1])
                with unittest.TestCase().assertRaisesRegex(ValueError, "first transmission"):
                    case["replay"](root, logs, pair, size=row["size"], btmf=True, rows=frames,
                                   polls=returned, report_sha256=pin, require_round_trip=True)
            print("PASS  24 pre-boot replies rejected with unchanged host timing and gateway totals")
            assert not report["lossless"] and all(row["cut_missing"] == 26 for row in report["trials"])
            print("PASS  24 synthetic leader power cuts and returns with pinned builds and measured fixture losses")
    else:
        unittest.main()
