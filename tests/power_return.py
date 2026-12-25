"""Two synthetic taps and console epochs for selected leader loss and return."""
from io import BytesIO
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
prior = run_path(str(HERE / "power_survivor.py"))
HOST, PEER, MACS, ROUTERS, BOARDS, BASE, S, MS, A, B, pcap, ping = (
    prior[name] for name in ("HOST", "PEER", "MACS", "ROUTERS", "BOARDS", "BASE", "S", "MS",
                             "A", "B", "pcap", "ping"))
from power_return import verify
from handoff_peers import BOARDS as LABELS, boot_capable, build_directory, digest
from qualify_fleet import SCOPE
fixture = run_path(str(HERE / "return_routers.py"))["fixture"]
capture = prior["cut"]["capture"]
echo = prior["cut"]["fixture"]["echo"]
advertise = prior["routes"]["advertisement"]
RETURN = BASE + 300*S - 500*MS
COUNT = 152


def evidence(root, pair=BOARDS, builds=None):
    return fixture(root, pair, builds)


def train(size, *, missing=(), survivor_only=False, count=COUNT):
    rows = {"b": (BASE + 255*S, advertise(B)), "a": (RETURN + 30500*MS, advertise(A))}
    for i in range(count):
        start = BASE + (260 + i)*S
        data = pack("!II", start//S, 0) + bytes(size-8)
        for reply, transition in enumerate((90, 100)):
            if reply and i in missing:
                continue
            gateway = B if survivor_only or i < transition else A
            rows[i, reply] = start + reply*25*MS, echo(i, reply, gateway=gateway, data=data)
    return rows


def premature_return(size, polls):
    # Move A's boot later and swap two egress paths. The RIO, final
    # roles, all packet totals and host timings stay unchanged.
    lines = polls.copy()
    lines[4] = lines[4].replace("_s=130", "_s=120").replace("02m10s", "02m00s")
    rows = train(size)
    for seq, old, new in ((40, B, A), (100, A, B)):
        stamp, frame = rows[seq, 1]
        rows[seq, 1] = stamp, frame.replace(old, new, 1)
    return rows, lines


def log(size, *, missing=(), count=COUNT):
    text = capture(size, BASE//S % 86400 - 43200 + 260, [None if i in missing else 25 for i in range(count)])
    return text.replace("fd01::1", str(HOST)).replace("fd02::2", str(PEER)).replace("hlim=254", "hlim=62")


def replay(root, lines, pair=BOARDS, size=8, btmf=False, *, rows=None, **overrides):
    trial = prior["Survivor"]()
    options = dict(host=HOST, peer=PEER, macs=MACS, boards=pair, routers=ROUTERS, size=size,
                   cut_count=233, count=COUNT, cut_ns=trial.cut, return_ns=RETURN,
                   cut_ping=ping(size, [None if r == "-" else 25 for r in trial.replies]),
                   ping=log(size), cut_polls=lines[0], polls=lines[1], build_root=root, btmf=btmf)
    options.update(overrides)
    return verify(BytesIO(trial.tap(size)), BytesIO(pcap(train(size) if rows is None else rows)), **options)


def candidate(root):
    fixtures = run_path(str(HERE / "handoff_peers.py"))
    builds = {}
    for board in LABELS.values():
        if not (root / build_directory(board)).exists():
            fixtures["fixture_build"](root, board)
        build = root / build_directory(board, True)
        (root / build_directory(board)).rename(build)
        (build / "CMakeCache.txt").write_text(fixtures["profile"](board, True))
        elf = build / "open_br_ping.elf"
        marker = "p4" if board == "p4" else "uart"
        elf.write_bytes(elf.read_bytes() + f"{marker}_boot_id=%016llx\n\x00boot_check=match\x00".encode()
                        + b"req_seq\0reply_seq\0req_ms\0reply_ms\0")
        builds[board] = digest(elf)
    report = root / "build-fleet-qualification/report.json"
    report.parent.mkdir()
    report.write_text(json.dumps(dict(scope=SCOPE, checkout=dict(dirty=False, commit="a"*40),
        builds=[dict(board=k, profile="btmf", layout="factory", app_elf_sha256=v) for k, v in builds.items()])))
    pin = digest(report)
    return builds, pin


class Return(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lines = evidence(self.root)

    def test_selected_candidate(self):
        builds, pin = candidate(self.root)
        for pair in (BOARDS, BOARDS[::-1]):
            lines = fixture(self.root, pair, builds, report_sha256=pin)
            def check(data, selected=pin):
                return replay(self.root, data, pair, btmf=True, require_round_trip=True, report_sha256=selected)
            result = check(lines)["cut"]
            self.assertTrue(result["boot_profile_checked"])
            self.assertEqual((result["departing"], result["surviving"]), pair)
            self.assertEqual(result["candidate"]["app_elf_sha256"], builds)
            for phase, records in enumerate(lines):
                for index, line in enumerate(records):
                    row = json.loads(line)
                    if row["command"] != "lab health":
                        continue
                    fresh = row["board"] == pair[0]
                    pattern = r" req_ms=- reply_ms=-" if fresh else r" req_ms=[0-9a-f]{128} reply_ms=[0-9a-f]{128}"
                    reply, count = re.subn(pattern, "", row["reply"])
                    self.assertEqual(count, 1)
                    bad = [part.copy() for part in lines]
                    bad[phase][index] = json.dumps(dict(row, reply=reply))
                    with self.subTest(board=row["board"], phase=phase, index=index), self.assertRaises(ValueError):
                        check(bad)
                    if not fresh:
                        bad[phase][index] = line.replace("req_ms=00000064", "req_ms=00000063")
                        self.assertNotEqual(bad[phase][index], line)
                        with self.subTest(tick=(phase, index)), self.assertRaisesRegex(ValueError, "echo timestamps changed"):
                            check(bad)
            with self.assertRaises(ValueError):
                check(lines, "0"*64)
            with self.assertRaises(ValueError):
                check((lines[0][2:], lines[1]))
            for i, old, new in ((1, "boot_check=match", "boot_check=unverified"),
                                (1, "lab boot check", "lab boot save auto"),
                                (0, "role=leader", "role=router"), (0, "partition=17", "partition=18"),
                                (0, "boot_id=", "boot_id=f"), (3, "role=router", "role=leader")):
                changed = list(lines[0])
                self.assertIn(old, changed[i])
                changed[i] = changed[i].replace(old, new)
                with self.subTest(board=pair[0], field=old), self.assertRaises(ValueError):
                    check((changed, lines[1]))
            # A failed opening must never signal the host probe launcher.
            console = prior["Console"](self.root, pair, builds)
            def stale(board, command):
                if command == "lab boot check":
                    console.t += 100*MS
                    return "boot_check=unverified"
                return console.exchange(board, command)
            with self.assertRaisesRegex(ValueError, "unverified next boot"):
                prior["collect"](self.root / pair[0], pair, stale, 240, clock=console, builds=self.root,
                                 report_sha256=pin, ready=self.fail)
            console = prior["Console"](self.root, pair, builds)
            def untimed(board, command):
                if command == "lab boot check":
                    console.t += 100*MS
                    return "boot_check=match\n"
                return re.sub(r" req_ms=\w+ reply_ms=\w+", "", console.exchange(board, command))
            with self.assertRaisesRegex(ValueError, "echo history disagrees with image"):
                prior["collect"](self.root / (pair[0] + "-untimed"), pair, untimed, 240, clock=console,
                                 builds=self.root, report_sha256=pin, ready=self.fail)

    def test_both_paths(self):
        for size in (8, 1232):
            result = replay(self.root, self.lines, size=size, require_round_trip=True)
            self.assertEqual(result["cut"]["sustained_start"], 172)
            self.assertEqual(result["recovery"]["paths"], {"survivor->survivor": 90,
                             "returning->survivor": 10, "returning->returning": 52})
            self.assertEqual(result["recovery"]["first_returning_request_after_positive"],
                             dict(seq=90, after_positive_ns=20*S, reply="survivor", rtt_ns=25*MS))
            self.assertEqual(result["recovery"]["first_returning_round_trip_sent_after_power_ns"], 60500*MS)
            self.assertEqual(result["recovery"]["final_success_span_ns"], 80*S)
            self.assertEqual(result["route_coverage"]["first_positive_after_return_ns"], 30500*MS)
            self.assertEqual(result["recovery"]["missing"], [])
            self.assertFalse(result["console"]["returning_boot_id_checked"])
            self.assertFalse(result["console"]["survivor_boot_id_checked"])
            for secret in (str(HOST), str(PEER), str(BASE), str(self.root), *MACS, *map(str, ROUTERS)):
                self.assertNotIn(secret, json.dumps(result))

    def test_boots(self):
        # Bind synthetic firmware to the real format strings. Cover both
        # directions so a P4 restart and a UART restart are each observed.
        for pair in (BOARDS, BOARDS[::-1]):
            with self.subTest(pair=pair), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                lines = fixture(root, pair, tagged=pair)
                report = replay(root, lines, pair)
                self.assertTrue(report["console"]["returning_boot_id_checked"])
                self.assertTrue(report["console"]["survivor_boot_id_checked"])
                original, survivor = (prior["boot_line"](board) for board in pair)
                returned = prior["boot_line"](pair[0], True)
                for marker in (original, survivor, returned):
                    self.assertNotIn(marker.strip().split("=")[1], json.dumps(report))
                for phase, index in ((0, 0), (0, 1), (0, 80), (0, -1), (1, 0), (1, 3), (1, 5)):
                    row = json.loads(lines[phase][index])
                    marker = survivor if row["board"] == pair[1] else (returned if phase else original)
                    self.assertIn(marker, row["reply"])
                    changed = prior["boot_line"](row["board"], marker != returned)
                    for replacement in ("", changed):
                        bad = [rows.copy() for rows in lines]
                        bad[phase][index] = json.dumps(dict(row, reply=row["reply"].replace(marker, replacement)))
                        with self.subTest(phase=phase, index=index, removed=not replacement), self.assertRaises(ValueError):
                            replay(root, bad, pair)
                # A reboot in the unobserved window still invalidates B,
                # even with internally consistent observations on each side.
                later = [line.replace(survivor.strip(), prior["boot_line"](pair[1], True).strip())
                         for line in lines[1]]
                with self.assertRaises(ValueError):
                    replay(root, (lines[0], later), pair)

    def test_short_or_inconsistent(self):
        for kwargs in (dict(return_ns=RETURN-12*S), dict(return_ns=RETURN+S//2),
                       dict(count=131, rows=train(8, count=131), ping=log(8, count=131)),
                       dict(rows=train(8, survivor_only=True)), dict(cut_polls=self.lines[0][:-1]),
                       dict(ping=log(8).replace("hlim=62", "hlim=63", 1)),
                       dict(rows=train(8, missing=(95,))), dict(cut_ping=log(8))):
            with self.subTest(fields=list(kwargs)), self.assertRaises(ValueError):
                replay(self.root, self.lines, **kwargs)

    def test_overlap_and_vlan(self):
        rows = train(8)
        rows["early"] = BASE+200*S, advertise(B)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            replay(self.root, self.lines, rows=rows)
        tagged = {key: (stamp, frame[:12]+bytes.fromhex("81000001")+frame[12:])
                  for key, (stamp, frame) in train(8).items()}
        with self.assertRaisesRegex(ValueError, "VLAN"):
            replay(self.root, self.lines, rows=tagged)

    def test_survivor_only(self):
        lines = self.lines[1].copy()
        lines[3] = lines[3].replace("requests=62 replies=52", "requests=0 replies=0")
        lines[5] = lines[5].replace("requests=272 replies=307", "requests=334 replies=359")
        opts = dict(rows=train(8, survivor_only=True), polls=lines)
        report = replay(self.root, self.lines, **opts)
        self.assertIsNone(report["recovery"]["first_returning_request_after_positive"])
        self.assertIsNone(report["recovery"]["first_returning_round_trip_sent_after_power_ns"])
        with self.assertRaisesRegex(ValueError, "no complete round trip"):
            replay(self.root, self.lines, require_round_trip=True, **opts)

    def test_intermediate_loss(self):
        opts = dict(rows=train(8, missing=(50,)), ping=log(8, missing=(50,)))
        report = replay(self.root, self.lines, **opts)
        self.assertEqual(report["recovery"]["missing"], [50])
        self.assertEqual(report["recovery"]["max_reply_gap_ns"], 2*S)
        for index in (12, 110):
            with self.assertRaises(ValueError):
                replay(self.root, self.lines, rows=train(8, missing=(index,)), ping=log(8, missing=(index,)))

    def test_first_transmission_after_boot(self):
        for size in (8, 1232):
            rows, lines = premature_return(size, self.lines[1])
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "first transmission"):
                replay(self.root, self.lines, size=size, rows=rows, polls=lines, require_round_trip=True)

        earliest = json.loads(lines[4])["start"][0] - 100*MS - 121*S
        self.assertEqual(earliest - RETURN, 9800*MS)
        # Link-layer traffic may precede the first positive RIO. With
        # floored seconds the earliest boot boundary itself is excluded.
        rows = train(8)
        frame = B + A + b"\x08\x06" + bytes(46)
        for offset in (-1, 0, 1):
            rows["early"] = earliest + offset, frame
            if offset <= 0:
                with self.assertRaisesRegex(ValueError, "first transmission"):
                    replay(self.root, self.lines, rows=rows, polls=lines)
            else:
                result = replay(self.root, self.lines, rows=rows, polls=lines)
                self.assertEqual(result["recovery"]["first_transmission_after_power_ns"], 9800*MS + 1)

        # A stale neighbor entry can still direct a lost request to
        # the unbooted board. Only its own transmissions prove activity.
        rows = train(8, missing=(40,))
        stamp, frame = rows[40, 0]
        rows[40, 0] = stamp, frame.replace(B, A, 1)
        lines[5] = lines[5].replace("requests=272 replies=307", "requests=271 replies=306")
        result = replay(self.root, self.lines, rows=rows, polls=lines, ping=log(8, missing=(40,)))
        self.assertEqual(result["recovery"]["first_transmission_after_power_ns"], 30500*MS)
        self.assertEqual(result["recovery"]["returning_before_or_at_first_positive"]["requests"], [40])

    def test_early_returning_traffic(self):
        # The tap sees a lost request to A, an asymmetric reply via A,
        # and a full A round trip whose request ties the first RIO.
        lines = self.lines[1].copy()
        lines[3] = lines[3].replace("requests=62 replies=52", "requests=1 replies=2")
        lines[5] = lines[5].replace("requests=272 replies=307", "requests=332 replies=356")
        rows = train(8, missing=(50,), survivor_only=True)
        for index in ((50, 0), (55, 1), (70, 0), (70, 1)):
            stamp, frame = rows[index]
            rows[index] = stamp, frame.replace(B, A, 1)
        opts = dict(rows=rows, polls=lines, ping=log(8, missing=(50,)))
        result = replay(self.root, self.lines, **opts)["recovery"]
        self.assertEqual(result["returning_before_or_at_first_positive"],
                         dict(requests=[50, 70], replies=[55]))
        self.assertEqual(result["missing"], [50])
        self.assertIsNone(result["first_returning_request_after_positive"])
        # With loss on the first request after the RIO, a later success
        # cannot erase the initial attempt or imply receipt at A.
        lost = train(8, missing=(80,), survivor_only=True)
        for index in ((55, 1), (80, 0), (85, 0), (85, 1)):
            stamp, frame = lost[index]
            lost[index] = stamp, frame.replace(B, A, 1)
        diagnostic = replay(self.root, self.lines, rows=lost, polls=lines, ping=log(8, missing=(80,)),
                            require_round_trip=True)["recovery"]
        self.assertEqual(diagnostic["first_returning_request_after_positive"],
                         dict(seq=80, after_positive_ns=10*S, reply=None, rtt_ns=None))
        self.assertEqual(diagnostic["first_returning_round_trip_sent_after_power_ns"], 45500*MS)
        self.assertIsNone(result["first_returning_round_trip_sent_after_power_ns"])
        with self.assertRaisesRegex(ValueError, "no complete round trip"):
            replay(self.root, self.lines, require_round_trip=True, **opts)
        positive, advertisement = rows["a"]
        rows["a"] = positive + 25*MS, advertisement
        result = replay(self.root, self.lines, **opts)["recovery"]
        self.assertEqual(result["returning_before_or_at_first_positive"],
                         dict(requests=[50, 70], replies=[55, 70]))
        self.assertIsNone(result["first_returning_round_trip_sent_after_power_ns"])
        # A first advertisement one nanosecond earlier qualifies the
        # same round trip. The earlier observations remain diagnostic.
        rows["a"] = positive - 1, advertisement
        result = replay(self.root, self.lines, require_round_trip=True, **opts)["recovery"]
        self.assertEqual(result["first_returning_request_after_positive"],
                         dict(seq=70, after_positive_ns=1, reply="returning", rtt_ns=25*MS))
        self.assertEqual(result["first_returning_round_trip_sent_after_power_ns"], 30500*MS)
        self.assertEqual(result["returning_before_or_at_first_positive"], dict(requests=[50], replies=[55]))
        lines[3] = lines[3].replace("replies=2", "replies=1")
        with self.assertRaisesRegex(ValueError, "gateway counters"):
            replay(self.root, self.lines, **opts)

    def test_ip_bounds(self):
        # Require enough completions on the actual request and reply
        # routers, excluding B's traffic between the two captures.
        for phase, index, field, original, minimum in (
                (0, -2, "ip_rx_ok", 239, 208),
                (1, 2, "ip_tx_ok", 434, 343), (1, 2, "ip_rx_ok", 434, 353),
                (1, 4, "ip_tx_ok", 70, 62), (1, 4, "ip_rx_ok", 60, 52)):
            for offset in (0, -1):
                rows = [list(log) for log in self.lines]
                marker = f"{field}={original} "
                self.assertIn(marker, rows[phase][index])
                rows[phase][index] = rows[phase][index].replace(marker, f"{field}={minimum+offset} ")
                with self.subTest(phase=phase, index=index, field=field, offset=offset):
                    if offset:
                        with self.assertRaisesRegex(ValueError, "Thread traffic"):
                            replay(self.root, rows)
                    else:
                        replay(self.root, rows)

    def test_cli(self):
        trial = prior["Survivor"]()
        files = {"cut": trial.tap(8), "return": pcap(train(8)), "ping": log(8).encode(),
                 "before": ping(8, [None if r == "-" else 25 for r in trial.replies]).encode(),
                 "initial": "\n".join(self.lines[0]).encode(), "later": "\n".join(self.lines[1]).encode()}
        for name, data in files.items():
            (self.root / name).write_bytes(data)
        args = [sys.executable, HERE.parent / "tools/power_return.py", "cut", "return", str(HOST), str(PEER),
                "--macs", *MACS, "--boards", *BOARDS, "--routers", *map(str, ROUTERS), "--size", "8",
                "--cut-count", "233", "--count", str(COUNT), "--cut-ns", str(trial.cut),
                "--return-ns", str(RETURN), "--cut-ping", "before", "--ping", "ping", "--cut-polls",
                "initial", "--polls", "later", "--build-root", self.root, "--require-round-trip"]
        result = subprocess.check_output(args, cwd=self.root)
        self.assertEqual(json.loads(result), replay(self.root, self.lines))
        (self.root / "initial").write_bytes(files["later"])
        bad = subprocess.run(args, cwd=self.root, capture_output=True)
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(bad.stdout)
        self.assertNotIn(str(HOST).encode(), bad.stderr)


if __name__ == "__main__":
    if len(sys.argv) in (3, 5) and sys.argv[1] == "--fleet":
        from btmf_fleet import verify_fleet
        root = Path(sys.argv[2]).resolve()
        builds = verify_fleet(root)
        selected = {}
        if len(sys.argv) == 5:
            assert sys.argv[3] == "--report-sha256"
            selected["report_sha256"] = sys.argv[4]
        for pair in permutations(LABELS.values(), 2):
            lines = fixture(root, pair, builds, **selected)
            for size in (8, 1232):
                report = replay(root, lines, pair, size, True, require_round_trip=True, **selected)
                if selected:
                    assert report["cut"]["candidate"]["app_elf_sha256"] == builds
                    assert report["cut"]["boot_profile_checked"]
                assert report["recovery"]["replies"] == COUNT
                for key, board in zip(("returning", "survivor"), pair):
                    assert report["console"][key + "_boot_id_checked"] == boot_capable(root, board, True)
        print("PASS  24 simulated leader cuts and automatic returns across four retained builds")
    else:
        unittest.main()
