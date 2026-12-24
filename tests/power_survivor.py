"""Simulated abrupt leader loss on a shared OMR with independently timed polls."""
from io import BytesIO
import json
from pathlib import Path
import re
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
routes = run_path(str(HERE / "power_routes.py"))
cut = routes["fixture"]
HOST, PEER, A, B, MACS, BASE, S, MS, pcap, ping, timeline = (
    cut[k] for k in ("HOST", "PEER", "A", "B", "MACS", "BASE", "S", "MS", "pcap", "ping", "timeline"))
ROUTERS = routes["RA"], routes["RB"]
BOARDS = "mp10", "p4"
Lab = run_path(str(HERE / "handoff_trial.py"))["Lab"]
from handoff_peers import BOARDS as LABELS, boot_capable, build_directory
from power_cut import verify
from power_survivor import collect, review
from soak_fixtures import add_echo_history


def boot_line(board, returned=False):
    field = "p4_boot_id" if board == "p4" else "uart_boot_id"
    number = 15 if returned else list(LABELS.values()).index(board) + 1
    return f"{field}={number:016x}\n"


class Console:
    def __init__(self, root, pair=BOARDS, builds=None, *, tagged=()):
        self.lab = Lab("immediate", False)
        if builds:
            assert not tagged
            self.lab.elfs = {key: builds[name] for key, name in LABELS.items()}
        else:
            self.lab.boot_ids = {k for k, name in LABELS.items() if name in tagged}
            self.lab.builds(root)
        self.capable = {b: boot_capable(root, b, bool(builds)) for b in pair}
        self.builds = {b: root / build_directory(b, bool(builds)) for b in pair}
        self.lab.fleet.enabled = set(k for k, name in LABELS.items() if name in pair)
        self.pair = pair
        self.t = -3 * S

    def time_ns(self):
        return BASE + self.t

    def monotonic_ns(self):
        return self.t + 100 * S

    def sleep(self, seconds):
        self.t += round(seconds * S)

    def exchange(self, board, command):
        k = next(k for k, name in LABELS.items() if name == board)
        promoted = self.t >= 157 * S
        leader = board == self.pair[0] or promoted
        self.lab.t = 100 + self.t / S
        self.lab.fleet.roles[k] = "leader" if leader else "router"
        self.t += 100 * MS
        if command == "lab health":
            text = self.lab.health(k).replace("mle_part_chg=0", f"mle_part_chg={int(promoted)}").replace(
                "mle_leader=0", f"mle_leader={int(promoted)}")
            # Include Thread IP traffic for forwarded requests and replies.
            n = self.lab.health_reads[k]
            total = n + max(0, self.t // S)
            text = add_echo_history(text, self.builds[board], count=16)
            text = text.replace(" mac_unknown=0 mac_sec=0 ", f" mac_unknown={2*n} mac_sec={3*n} ")
            if " echo32_req=" in text:
                total += 32  # Local requests and replies predate the first poll.
            return text.replace(f"ip_tx_ok={n} ", f"ip_tx_ok={total} ").replace(
                f"ip_rx_ok={n} ", f"ip_rx_ok={total} ")
        assert command == "lab status"
        n = max(0, self.t // S + 1)
        req = Survivor.requests[:n].count("B")
        rep = Survivor.replies[:n].count("B")
        self.lab.fleet.counts[k] = req, rep, 0
        text = self.lab.fleet.exchange(k, command)
        text = text.replace("fd11::", "fd02:1234::").replace("fd22::", "fd01:abcd::")
        text = text.replace(str("swmp".index(k)+1)*64, self.lab.elfs[k])
        if self.capable[board]:
            returned = board == self.pair[0] and self.t > 400*S
            text = text.replace("partition=17\n", "partition=17\n" + boot_line(board, returned))
        if promoted:
            text = text.replace("partition=17", "partition=0")
        # Request 158 reaches B during its hold and is reinjected 100 ms
        # later, without a reply. The first leader poll precedes that send.
        held = int(self.t >= 158*S + 100*MS)
        return text + (f"election promotions={int(promoted)} enqueued={held} "
                       f"reinjected={held} expired=0 cancelled=0 full=0 no_memory=0 "
                       f"max_wait_ms={100 * held}\n")


class Survivor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "polls"
        console = Console(self.root)
        collect(self.path, BOARDS, console.exchange, 240, clock=console)
        self.lines = self.path.read_text().splitlines()

        self.change = next(i for i, line in enumerate(self.lines) if i and "role=leader" in line)
    cut = BASE + 30500 * MS
    requests = "A"*39 + "B"*118 + "AB" + "A"*11 + "B"*63
    replies = "B"*31 + "-"*10 + "B"*115 + "-"*16 + "B"*61

    def tap(self, size):
        rows = timeline(self.requests, self.replies, size=size)
        for mac, seconds in ((A, 2), (B, 1)):
            rows[mac] = BASE - seconds*S, routes["advertisement"](mac)
        return pcap(rows)

    def check(self, lines):
        return review(lines, BOARDS, self.root, False, HOST, PEER, self.cut)

    def test_power_cut(self):
        for size in (8, 1232):
            data = self.tap(size)
            log = ping(size, [None if r == "-" else 25 for r in self.replies])
            result = verify(BytesIO(data), HOST, PEER, MACS, 233, size, self.cut,
                            ping=log, boards=BOARDS, routers=ROUTERS, polls=self.lines, build_root=self.root)
            self.assertEqual(result["survivor"]["election"]["reinjected"], 1)
            self.assertFalse(result["survivor"]["departing_boot_id_checked"])
            self.assertFalse(result["survivor"]["survivor_boot_id_checked"])
            self.assertEqual(result["survivor"]["health"]["usb_intervals"], 1)
            self.assertIsNone(result["survivor"]["health"]["mac_errors"])
            self.assertEqual(result["route_coverage"]["new"]["advertisements"], 1)
            self.assertEqual(result["promotion_window_after_cut_ns"], [125700*MS, 127000*MS])
            self.assertEqual(result["sustained_start"], 172)
            self.assertEqual(result["survivor"]["forwarding"], dict(requests=182, replies=207, denied=0))
            contradictory = [line.replace("requests=182", "requests=183") for line in self.lines]
            with self.assertRaisesRegex(ValueError, "survivor counters"):
                verify(BytesIO(data), HOST, PEER, MACS, 233, size, self.cut,
                       ping=log, boards=BOARDS, routers=ROUTERS, polls=contradictory, build_root=self.root)
            wire, host = self.root / "tap", self.root / "ping"
            wire.write_bytes(data)
            host.write_text(log)
            args = [sys.executable, HERE.parent / "tools/power_cut.py", wire, str(HOST), str(PEER),
                    "--macs", *MACS, "--routers", *map(str, ROUTERS), "--boards", *BOARDS, "--polls", self.path,
                    "--build-root", self.root, "--count", "233", "--size", str(size), "--cut-ns", str(self.cut),
                    "--ping", host]
            report = subprocess.check_output(args, text=True)
            self.assertEqual(json.loads(report), result)
            for private in ("fd01:", "fe80:", str(self.root), MACS[1], str(BASE)):
                self.assertNotIn(private, report)
            self.assertEqual(subprocess.run([*args, "--promotion-start-ns", "1"], capture_output=True).returncode, 2)

    def test_transport_coverage_across_promotion(self):
        for boards in (BOARDS, BOARDS[::-1]):
            with self.subTest(boards=boards), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                console = Console(root, boards)
                path = root / "polls"
                collect(path, boards, console.exchange, 240, clock=console)
                lines = path.read_text().splitlines()

                def check(records):
                    return review(records, boards, root, False, HOST, PEER, self.cut)[4]["health"]

                health = check(lines)
                self.assertEqual(health["rcp_intervals"], 1)
                self.assertEqual(health["usb_intervals"], int(boards[1] == "p4"))
                fields = [r" rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"]
                if boards[1] == "p4":
                    fields.append(r" usb_ready=1(?: usb_\w+=\d+)+")
                for pattern in fields:
                    for indexes in ((2,), (-2,), (2, -2)):
                        changed = lines.copy()
                        for i in indexes:
                            changed[i], n = re.subn(pattern, "", changed[i])
                            self.assertEqual(n, 1)
                        with self.subTest(pattern=pattern, indexes=indexes), self.assertRaises(ValueError):
                            check(changed)

    def test_boot_id_matches_capabilities(self):
        for tagged in (BOARDS, BOARDS[:1], BOARDS[1:]):
            with self.subTest(tagged=tagged), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                console = Console(root, tagged=tagged)
                path = root / "polls"
                collect(path, BOARDS, console.exchange, 240, clock=console)
                lines = path.read_text().splitlines()

                def check(rows):
                    return review(rows, BOARDS, root, False, HOST, PEER, self.cut)[4]

                result = check(lines)
                for board, key in zip(BOARDS, ("departing_boot_id_checked", "survivor_boot_id_checked")):
                    self.assertEqual(result[key], board in tagged)
                    marker = boot_line(board).strip()
                    self.assertNotIn(marker.split("=")[1], json.dumps(result))
                    rows = list(map(json.loads, lines))
                    for row in rows:
                        if row["board"] == board and row["command"] == "lab status":
                            if board in tagged:
                                row["reply"] = row["reply"].replace(marker + "\n", "")
                            else:
                                row["reply"] = row["reply"].replace("routes ready", marker + "\nroutes ready")
                    with self.assertRaisesRegex(ValueError, "boot ID"):
                        check(map(json.dumps, rows))

    def test_survivor_boot_spans_election(self):
        for boards in (BOARDS, BOARDS[::-1]):
            with self.subTest(boards=boards), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                console = Console(root, boards, tagged=boards)
                path = root / "polls"
                collect(path, boards, console.exchange, 240, clock=console)
                lines = path.read_text().splitlines()
                marker = boot_line(boards[1]).strip()
                changed = boot_line(boards[1], True).strip()
                for bad in ("", boot_line(boards[0]), boot_line(boards[1]) * 2):
                    altered = lines.copy()
                    row = json.loads(altered[self.change])
                    row["reply"] = row["reply"].replace(boot_line(boards[1]), bad)
                    altered[self.change] = json.dumps(row)
                    with self.subTest(bad=bad), self.assertRaises(ValueError):
                        review(altered, boards, root, False, HOST, PEER, self.cut)
                for indexes in ([1], [self.change-1], [self.change], [-1], range(self.change, len(lines))):
                    altered = lines.copy()
                    for i in indexes:
                        altered[i] = altered[i].replace(marker, changed)
                    with self.subTest(indexes=indexes), self.assertRaisesRegex(ValueError, "router identity"):
                        review(altered, boards, root, False, HOST, PEER, self.cut)

    def test_counter_crossing(self):
        for index, old, new in ((self.change-1, "0", "1"), (self.change, "1", "0")):
            lines = self.lines.copy()
            lines[index] = lines[index].replace("promotions=" + old, "promotions=" + new)
            self.check(lines)

    def test_queue_activity_requires_live_hold(self):
        for field, replacement in (("enqueued=1 reinjected=1", "enqueued=2 reinjected=2"),
                                   ("full=0", "full=1"), ("no_memory=0", "no_memory=1")):
            lines = [line.replace(field, replacement) if "enqueued=1" in line else line for line in self.lines]
            self.check(lines)  # Internally consistent, but only one B request by this poll.
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "queue attempts"):
                verify(BytesIO(self.tap(8)), HOST, PEER, MACS, 233, 8, self.cut,
                       ping=ping(8, [None if r == "-" else 25 for r in self.replies]),
                       boards=BOARDS, routers=ROUTERS, polls=lines, build_root=self.root)
        lines = self.lines.copy()
        for i in range(4, self.change + 1):
            lines[i] = lines[i].replace("enqueued=0 reinjected=0", "enqueued=1 reinjected=1")
        with self.assertRaisesRegex(ValueError, "before promotion"):
            self.check(lines)
        for age in (2999, 3000):
            lines = [line.replace("max_wait_ms=100", f"max_wait_ms={age}") for line in self.lines]
            if age == 2999:
                self.check(lines)
            else:
                with self.assertRaisesRegex(ValueError, "queue residence"):
                    self.check(lines)

    def test_reinjection_age_needs_an_early_enough_request(self):
        def replay(lines):
            return verify(BytesIO(self.tap(8)), HOST, PEER, MACS, 233, 8, self.cut,
                          ping=ping(8, [None if r == "-" else 25 for r in self.replies]),
                          boards=BOARDS, routers=ROUTERS, polls=lines, build_root=self.root)

        # The only eligible request reached B at 158 s. The first poll
        # showing reinjection ended at 158.4 s, plus 100 ms clock tolerance.
        for age in (500, 501, 502, 2999):
            lines = [line.replace("max_wait_ms=100", f"max_wait_ms={age}") for line in self.lines]
            with self.subTest(age=age):
                if age <= 501:  # One millisecond of tick rounding.
                    replay(lines)
                else:
                    with self.assertRaisesRegex(ValueError, "queue attempts"):
                        replay(lines)
        # A lifetime maximum set before this election need not recur.
        def previous(line):
            line = re.sub(r"max_wait_ms=\d+", "max_wait_ms=2999", line)
            return re.sub(r"(enqueued|reinjected)=(\d+)", lambda m: f"{m[1]}={int(m[2])+1}", line)

        replay([previous(line) for line in self.lines])
        # A second observed increase cannot reuse the same reinjection.
        lines = self.lines.copy()
        lines[-1] = lines[-1].replace("max_wait_ms=100", "max_wait_ms=200")
        with self.assertRaisesRegex(ValueError, "missing election reinjection"):
            replay(lines)

    def test_clock_and_window(self):
        rows = list(map(json.loads, self.lines))
        for row in rows[self.change:]:
            for key in ("start", "end"):
                row[key][0] += 101 * MS
        with self.assertRaisesRegex(ValueError, "clock changed"):
            self.check(map(json.dumps, rows))
        for shift in (-10*S, 4*S):
            rows = list(map(json.loads, self.lines))
            for row in rows:
                for key in ("start", "end"):
                    row[key][0] += shift
            with self.assertRaises(ValueError):
                verify(BytesIO(self.tap(8)), HOST, PEER, MACS, 233, 8, self.cut,
                       ping=ping(8, [None if r == "-" else 25 for r in self.replies]),
                       boards=BOARDS, routers=ROUTERS, polls=map(json.dumps, rows), build_root=self.root)

    def test_inconsistent(self):
        for i, old, new in ((0, "role=leader", "role=router"), (1, "partition=17", "partition=18"),
                            (3, "rcp=test", "rcp=other"), (4, "role=router", "role=child"),
                            (self.change-2, "promotions=0", "promotions=1"),
                            (self.change, "partition=0", "partition=17"),
                            (self.change+1, "role=leader", "role=router"),
                            (-2, "mle_detached=0", "mle_detached=1"), (-2, "usb_reopens=0", "usb_reopens=1"),
                            (-1, "promotions=1", "promotions=2"), (-1, "enqueued=1", "enqueued=2")):
            lines = self.lines.copy()
            self.assertIn(old, lines[i])
            lines[i] = lines[i].replace(old, new)
            with self.subTest(i=i, field=old), self.assertRaises(ValueError):
                self.check(lines)
        for lines in (self.lines[:-2], self.lines[:10]+self.lines[15:], self.lines[:8]+self.lines[7:]):
            with self.assertRaises(ValueError):
                self.check(lines)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fleet":
        from itertools import permutations
        from btmf_fleet import verify_fleet
        root = Path(sys.argv[2]).resolve()
        builds = verify_fleet(root)
        trial = Survivor()
        with tempfile.TemporaryDirectory() as folder:
            for a, b in permutations(LABELS.values(), 2):
                lab = Console(root, (a, b), builds)
                path = Path(folder) / f"{a}-{b}"
                collect(path, (a, b), lab.exchange, 240, clock=lab)
                for size in (8, 1232):
                    result = verify(BytesIO(trial.tap(size)), HOST, PEER, MACS, 233, size, trial.cut,
                                    ping=ping(size, [None if r == "-" else 25 for r in trial.replies]),
                                    boards=(a, b), routers=ROUTERS, polls=path.read_text().splitlines(),
                                    build_root=root, btmf=True)
                    trial.assertEqual(result["sustained_start"], 172)
                    trial.assertEqual(result["survivor"]["departing_boot_id_checked"], lab.capable[a])
                    trial.assertEqual(result["survivor"]["survivor_boot_id_checked"], lab.capable[b])
        print("PASS  24 simulated guarded power cuts using four retained Backbone TMF builds")
    else:
        unittest.main()
