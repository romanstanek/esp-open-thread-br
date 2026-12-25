"""End-to-end discovery replay with synthetic command replies, counters and Ethernet frames."""
from hashlib import sha256
import importlib.util
from ipaddress import IPv6Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_mdns_pcap import ARP, frame, header, record
# Test modules share basenames with the tools on sys.path.


def fixture(name):
    spec = importlib.util.spec_from_file_location("fixture_" + name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


import split_trial as trial
from discovery_trial import QUERY
from split_thread import SERVICE
pub = fixture("split_publishers")
registration = fixture("split_registration")
wire = fixture("split_wire")
links = ["fe80::1", "fe80::2"]
browser = "fe80::3"
routers = [(*row[:-1], str(peer)) for row, peer in zip(wire.ROUTERS, pub.PEERS)]
BRACKET = [(board, command) for board in trial.GATEWAYS + trial.OBSERVERS
           for command in ("lab group status", "lab status")]


def probe(sec, source=browser, mac=3, query=QUERY):
    data = bytearray(frame(query, IPv6Address(source)))
    data[11] = mac
    return record(data, sec=sec)


class Console:
    def __init__(self):
        self.ok = [8, 11]
        self.local = [3, 4]
        self.replies, _ = registration.fixture()

    def exchange(self, board, command):
        if command in ("lab group status", "lab status"):
            return self.replies[board, command]
        if board in trial.GATEWAYS:
            i = trial.GATEWAYS.index(board)
            if command == "ot ipaddr mleid":
                return f"{pub.SERVERS[i]}\nDone"
            assert command == "lab srp status"
            on = int(self.phase in ("both", "restored", "withdrawn"))
            bound = int(self.phase != "local")
            opened = int(self.phase != "local") + int(self.phase in ("restored", "withdrawn"))
            live = int(i == 0 or self.phase != "withdrawn")
            traffic = 10 * (opened + int(self.phase == "withdrawn")) + i
            return f"""srp state=running owned=1 port={53531+i} mode=unicast hosts={live} services={live}
dnssd_success={self.ok[i]} dnssd_srp={self.local[i]} dnssd_name_error=0 dnssd_failure=0
mdns enabled={on} owned={on} bound={bound} listening={on} tx_multicast={traffic} tx_unicast=0 tx_dropped=0 rx={traffic} rx_dropped=0 open_failed=0
mdns_lwip bound={bound} open={on} socket={on} opened={opened} open_failed=0 tx={traffic} tx_dropped=0 rx={traffic} rx_dropped=0 stale=0 stops=0 released={1-on}
mdns_required=0"""
        if command == "ot ipaddr -v":
            return f"{pub.PEERS[trial.OBSERVERS.index(board)]} origin:slaac plen:64 preferred:1 valid:1\nDone"
        words = command.split()
        assert words[:2] == ["ot", "dns"] and words[-3] == SERVICE and words[-1] == "53"
        i = pub.SERVERS.index(IPv6Address(words[-2]))
        self.ok[i] += 1
        own = ("desk", "lamp")[i] if self.phase != "withdrawn" or not i else None
        if words[2] == "browse":
            response = f"DNS browse response for {SERVICE}\n"
            if self.phase in ("both", "restored"):
                self.local[i] += 1
                return response + "desk\nlamp\nDone"
            label = own or "desk"
            response += label + "\n"
        else:
            assert words[2] == "servicehost"
            label = words[3]
            response = f"DNS service resolution response for {label} for service {SERVICE}\n"
        self.local[i] += int(label == own)
        j = ("desk", "lamp").index(label)
        host = ("left", "right")[j]
        return response + f"""Port:{12345+j}, Priority:0, Weight:0, TTL:8
Host:{host}.default.service.arpa.
HostAddress:{pub.PEERS[j]} TTL:8
TXT:[v=3{j+1}] TTL:8
Done"""


def withdrawal(first=230, ttl=60):
    left, right = routers
    packet = wire.publication
    return (header() + probe(49) + packet(left, second=50) + packet(right, second=50, ttl=ttl)
            + probe(51) + packet(right, (0,), ttl=0, second=52)
            + probe(first) + packet(left, second=first+1) + probe(first+3))


def generate(root, console, build=None):
    directory = root / "registration"
    directory.mkdir()
    for board, old in pub.DIGESTS.items():
        evidence = pub.sample(board)
        if build:
            folder = trial.split_publishers.build_directory(board, btmf=True)
            digest = sha256((build / folder / "open_br_ping.elf").read_bytes()).hexdigest()
            key = board, "lab status"
            evidence = evidence.replace(old, digest)
            console.replies[key] = console.replies[key].replace(old, digest)
            if not trial.split_publishers.boot_capable(build, board, True):
                marker = pub.boot_line(board).strip() + "\n"
                evidence = evidence.replace(marker, "")
                console.replies[key] = console.replies[key].replace(marker, "")
        (directory / (board + ".log")).write_text(evidence)
    for phase, sec in zip(trial.PHASES, (10, 20, 30, 40, 240)):
        console.phase = phase
        with patch.object(trial.time, "time_ns", side_effect=iter(range(sec*10**9, sec*10**9+500))):
            trial.collect(root, phase, pub.SERVERS, pub.PEERS, build or root, console.exchange)
    left, right = routers
    packet = wire.publication
    (root / "both.pcap").write_bytes(header() + probe(18) + packet(left, second=19) + packet(right, second=20))
    (root / "disabled.pcap").write_bytes(header() + probe(27) + probe(31))
    (root / "restored.pcap").write_bytes(header() + probe(38) + packet(left, second=39)
        + packet(right, second=39) + probe(42))
    (root / "withdrawal.pcap").write_bytes(withdrawal())


class Replay(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ports = patch.object(trial, "registration", return_value={"mp10": 53531, "p4": 53532})
        self.ports.start()
        self.addCleanup(self.ports.stop)
        generate(self.root, Console())

    def verify(self):
        return trial.verify(self.root, pub.SERVERS, pub.PEERS, self.root, links, browser)

    def test_standalone_coverage(self):
        result = self.verify()
        self.assertNotIn("prewithdraw_checked", result)
        self.assertNotIn("preflight_checked", result)
        with self.assertRaisesRegex(ValueError, "missing prewithdraw"):
            trial.verify(self.root, pub.SERVERS, pub.PEERS, self.root, links, browser, require_prewithdraw=True)
        (self.root / "prewithdraw").mkdir()
        with self.assertRaisesRegex(ValueError, "missing or reused"):
            self.verify()

    def test_all_phases(self):
        result = self.verify()
        self.assertEqual(result["queries"], dict(local=8, both=12, disabled=8, restored=12, withdrawn=8))
        self.assertCountEqual(result["boot_id_checked"], pub.DIGESTS)
        for phase in trial.PHASES:
            rows = (self.root / (phase + ".jsonl")).read_text().splitlines()
            commands = [tuple(json.loads(row)[2:4]) for row in rows]
            self.assertEqual(commands[:len(BRACKET)], BRACKET)
            self.assertEqual(commands[-len(BRACKET):], BRACKET)
            for name in ("lab group status", "lab status"):
                self.assertEqual(sum(command == name for _, command in commands), 8)
        with self.assertRaises(FileExistsError):
            trial.collect(self.root, "local", pub.SERVERS, pub.PEERS, self.root, self.fail)

    def test_each_enabled_gateway_needs_fresh_traffic(self):
        for phase, interval in (("both", 1), ("restored", 2), ("withdrawn", 3)):
            path = self.root / (phase + ".jsonl")
            original = path.read_text()
            for i, board in enumerate(trial.GATEWAYS):
                for line, field in ((2, "tx_multicast"), (2, "rx"), (3, "tx"), (3, "rx")):
                    rows = list(map(json.loads, original.splitlines()))
                    row = rows[len(BRACKET)+4+i]
                    self.assertEqual(row[2:4], [board, "lab srp status"])
                    lines = row[-1].splitlines()
                    value = 10 * interval + i
                    # One TX during withdrawal cannot cover both publications.
                    prior = value - 10 + int(phase == "withdrawn" and field.startswith("tx"))
                    lines[line] = lines[line].replace(f" {field}={value} ", f" {field}={prior} ")
                    row[-1] = "\n".join(lines)
                    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
                    with self.subTest(phase=phase, board=board, line=line, field=field):
                        with self.assertRaisesRegex(ValueError, "mDNS traffic"):
                            self.verify()
            path.write_text(original)

    def test_background_traffic_can_advance_but_not_rewind(self):
        path = self.root / "withdrawn.jsonl"
        rows = list(map(json.loads, path.read_text().splitlines()))
        # P4 can still receive multicast traffic while S3 queries MP10.
        for row in rows[len(BRACKET)+6:]:
            if row[2:4] == ["p4", "lab srp status"]:
                row[-1] = row[-1].replace(" rx=31 ", " rx=34 ")
        path.write_text("".join(json.dumps(row)+"\n" for row in rows))
        self.verify()
        last = rows[-len(BRACKET)-1]
        self.assertEqual(last[2:4], ["p4", "lab srp status"])
        last[-1] = last[-1].replace(" rx=34 ", " rx=33 ")
        path.write_text("".join(json.dumps(row)+"\n" for row in rows))
        with self.assertRaisesRegex(ValueError, "mDNS traffic"):
            self.verify()

    def test_disabled_requires_release_evidence(self):
        path = self.root / "disabled.jsonl"
        original = path.read_text()
        self.assertIn(" released=1", original)
        for replacement in ("", " released=0", " released=2"):
            with self.subTest(replacement=replacement):
                path.write_text(original.replace(" released=1", replacement, 1))
                with self.assertRaises(ValueError):
                    self.verify()

    def test_counter_and_identity_failures(self):
        path = self.root / "both.jsonl"
        original = path.read_text()
        rows = [json.loads(line) for line in original.splitlines()]
        for offset, old, new in ((0, "fd00::1", "fd00::2"), (2, "fd10::1", "fd10::2"),
                                (4, "port=53531", "port=53532"), (4, "socket=1", "socket=0"),
                                (4, "released=0", "released=1"),
                                (5, "services=1", "services=0"), (7, "success=13", "success=12"),
                                (7, "dnssd_srp=8", "dnssd_srp=7"), (8, "success=15", "success=16"),
                                (8, "failure=0", "failure=1"), (6, "lamp", "desk")):
            index = len(BRACKET) + offset
            with self.subTest(index=index, old=old):
                item = rows[index]
                self.assertIn(old, item[-1])
                changed = [*item[:-1], item[-1].replace(old, new)]
                path.write_text("".join(json.dumps(r)+"\n" for r in rows[:index]+[changed]+rows[index+1:]))
                with self.assertRaises(ValueError):
                    self.verify()
        path.write_text(original + original)
        with self.assertRaises(ValueError):
            self.verify()

    def test_each_bracket_requires_idle_group_and_unicast_policy(self):
        path = self.root / "both.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]

        def reject(index, *replacement):
            changed = rows[:index] + list(replacement) + rows[index+1:]
            path.write_text("".join(json.dumps(row) + "\n" for row in changed))
            with self.assertRaises(ValueError):
                self.verify()

        for index, row in enumerate(rows):
            board, command, reply = row[2:]
            if command == "lab group status":
                with self.subTest(index=index, board=board, missing=True):
                    reject(index)
                changes = (("active=0", "active=1"), ("joined=0", "joined=1"),
                           ("pending=0", "pending=1"), ("group active=", "unknown active="))
            elif command == "lab status":
                with self.subTest(index=index, board=board, incomplete=True):
                    reject(index, [*row[:-1], reply.replace("auto_matter=0\n", "")])
                changes = (("auto_matter=0", "auto_matter=1"),
                           ("matter_remaining_ms=0", "matter_remaining_ms=1000"),
                           ("matter_peers=0", "matter_peers=1"),
                           ("manual_reverse_echo=0", "manual_reverse_echo=1"),
                           ("auto_reverse_echo=0", "auto_reverse_echo=1"),
                           ("manual_service=off", "manual_service=udp/5540"),
                           ("manual_service_reports=0", "manual_service_reports=1"))
            else:
                continue
            for before, after in changes:
                with self.subTest(index=index, board=board, field=before):
                    self.assertIn(before, reply)
                    reject(index, [*row[:-1], reply.replace(before, after)])

    def test_permission_history_across_phases(self):
        path = self.root / "restored.jsonl"
        original = path.read_text()
        for old, new in (("matter_grants=3", "matter_grants=4"), ("queued=9", "queued=10"),
                         ("service_requests=19", "service_requests=0"), ("reverse_replies=7", "reverse_replies=8")):
            # Change both brackets together to defeat a within-phase-only comparison.
            self.assertEqual(original.count(old), 8)
            path.write_text(original.replace(old, new))
            with self.subTest(field=old), self.assertRaisesRegex(ValueError, "forwarding changed"):
                self.verify()
        path.write_text(original.replace("lab enabled=1 requests=", "lab enabled=1 requests=1"))
        self.verify()

    def test_status_identity(self):
        path = self.root / "both.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for index, row in enumerate(rows):
            if row[3] != "lab status":
                continue
            board = rows[index][2]
            reply = rows[index][-1]
            marker = pub.boot_line(board).strip()
            self.assertIn(marker, reply)
            changed = marker.partition("=")[0] + "=" + "f" * 16
            for new in (changed + "\n", ""):
                rows[index][-1] = reply.replace(marker + "\n", new)
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                with self.subTest(index=index, board=board, new=new):
                    with self.assertRaisesRegex(ValueError, "topology changed|boot ID"):
                        self.verify()
            rows[index][-1] = reply.replace("baud=460800", "baud=115200")
            self.assertNotEqual(rows[index][-1], reply)
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.subTest(index=index, board=board, transport=True), self.assertRaises(ValueError):
                self.verify()
            rows[index][-1] = reply
        # Stable brackets alone would miss a restart before the first phase.
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.verify()
        for board in trial.GATEWAYS + trial.OBSERVERS:
            log = self.root / "registration" / (board + ".log")
            original = log.read_text()
            marker = pub.boot_line(board).strip()
            log.write_text(original.replace(marker, marker.partition("=")[0] + "=" + "e" * 16))
            with self.subTest(registration=board), self.assertRaisesRegex(ValueError, "topology changed|boot ID"):
                self.verify()
            log.write_text(original)

    def test_restart_and_clock(self):
        path = self.root / "restored.jsonl"
        original = path.read_text()
        for change in ("opened=1", "opened=3"):
            path.write_text(original.replace("opened=2", change))
            with self.assertRaisesRegex(ValueError, "between phases"):
                self.verify()
        path.write_text(original.replace("40000000", "30000000"))
        with self.assertRaises(ValueError):
            self.verify()

    def test_follow_mode_and_unexpected_reopen(self):
        for phase in trial.PHASES:
            path = self.root / (phase + ".jsonl")
            original = path.read_text()
            rows = [json.loads(line) for line in original.splitlines()]
            for offset in (4, 5, 7, 8):  # both gateway baselines and their first query snapshots
                index = len(BRACKET) + offset
                reply = rows[index][-1]
                self.assertEqual(rows[index][-2], "lab srp status")
                for extra in ("mdns_follow=1 pending=0", "mdns_follow=1 pending=1", "lab srp mdns follow"):
                    rows[index][-1] = reply + "\n" + extra
                    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                    with self.subTest(phase=phase, index=index, extra=extra), self.assertRaises(ValueError):
                        self.verify()
                rows[index][-1] = reply
            if phase == "both":
                # Follow may already have been turned off again by the next
                # poll. Its extra socket open must still invalidate the trial.
                row = rows[len(BRACKET) + 7]
                row[-1] = row[-1].replace("opened=1", "opened=2")
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                with self.assertRaisesRegex(ValueError, "session changed"):
                    self.verify()
            path.write_text(original)

    def test_initial_browser(self):
        path = self.root / "both.pcap"
        saved = path.read_bytes()
        for replacement in (b"", probe(18, mac=4), probe(18, source="fe80::4", mac=4),
                            probe(18) + probe(18, source="fe80::4", mac=4)):
            path.write_bytes(saved.replace(probe(18), replacement))
            with self.subTest(replacement=len(replacement)), self.assertRaises(ValueError):
                self.verify()

    def test_proxy_control_captures(self):
        left, right = routers
        packet = wire.publication
        answers = packet(left, second=39) + packet(right, second=39)
        for phase in ("disabled", "restored"):
            path = self.root / (phase + ".pcap")
            original = path.read_bytes()
            path.unlink()
            with self.subTest(phase=phase, case="missing"), self.assertRaises((OSError, ValueError)):
                self.verify()
            first, last, replies = (27, 31, b"") if phase == "disabled" else (38, 42, answers)
            bad = {
                "early non-IP frame": record(ARP, sec=1) + probe(first) + replies + probe(last),
                "missing second query": probe(first) + replies,
                "competing browser": probe(first) + probe(first, source="fe80::4", mac=4) + replies + probe(last),
                "different source": probe(first) + replies + probe(last, source="fe80::4"),
                "different browser": probe(first, mac=4) + replies + probe(last, mac=4),
                "different query": probe(first) + replies + probe(last, query=QUERY.replace(b"_demo", b"_test")),
                "extra query": probe(first) + replies + probe(last-1) + probe(last),
                "short window": probe(first) + replies + probe(first+1),
                "long window": probe(first) + replies + probe(first+11),
            }
            if phase == "disabled":
                bad.update({
                    "active proxy": probe(27) + packet(right, second=28) + probe(31),
                    "partial record": probe(27) + packet(left, (0,), second=29) + probe(31),
                    "early capture": probe(19) + probe(23),
                    "late capture": probe(37) + probe(41),
                })
            else:
                changed = bytearray(answers)
                changed[16 + 11] = 7
                bad.update({
                    "changed gateway MAC": probe(38) + changed + probe(42),
                    "no responses": probe(38) + probe(42),
                    "only one gateway": probe(38) + packet(left, second=39) + probe(42),
                    "missing AAAA": probe(38) + packet(left, second=39)
                        + packet(right, (0, 1, 2), second=39) + probe(42),
                    "late reply": probe(38) + packet(left, second=39) + packet(right, second=41) + probe(42),
                    "tied answer": probe(38) + packet(left, second=39) + packet(right, second=40) + probe(40),
                    "expired before repeat": probe(38) + packet(left, second=39)
                        + packet(right, ttl=3, second=39) + probe(42),
                    "pre-query only": answers + probe(40) + probe(44),
                    "overlap withdrawal": probe(46) + packet(left, second=47)
                        + packet(right, second=47) + probe(50),
                })
            for case, data in bad.items():
                path.write_bytes(header() + data)
                with self.subTest(phase=phase, case=case), self.assertRaises(ValueError):
                    self.verify()
            path.write_bytes(original)

    def test_withdrawal_cache_floor(self):
        path = self.root / "withdrawal.pcap"
        # Observed records expire by 110 s. An unobserved refresh before
        # the first probe at 49 s could still be live at 49 + 180 s.
        for first in (111, 228, 229):
            path.write_bytes(withdrawal(first))
            with self.subTest(first=first), self.assertRaisesRegex(ValueError, "cache expiry"):
                self.verify()
        path.write_bytes(withdrawal(230))
        self.verify()
        # A later observed expiry still takes precedence over the floor.
        path.write_bytes(withdrawal(230, ttl=180))
        with self.assertRaisesRegex(ValueError, "cache expiry"):
            self.verify()
        path.write_bytes(withdrawal(231, ttl=180))
        self.verify()

    def test_survivor_goodbye_after_last_browse(self):
        path = self.root / "withdrawal.pcap"
        observed = path.read_bytes()
        for field in range(4):
            for dst in (browser, "ff02::fb"):
                def answer(ttl):
                    frame = bytearray(wire.publication(routers[0], (field,), second=234, ttl=ttl, dst=dst))
                    if dst == browser:
                        frame[16:22] = probe(234)[22:28]
                    return frame

                with self.subTest(field=field, dst=dst):
                    path.write_bytes(observed + answer(60))
                    self.verify()
                    path.write_bytes(observed + answer(0))
                    with self.assertRaisesRegex(ValueError, "surviving registration withdrawn"):
                        self.verify()

    def test_directed_refresh_needs_browser_mac(self):
        path = self.root / "restored.pcap"
        original = path.read_bytes()
        packet = bytearray(wire.publication(routers[0], (2,), second=43, dst=browser))
        for mac in (1, 2, 4, 3):
            packet[16:22] = probe(43, mac=mac)[22:28]
            path.write_bytes(original + packet)
            if mac == 3:
                self.verify()
            else:
                with self.subTest(mac=mac), self.assertRaisesRegex(ValueError, "browser destination"):
                    self.verify()

    def test_earlier_lamp_cache_deadline(self):
        # The floor covers earlier refreshes up to the advertised TTL limit.
        for phase, stamp in (("both", 22), ("restored", 43)):
            path = self.root / (phase + ".pcap")
            original = path.read_bytes()
            for dst in ("ff02::fb", browser):
                for ttl in (120, 180, 181):
                    refresh = wire.publication(routers[1], (3,), ttl=ttl, second=stamp, dst=dst)
                    if dst == browser:
                        # The shared fixture defaults to multicast Ethernet.
                        refresh = bytearray(refresh)
                        refresh[16:22] = probe(stamp)[22:28]  # Use the browser's source MAC as destination.
                    path.write_bytes(original + refresh)
                    with self.subTest(phase=phase, dst=dst, ttl=ttl):
                        if ttl > 180:
                            with self.assertRaisesRegex(ValueError, "TTL budget"):
                                self.verify()
                        else:
                            self.verify()
            path.write_bytes(original)

    def test_saved_withdrawal_requires_live_preflight(self):
        path = self.root / "withdrawal.pcap"
        saved = path.read_bytes()
        for missing in (probe(49), probe(51)):
            path.write_bytes(saved.replace(missing, b""))
            with self.assertRaisesRegex(ValueError, "two fresh probes"):
                self.verify()
        # Even a long enough post-expiry wait cannot authorize an
        # over-budget removal retrospectively.
        path.write_bytes(withdrawal(232, ttl=181))
        with self.assertRaisesRegex(ValueError, "TTL budget"):
            self.verify()

    def test_capture_continuity(self):
        for second, mac in ((31, 1), (20, 9)):
            first = bytearray(wire.publication(routers[0], second=second))
            first[16+11] = mac
            (self.root / "both.pcap").write_bytes(header() + probe(second-1) + first +
                                                   wire.publication(routers[1], second=second))
            with self.assertRaises(ValueError):
                self.verify()


def fleet(build):
    # Use the real build verifier, but never read private console captures.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        generate(root, Console(), build)
        cmd = [sys.executable, trial.__file__, root, *map(str, pub.SERVERS + pub.PEERS),
               *links, browser, "--build-root", build]
        output = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, check=True)
        assert sum(json.loads(output.stdout)["queries"].values()) == 48
        print("PASS  retained fleet with synthetic registration, 48 DNS queries and four LAN captures")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fleet":
        fleet(Path(sys.argv[2]))
    else:
        unittest.main()
