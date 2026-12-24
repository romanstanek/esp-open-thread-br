"""Bind synthetic cable traces to four retained or fixture images without device access."""
from io import BytesIO
from itertools import permutations, product
import json
import re
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from cable_console import BRACKET, collect
from cable_trial import verify
from fleet_endurance import build_directory, extended_mac
from handoff_peers import qualified_candidate
from soak_fixtures import add_echo_history
from cable_console_fixture import Console, PROFILES
from cable_fixture import fixture, BASE, MS

candidate = run_path(str(HERE / "power_return.py"))["candidate"]


def capture(path, root, pin, boards, data, *, duration=46, mutate=None, asymmetric=False):
    lab = Console(root, boards, qualified_candidate(root, pin)["app_elf_sha256"], asymmetric=asymmetric)
    signals = []
    seen = set()
    def exchange(board, command):
        text = lab.exchange(board, command)
        if command == "lab health":
            text = add_echo_history(text, lab.builds[board], count=2)
            text = re.sub(r"(ip_[tr]x_ok=)(\d+)", lambda m: m[1] + str(int(m[2]) + 20), text)
            if board in seen:
                text = text.replace(" mac_unknown=0 mac_sec=0", " mac_unknown=1 mac_sec=2")
                text = text.replace(" mac_tx=1000 mac_rx=1000", " mac_tx=1100 mac_rx=1100")
            seen.add(board)
        return mutate(text) if mutate else text
    collect(path, boards, root, pin, data["host"], data["peer"], duration,
            exchange=exchange, ready=lambda: signals.append(lab.time_ns()), clock=lab)
    assert len(signals) == 1 and signals[0] < BASE
    return path.read_text().splitlines()


def replay(rows, root, pin, boards, data, *, require_return=True):
    args = dict(data)
    return verify(BytesIO(args.pop("raw")), **args, polls=rows, boards=boards, builds=root,
                  report_sha256=pin, zone="UTC", uncertainty_ns=10 * MS, require_return=require_return)


def matrix(root, pin):
    extended = {b: extended_mac((root / build_directory(b, True) / "open_br_ping.elf").read_bytes())
                for b in PROFILES}
    with TemporaryDirectory() as directory:
        for i, boards in enumerate(permutations(PROFILES, 2)):
            for size, asymmetric in product((8, 1232), (False, True)):
                data = fixture(size, reverse=i % 2 == 1, asymmetric=asymmetric)
                path = Path(directory) / f"{i}-{size}-{asymmetric}.jsonl"
                rows = capture(path, root, pin, boards, data, asymmetric=asymmetric)
                report = replay(rows, root, pin, boards, data, require_return=not asymmetric)
                console = report["console"]
                assert console["candidate"]["report_sha256"] == pin
                assert report["replies"] == 38 and report["first_survivor_seq"] == 12
                assert report["final_successes"] == 13
                assert report["restored_round_trips"] == (0 if asymmetric else 10)
                egress = (10, 28) if asymmetric else (20, 18)
                for board, requests, replies in zip(boards, (20, 18), egress):
                    state = console["boards"][board]
                    assert state["mac_errors"] == (dict(mac_unknown=1, mac_sec=2) if extended[board] else None)
                    if not i and size == 8 and not asymmetric and extended[board]:
                        # Remove both readings so only the retained ELF exposes the mismatch.
                        stripped = [re.sub(r" mac_unknown=\d+ mac_sec=\d+", "", line)
                                    if json.loads(line)["board"] == board else line for line in rows]
                        assert stripped != rows
                        with unittest.TestCase().assertRaisesRegex(ValueError, "MAC counters disagree"):
                            replay(stripped, root, pin, boards, data)
                    assert (state["requests"], state["replies"]) == (requests, replies)
                    assert state["boot_id_checked"] and not state["denied"]
                    assert bool(state["inactive_polls"]) == (board == boards[0])


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _, self.pin = candidate(self.root)
        self.boards = ("mp10", "p4")
        self.data = fixture()
        self.path = self.root / "trial"
        self.rows = capture(self.path, self.root, self.pin, self.boards, self.data)

    def check(self, lines):
        return replay(lines, self.root, self.pin, self.boards, self.data)

    def test_private_cli(self):
        result = self.check(self.rows)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        tap, ping = self.root / "tap", self.root / "ping"
        tap.write_bytes(self.data["raw"])
        ping.write_text(self.data["ping"])
        d = self.data
        cmd = [sys.executable, HERE.parent / "tools/cable_trial.py", tap, str(d["host"]), str(d["peer"]),
               "--macs", *d["macs"], "--routers", *map(str, d["routers"]), "--ping", ping,
               "--zone", "UTC", "--count", "40", "--size", "8", "--uncertainty-ns", str(10*MS),
               "--down-ns", str(d["down_ns"]), "--up-ns", str(d["up_ns"]), "--polls", self.path,
               "--boards", *self.boards, "--build-root", self.root, "--report-sha256", self.pin]
        output = subprocess.check_output(cmd, text=True)
        self.assertEqual(json.loads(output), result)
        for secret in (str(self.root), str(d["host"]), str(d["peer"]), "0000000000000004", str(BASE)):
            self.assertNotIn(secret, output)
        for args in (cmd[:-2], cmd[:-1]+["0"*64]):
            bad = subprocess.run(args, text=True, capture_output=True)
            self.assertEqual(bad.returncode, 2)
            self.assertFalse(bad.stdout)
            self.assertNotIn(str(self.root), bad.stderr)

    def test_echo_layout_and_retained_ticks(self):
        for board in self.check(self.rows)["console"]["boards"].values():
            self.assertIsNone(board["mac_errors"])
        stripped = [re.sub(r" req_ms=[0-9a-f]+ reply_ms=[0-9a-f]+", "", row) for row in self.rows]
        self.assertNotEqual(stripped, self.rows)
        with self.assertRaisesRegex(ValueError, "echo history disagrees"):
            self.check(stripped)
        for idx in (-BRACKET, -BRACKET+1):
            rows = list(self.rows)
            rows[idx] = rows[idx].replace("req_ms=00000064", "req_ms=00000065")
            with self.assertRaisesRegex(ValueError, "echo timestamps changed"):
                self.check(rows)

    def test_opening_gate(self):
        untimed = self.root / "untimed"
        with self.assertRaisesRegex(ValueError, "echo history disagrees"):
            capture(untimed, self.root, self.pin, self.boards, self.data,
                    mutate=lambda text: re.sub(r" req_ms=[0-9a-f]+ reply_ms=[0-9a-f]+", "", text))
        self.assertEqual(len(untimed.read_text().splitlines()), BRACKET)
        path = self.root / "wrong"
        with self.assertRaises(ValueError):
            capture(path, self.root, self.pin, self.boards, self.data,
                    mutate=lambda text: text.replace("channel=20", "channel=21"))
        self.assertEqual(len(path.read_text().splitlines()), BRACKET)
        with self.assertRaises(FileExistsError):
            capture(self.path, self.root, self.pin, self.boards, self.data)

    def test_preserved_preferences(self):
        for cmd, response in (("lab boot", "Next boot: idle"), ("ot br routeprf", "low\nDone"),
                              ("ot br rioprf", "high\nDone"), ("ot br omrconfig", "custom (fd01:abcd::/64, prf:low)\nDone")):
            rows = list(map(json.loads, self.rows))
            row = next(r for r in reversed(rows) if r["command"] == cmd)
            row["reply"] = response
            with self.subTest(command=cmd), self.assertRaisesRegex(ValueError, "preference changed"):
                self.check(map(json.dumps, rows))
        for row in rows:
            if row["command"] == "ot br omrconfig":
                row["reply"] = "custom (fd01:abcd::/64, prf:low)\nDone"
        self.assertTrue(self.check(map(json.dumps, rows))["console"]["preferences_unchanged"])

    def test_false_recovery(self):
        for old, new in (("automatic routes inactive", "automatic routes inactive: duplicate Ethernet address, DAD retry pending"),
                         ("lab enabled=1", "lab enabled=0"), ("partition=17","partition=19"),
                         ("withdrawal_ra=none cleanup=none","withdrawal_ra=sent cleanup=ok"),
                         ("uart_boot_id=", "uart_boot_id=f"), ("Route update failures=0", "Route update failures=1"),
                         ("automatic routes inactive", "lab auto")):
            lines = list(self.rows)
            idx = next(i for i, line in enumerate(lines) if "automatic routes inactive" in line)
            lines[idx] = lines[idx].replace(old, new)
            self.assertNotEqual(lines, self.rows)
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.check(lines)

    def test_manager_disabled_or_no_observed_outage(self):
        for replacement in ("disabled", "running", "uninitialized"):
            with self.subTest(state=replacement), self.assertRaises(ValueError):
                self.check([row.replace("stopped", replacement) for row in self.rows])
        for idx, old, new in ((-1, "running", "stopped"), (-3, "running", "stopped"),
                              (-4, "finished_ms=501", "finished_ms=601")):
            lines = list(self.rows)
            lines[idx] = lines[idx].replace(old, new)
            self.assertNotEqual(lines[idx], self.rows[idx])
            with self.assertRaises(ValueError):
                self.check(lines)

    def test_wrong_boot_or_health(self):
        for idx, old, new in ((-2, "0000000000000004", "000000000000000f"),
                              (-4, "0000000000000003", "000000000000000f"),
                              (-BRACKET+1, "usb_disconnects=0", "usb_disconnects=1"),
                              (-BRACKET, "rcp_reset=0", "rcp_reset=1"),
                              (-BRACKET, "ip_rx_ok=40", "ip_rx_ok=21"),
                              (-4, "requests=20", "requests=50")):
            lines = list(self.rows)
            lines[idx] = lines[idx].replace(old, new)
            self.assertNotEqual(lines[idx], self.rows[idx])
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.check(lines)

    def test_monotone_but_mistimed_counters(self):
        # Move one admission into the disconnected interval without
        # changing the total or introducing a counter regression.
        changed = list(map(json.loads, self.rows))
        for row in changed:
            if row["board"] == self.boards[0] and row["start"][0] > BASE + 15 * 10**9:
                row["reply"] = row["reply"].replace("requests=10 ", "requests=11 ")
        with self.assertRaisesRegex(ValueError, "forwarding counters"):
            self.check(map(json.dumps, changed))
        lines = list(self.rows)
        row = json.loads(lines[-2])
        row["reply"] = ""
        lines[-2] = json.dumps(row)
        with self.assertRaises(ValueError):
            self.check(lines)

    def test_reconnected_requests_with_survivor_replies(self):
        data = fixture(asymmetric=True)
        args = self.root, self.pin, self.boards, data
        rows = capture(self.root / "asymmetric", *args, asymmetric=True)
        result = replay(rows, *args, require_return=False)
        self.assertEqual(result["restored_round_trips"], 0)
        self.assertEqual(result["final_successes"], 13)
        boards = result["console"]["boards"]
        self.assertEqual([(boards[b]["requests"], boards[b]["replies"]) for b in self.boards],
                         [(20, 10), (18, 28)])
        with self.assertRaisesRegex(ValueError, "no restored round trip"):
            replay(rows, *args)
        with self.assertRaisesRegex(ValueError, "forwarding counters"):
            replay(self.rows, *args, require_return=False)

    def test_early_reply_with_correct_final_count(self):
        changed = list(map(json.loads, self.rows))
        for row in changed:
            if row["board"] == self.boards[0] and row["start"][0] > BASE + 15 * 10**9:
                row["reply"] = row["reply"].replace("replies=10 ", "replies=11 ")
        with self.assertRaisesRegex(ValueError, "forwarding counters"):
            self.check(map(json.dumps, changed))

    def test_incomplete_clock_and_route_windows(self):
        with self.assertRaises(ValueError):
            self.check(self.rows[:-2])
        for shift in (-10, 10):
            changed = list(map(json.loads, self.rows))
            for row in changed:
                for key in ("start", "end"):
                    row[key][0] += shift * 10**9
            with self.assertRaises(ValueError):
                self.check(map(json.dumps, changed))
        ready = "routes ready ethernet=fd02:1234::/64 thread=fd01:abcd::/64"
        with self.assertRaises(ValueError):
            self.check([row.replace("automatic routes inactive", ready) for row in self.rows])


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        matrix(Path(sys.argv[2]).resolve(), sys.argv[4])
        print("PASS  48 synthetic cable trials across 12 ordered pairs, both sizes, symmetric and asymmetric returns")
    else:
        unittest.main()
