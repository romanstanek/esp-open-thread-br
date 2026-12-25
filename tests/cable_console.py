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
from handoff_peers import digest, qualified_candidate, return_capable
from qualify_fleet import RETURN_MARKER
from soak_fixtures import add_echo_history
from cable_console_fixture import Console, PROFILES
from cable_fixture import fixture, BASE, MS

candidate = run_path(str(HERE / "power_return.py"))["candidate"]
IDENT = run_path(str(HERE / "leader_trial.py"))["IDENT"]


def enable_trace(root, boards):
    """Extend only the requested synthetic candidate images and re-pin the report."""
    report = root / "build-fleet-qualification/report.json"
    data = json.loads(report.read_text())
    for row in data["builds"]:
        if row["board"] in boards:
            elf = root / build_directory(row["board"], True) / "open_br_ping.elf"
            elf.write_bytes(elf.read_bytes() + RETURN_MARKER)
            row["app_elf_sha256"] = digest(elf)
    report.write_text(json.dumps(data))
    return digest(report)


def capture(path, root, pin, boards, data, *, duration=46, mutate=None, asymmetric=False,
            trace_return=False, fault=None, calls=None):
    lab = Console(root, boards, qualified_candidate(root, pin)["app_elf_sha256"], asymmetric=asymmetric)
    signals = []
    seen = set()
    armed = None
    calls = [] if calls is None else calls
    def ready():
        assert bool(armed) == trace_return
        signals.append(lab.time_ns())

    def exchange(board, command):
        nonlocal armed
        if command.startswith("lab returntrace"):
            assert trace_return and board == boards[1]
            calls.append(command)
            now = lab.monotonic_ns()
            lab.t += 100 * MS
            if command != "lab returntrace end":
                assert command == f"lab returntrace {data['host']} {data['peer']}"
                assert armed is None and not signals
                if fault == "refused":
                    return "Command returned non-zero error code: 0x1 (ERROR)"
                armed = lab.monotonic_ns()
                if fault == "lost_arm":
                    lab.t += 100 * MS
                    raise TimeoutError
                return "return_trace=armed\n"
            assert armed is not None
            if fault in ("blank_refused", "blank_truncated"):
                if calls.count(command) == 1:
                    return "  "
                return ("Command returned non-zero error code: 0x1 (ERROR)"
                        if fault == "blank_refused" else "return_trace=end id=10")
            if fault == "lost_end" and calls.count(command) == 1:
                raise TimeoutError
            elapsed = (now - armed) // 1000
            armed = None
            mask = sum(1 << i for i in range(12, 40 if asymmetric else 30)
                       if BASE + (i * 1000 + 25) * MS <= lab.time_ns())
            identifier, size = (IDENT, data['size']) if mask else (0, 0)
            return (f"return_trace=end id={identifier} payload={size} seen={mask:016x} "
                    f"admitted={mask:016x} accepted={mask:016x} failed=0000000000000000 "
                    f"elapsed_us={elapsed} conflict={int(fault == 'conflict')}\n")
        if armed and fault == "interrupted":
            lab.t += 100 * MS
            raise TimeoutError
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
            exchange=exchange, ready=ready, clock=lab, trace_return=trace_return)
    assert armed is None
    assert len(signals) == 1 and signals[0] < BASE
    return path.read_text().splitlines()


def replay(rows, root, pin, boards, data, *, require_return=True, require_return_trace=False):
    args = dict(data)
    return verify(BytesIO(args.pop("raw")), **args, polls=rows, boards=boards, builds=root,
                  report_sha256=pin, zone="UTC", uncertainty_ns=10 * MS, require_return=require_return,
                  require_return_trace=require_return_trace)


def matrix(root, pin):
    extended = {b: extended_mac((root / build_directory(b, True) / "open_br_ping.elf").read_bytes())
                for b in PROFILES}
    with TemporaryDirectory() as directory:
        for i, boards in enumerate(permutations(PROFILES, 2)):
            traced = return_capable(root, boards[1], True)
            for size, asymmetric in product((8, 1232), (False, True)):
                data = fixture(size, reverse=i % 2 == 1, asymmetric=asymmetric)
                path = Path(directory) / f"{i}-{size}-{asymmetric}.jsonl"
                rows = capture(path, root, pin, boards, data, asymmetric=asymmetric, trace_return=traced)
                report = replay(rows, root, pin, boards, data, require_return=not asymmetric,
                                require_return_trace=traced)
                console = report["console"]
                # Arming the trace shifts the polling cycle by one exchange.
                # The default +26.5 s RIO overlaps both readiness brackets.
                shift = 100 if traced else 0
                for key, start in (("routes", -1200), ("manager", -1100)):
                    window = console["recovery_relative_to_rio"][key]
                    assert window == dict(order="unresolved", earliest_ns=(start + shift) * MS,
                                          latest_ns=(start + shift + 1200) * MS), window
                for offset, order in ((25100, "after_rio"), (26900, "before_rio")):
                    shifted = fixture(size, reverse=i % 2 == 1, asymmetric=asymmetric,
                                      return_ra_ns=BASE + offset * MS)
                    comparison = replay(rows, root, pin, boards, shifted, require_return=not asymmetric,
                                        require_return_trace=traced)
                    windows = comparison["console"]["recovery_relative_to_rio"]
                    assert windows["manager"]["order"] == windows["routes"]["order"] == order, windows
                    assert comparison["restored_round_trips"] == report["restored_round_trips"]
                assert ("return_trace" in console) == traced
                if traced:
                    trace = console["return_trace"]
                    assert trace["router"] == "new" and not trace["failed"]
                    assert trace["seen"] == trace["admitted"] == trace["accepted"] == list(
                        range(12, 40 if asymmetric else 30))
                    assert trace["missing_by_stage"]["not_seen"] == [10, 11]
                    if not i and size == 1232 and not asymmetric:
                        # A well-formed seen bit cannot belong to a request
                        # sent into the disconnected ingress at second 10.
                        changed = list(rows)
                        end = json.loads(changed[-BRACKET-1])
                        seen = sum(1 << seq for seq in trace["seen"])
                        end["reply"] = end["reply"].replace(f"seen={seen:016x}", f"seen={seen | (1 << 10):016x}")
                        changed[-BRACKET-1] = json.dumps(end)
                        with unittest.TestCase().assertRaisesRegex(ValueError, "disconnected ingress"):
                            replay(changed, root, pin, boards, data, require_return_trace=True)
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

    def test_host_deadline_inside_inactive_polls(self):
        # Sequence 24 is timely before reconnect, but outside the console
        # bracket. All earlier survivor replies miss the host deadline.
        timing = {seq: (999, 1001) for seq in range(12, 24)}
        with self.assertRaisesRegex(ValueError, "inactive polls do not bracket"):
            replay(self.rows, self.root, self.pin, self.boards, fixture(timing=timing))
        timing[20] = 999, 999.999
        result = replay(self.rows, self.root, self.pin, self.boards, fixture(timing=timing))
        self.assertEqual(result["timely_survivor_replies"], 2)

    def test_returning_rio_and_console_clock_uncertainty(self):
        # Same probes and console samples. Move only the returning RIO.
        for offset, routes, manager in ((25299, "after_rio", "after_rio"),
                                        (25300, "unresolved", "after_rio"),
                                        (25400, "unresolved", "unresolved"),
                                        (26500, "unresolved", "unresolved"),
                                        (26600, "before_rio", "unresolved"),
                                        (26601, "before_rio", "before_rio")):
            with self.subTest(offset=offset):
                self.data = fixture(return_ra_ns=BASE + offset * MS)
                timing = self.check(self.rows)["console"]["recovery_relative_to_rio"]
                for key, order, lower, upper in (("routes", routes, 25300, 26500),
                                                 ("manager", manager, 25400, 26600)):
                    self.assertEqual(timing[key], dict(order=order, earliest_ns=(lower-offset)*MS,
                                                       latest_ns=(upper-offset)*MS))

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
        for args in (cmd[:-2], cmd[:-1]+["0"*64], cmd + ["--require-return-trace"]):
            bad = subprocess.run(args, text=True, capture_output=True)
            self.assertEqual(bad.returncode, 2)
            self.assertFalse(bad.stdout)
            self.assertNotIn(str(self.root), bad.stderr)
        pin = enable_trace(self.root, self.boards[1:])
        path = self.root / "traced"
        rows = capture(path, self.root, pin, self.boards, d, trace_return=True)
        cmd[cmd.index("--polls") + 1] = path
        cmd[-1] = pin
        output = subprocess.check_output(cmd + ["--require-return-trace"], text=True)
        self.assertEqual(json.loads(output),
                         replay(rows, self.root, pin, self.boards, d, require_return_trace=True))
        for private in (str(self.root), str(d["host"]), str(d["peer"]), "return_trace=end", str(BASE)):
            self.assertNotIn(private, output)

    def test_trace_ownership_and_timing(self):
        self.assertNotIn("return_trace", self.check(self.rows)["console"])
        pin = enable_trace(self.root, self.boards[:1])
        with self.assertRaisesRegex(ValueError, "lacks return trace"):
            capture(self.root / "unsupported", self.root, pin, self.boards, self.data, trace_return=True)
        self.pin = enable_trace(self.root, self.boards[1:])
        rows = capture(self.root / "traced", self.root, self.pin, self.boards, self.data, trace_return=True)
        result = replay(rows, self.root, self.pin, self.boards, self.data, require_return_trace=True)
        self.assertEqual(result, self.check(rows))
        trace = result["console"]["return_trace"]
        self.assertEqual(trace["accepted"], list(range(12, 30)))
        self.assertEqual(trace["missing_by_stage"]["not_seen"], [10, 11])
        self.assertNotIn(str(IDENT), json.dumps(trace))
        end = -BRACKET - 1
        for i, field, old, new in (
                (BRACKET, "board", "p4", "mp10"), (end, "board", "p4", "mp10"),
                (BRACKET, "command", str(self.data["peer"]), "fd01:abcd::7777"),
                (BRACKET, "reply", "armed", "busy"), (end, "reply", "conflict=0", "conflict=1"),
                (end, "reply", f"id={IDENT}", f"id={IDENT+1}"), (end, "reply", "payload=8", "payload=1232"),
                (end, "reply", "accepted=000000003ffff000", "accepted=000000003fffe000"),
                (end, "reply", "seen=000000003ffff000", "seen=000000003ffff001"),
                (end, "reply", "seen=000000003ffff000", "seen=000000003ffff400"),
                (end, "reply", "elapsed_us=46800000", "elapsed_us=44000000"),
                (end, "reply", "elapsed_us=46800000", "elapsed_us=49000000")):
            changed = list(map(json.loads, rows))
            self.assertIn(old, changed[i][field])
            changed[i][field] = changed[i][field].replace(old, new)
            with self.subTest(field=field, new=new), self.assertRaises(ValueError):
                self.check(map(json.dumps, changed))
        for i in (BRACKET, end):
            incomplete = list(rows)
            incomplete.pop(i)
            with self.assertRaises(ValueError):
                self.check(incomplete)
        legacy = rows[:BRACKET] + rows[BRACKET+1:end] + rows[-BRACKET:]
        self.assertNotIn("return_trace", self.check(legacy)["console"])
        with self.assertRaisesRegex(ValueError, "missing survivor return trace"):
            replay(legacy, self.root, self.pin, self.boards, self.data, require_return_trace=True)

    def test_trace_cleanup(self):
        pin = enable_trace(self.root, self.boards[1:])
        for fault in ("blank_refused", "blank_truncated"):
            calls = []
            with self.subTest(fault=fault), self.assertRaisesRegex(ValueError, "cleanup unconfirmed"):
                capture(self.root / fault, self.root, pin, self.boards, self.data,
                        trace_return=True, fault=fault, calls=calls)
            self.assertEqual(calls.count("lab returntrace end"), 2)
        with self.assertRaisesRegex(ValueError, "trace plan"):
            capture(self.root / "too-long", self.root, pin, self.boards, self.data, duration=86, trace_return=True)
        for fault, ends in (("refused", 0), ("lost_arm", 1), ("interrupted", 1), ("lost_end", 2), ("conflict", 1)):
            calls = []
            with self.subTest(fault=fault):
                with self.assertRaises(TimeoutError if fault == "interrupted" else ValueError):
                    capture(self.root / fault, self.root, pin, self.boards, self.data,
                            trace_return=True, fault=fault, calls=calls)
                self.assertEqual(calls, [f"lab returntrace {self.data['host']} {self.data['peer']}"] +
                                 ["lab returntrace end"] * ends)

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
