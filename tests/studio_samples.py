"""Exercise synthetic console sampling, peer clear and synchronized Ethernet replay offline."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from discovery_trial import GROUP, PHASES, QUERY, SECOND
from studio_samples import COMMAND, clear_peer, collect, replay
from mdns_wire import AAAA, PTR, SRV, TXT
from test_mdns_pcap import frame, header, record

reply = runpy.run_path(str(HERE / "studio_service.py"))["reply"]
fixture = runpy.run_path(str(HERE / "discovery_trial.py"))
ROUTER, BROWSER, PEER, response = (fixture[k] for k in ("ROUTER", "BROWSER", "PEER", "response"))
TIMES = [s * SECOND for s in (1, 13, 18, 23, 27, 220, 410, 416)]


HOST = 'name:"lab-node", state:Registered, addrs:auto\nDone'
STUDIO = 'instance:"studio", name:"_demo._udp", state:Registered, port:12347, priority:0, weight:0\nDone'
COMMANDS = ["ot srp client host", "ot srp client service", "ot srp client host clear", "ot srp client service"]


class Console:
    def __init__(self, grants=(27000, 117000, 207000)):
        self.grants = grants
        self.now = 28 * SECOND

    def monotonic_ns(self):
        return self.now - 20 * SECOND

    def time_ns(self):
        return self.now

    def sleep(self, seconds):
        self.now += round(seconds * SECOND)

    def exchange(self, command):
        assert command == "ot srp server service"
        self.sleep(0.1)
        grant = max(t for t in self.grants if t * 10**6 <= self.now)
        ms = grant + 180000 - self.now // 10**6
        return reply(ms if ms > 0 else "deleted", PEER)


class PeerClock(Console):
    def monotonic_ns(self):
        # Model elapsed time between logging and the next command.
        self.now += 1000
        return super().monotonic_ns()


def ethernet(expiry, shift=0, ttl=180, extra=()):
    goodbye = response(3, ttl=0)
    events = [(2, QUERY), (24, response(2, True)), (expiry, goodbye),
              (404 + shift, QUERY), (417 + shift, response(4, True)), *extra]
    for t, version in ((14, 1), (19, 2), (28, 3), (214, 3), (411 + shift, 4)):
        events.extend([(t, QUERY), (t + 1, response(version, ttl=ttl if version == 3 else None))])
    data = bytearray(header())
    for t, payload in sorted(events):
        src = BROWSER if payload == QUERY else ROUTER
        raw = bytearray(frame(payload, src, GROUP))
        raw[11] = src.packed[-1]
        data.extend(record(raw, sec=t))
    return data


class Samples(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "studio.jsonl"
        console = Console()
        collect(self.log, PEER, console.exchange, clock=console)
        self.lines = self.log.read_text().splitlines()

    def check(self, expiry, *options, shift=0, ttl=180, extra=()):
        times = TIMES[:6] + [t + shift * SECOND for t in TIMES[6:]]
        stamps = self.root / "trial.times"
        stamps.write_text("".join(f"{phase} {ns}\n" for phase, ns in zip(PHASES, times)))
        path = self.root / "trial.pcap"
        path.write_bytes(ethernet(expiry, shift, ttl, extra))
        return subprocess.run([sys.executable, HERE.parent / "tools/discovery_trial.py", "check",
                               stamps, path, *map(str, (ROUTER, BROWSER, PEER)), *options],
                              text=True, capture_output=True)

    def test_check(self):
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        result = self.check(387, "--studio-log", self.log)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)["studio"]
        self.assertEqual(info["renewals"], 2)
        self.assertEqual(info["verified_service_ttl_s"], 180)
        self.assertEqual(info["verified_server_exchanges"], len(self.lines))
        self.assertEqual(info["deletion_bracket_ms"], 1000)
        self.assertNotIn(str(PEER), result.stdout)
        self.assertEqual(self.check(380, "--studio-log", self.log).returncode, 2)

    def test_early_update(self):
        args = ("--require-early-update", "--studio-log", self.log)
        for extra in ([], [(18, response(2, kinds=(SRV,)))], [(19, response(2))]):
            result = self.check(387, *args, extra=extra)
            self.assertEqual(result.returncode, 2)
            self.assertIn("before update probe", result.stderr)
        result = self.check(387, *args, extra=[(18, response(2, kinds=(k,))) for k in (SRV, TXT)])
        self.assertEqual(result.returncode, 0, result.stderr)
        wire = json.loads(result.stdout)["update_wire"]
        self.assertTrue(wire["both_before_probe"])
        self.assertEqual(wire["paired_packets_before_probe"], 0)

    def test_granted_ttl(self):
        args = ("--studio-log", self.log)
        for ttl in (3, 179, 181):
            result = self.check(387, *args, ttl=ttl)
            self.assertEqual(result.returncode, 2)
            self.assertIn("TTL differs", result.stderr)

        # Announcements and refreshes outside a query window count too.
        # The unchanged host's independent registration can have another TTL.
        extra = [(27, response(3, ttl=180)), (221, response(3, ttl=180)),
                 (222, response(3, kinds=(AAAA,), ttl=90))]
        result = self.check(387, *args, extra=extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        for t in (27, 221):
            for kind in (PTR, SRV, TXT):
                with self.subTest(t=t, kind=kind):
                    result = self.check(387, *args, extra=[(t, response(3, kinds=(kind,), ttl=179))])
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("TTL differs", result.stderr)

        changed = self.lines[1].replace("ttl: 180", "ttl: 30")
        with self.assertRaisesRegex(ValueError, "TTL changed"):
            replay([self.lines[0], changed, *self.lines[2:]], PEER, TIMES)
        self.log.write_text(self.log.read_text().replace("ttl: 180", "ttl: 30"))
        result = self.check(387, *args, ttl=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["studio"]["verified_service_ttl_s"], 30)

    def test_peer_clear(self):
        path = self.root / "peer.jsonl"
        args = ("--studio-log", self.log, "--peer-log", path)

        def exchange(command, start_ms, skew_ms=0):
            start = start_ms * 10**6
            mono = start - 20 * SECOND + skew_ms * 10**6
            return dict(command=command, reply="Done", start_ns=start, end_ns=start + SECOND // 10,
                        start_mono_ns=mono, end_mono_ns=mono + SECOND // 10)

        host = dict(exchange(COMMANDS[0], 220200), reply=HOST)
        service = dict(exchange(COMMANDS[1], 220500), reply=STUDIO)

        def write(*rows):
            rows = (host, service, *rows)
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))

        clear = exchange("ot srp client host clear", 221000)
        empty = exchange("ot srp client service", 222000)
        write(clear, empty)
        result = self.check(387, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        studio = json.loads(result.stdout)["studio"]
        self.assertEqual(studio["verified_peer_exchanges"], 4)
        self.assertEqual(studio["verified_server_exchanges"], len(self.lines))
        self.assertNotIn(str(PEER), result.stdout)
        self.assertEqual(self.check(387, "--peer-log", path).returncode, 2)

        # A grant projecting to 223.350 s is exactly at the upper bound
        # for the empty list observed at 222.100 s. One ms later fails.
        # Give every grant a consistent countdown, deletion and LAN goodbye.
        for grant in (223350, 223351, 281000):
            console = Console((27000, 117000, 207000, grant))
            log = self.root / f"grant-{grant}.jsonl"
            collect(log, PEER, console.exchange, clock=console)
            expiry = 180 + (grant + 999) // 1000
            for peer in (False, True):
                options = ["--studio-log", log]
                if peer:
                    options.extend(["--peer-log", path])
                result = self.check(expiry, *options, shift=expiry - 387)
                accepted = grant == 223350 or (grant == 223351 and not peer)
                with self.subTest(grant=grant, peer=peer):
                    self.assertEqual(result.returncode, 0 if accepted else 2, result.stderr)
                    if not accepted:
                        message = "after verified peer clear" if peer else "outside clear observation window"
                        self.assertIn(message, result.stderr)

        # The first live sample after clear starts at 226 s and ends at
        # 226.1 s. Its completion alone cannot prove the peer cleared first.
        for reason, rows in {
            "missing list": (clear,),
            "extra command": (clear, empty, empty),
            "wrong order": (empty, clear),
            "explicit removal": (dict(clear, command="ot srp client host remove 1"), empty),
            "failed clear": (dict(clear, reply="Error 28: ResponseTimeout"), empty),
            "command echo": (clear, dict(empty, reply=empty["command"] + "\nDone")),
            "residual service": (clear, dict(empty, reply="studio._demo._udp\nDone")),
            "missing Done": (clear, dict(empty, reply="")),
            "before marker": (exchange(clear["command"], 219950), empty),
            "overlapping peer commands": (clear, exchange(empty["command"], 221050)),
            "overlapping live sample": (clear, exchange(empty["command"], 225950)),
            "monotonic overlap": (clear, exchange(empty["command"], 225850, 100)),
            "different clock": (exchange(clear["command"], 221000, 500),
                                exchange(empty["command"], 222000, 500)),
        }.items():
            with self.subTest(reason=reason):
                write(*rows)
                result = self.check(387, *args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(result.stdout)

    def test_capture_peer_clear(self):
        path = self.root / "clear.jsonl"
        console = PeerClock()
        console.now = 221 * SECOND
        commands = []

        def success(command):
            commands.append(command)
            console.sleep(0.1)
            return [HOST, STUDIO, "Done", "Done"][len(commands) - 1].replace("\n", "\r\n") + "\r\n"

        clear_peer(path, success, clock=console)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        saved = path.read_bytes()
        self.assertEqual(commands, COMMANDS)
        self.assertEqual([json.loads(line)["command"] for line in saved.splitlines()], commands)
        result = self.check(387, "--studio-log", self.log, "--peer-log", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        with self.assertRaises(FileExistsError):
            clear_peer(path, success, clock=console)
        self.assertEqual(len(commands), 4)
        self.assertEqual(path.read_bytes(), saved)

    def test_failed_peer_clear_preserves_only_attempt(self):
        path = self.root / "failed.jsonl"
        console = PeerClock()
        console.now = 221 * SECOND
        commands = []

        def fail(command):
            commands.append(command)
            console.sleep(0.1)
            return [HOST, STUDIO, "Error 28: ResponseTimeout"][len(commands) - 1]

        with self.assertRaises(ValueError):
            clear_peer(path, fail, clock=console)
        self.assertEqual(commands, COMMANDS[:3])
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["reply"], "Error 28: ResponseTimeout")
        self.assertEqual(self.check(387, "--studio-log", self.log, "--peer-log", path).returncode, 2)

    def test_unrelated_registration_is_never_cleared(self):
        for i, replies in enumerate(([HOST.replace("lab-node", "other")],
                                     [HOST, STUDIO.replace("studio", "other")],
                                     [HOST, STUDIO.replace("Done", "another service\nDone")])):
            commands = []
            path = self.root / f"wrong-{i}.jsonl"

            console = PeerClock()

            def other(command):
                console.sleep(0.1)
                commands.append(command)
                return replies[len(commands) - 1]

            with self.assertRaises(ValueError):
                clear_peer(path, other, clock=console)
            self.assertEqual(commands, COMMANDS[:len(replies)])

    def test_invalid_exchanges(self):
        row = json.loads(self.lines[1])
        for bad in (dict(row, command=COMMAND + " extra"), dict(row, reply="Done"),
                    dict(row, end_ns=True), dict(row, end_ns=row["start_ns"] + SECOND),
                    dict(row, start_ns=row["start_ns"] + 300000000, end_ns=row["end_ns"] + 300000000),
                    dict(row, end_mono_ns=row["start_mono_ns"])):
            with self.assertRaises(ValueError):
                replay([self.lines[0], json.dumps(bad), *self.lines[2:]], PEER, TIMES)
        changed = self.lines[-1].replace("719.500", "899.900")
        with self.assertRaisesRegex(ValueError, "key deadline"):
            replay([*self.lines[:-1], changed], PEER, TIMES)
        for lines in (self.lines[:-1], self.lines + self.lines[-1:], self.lines[:1] + self.lines[2:],
                      self.lines[:2] + self.lines[1:], ['{"reply":0,"reply":1}']):
            with self.assertRaises(ValueError):
                replay(lines, PEER, TIMES)

    def test_timeout_and_preservation(self):
        console = Console()
        with self.assertRaises(FileExistsError):
            collect(self.log, PEER, console.exchange, clock=console)
        with self.assertRaisesRegex(ValueError, "limit"):
            collect(self.root / "partial", PEER, console.exchange, clock=console, timeout_s=10)
        self.assertEqual(self.lines, self.log.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
