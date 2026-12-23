"""Exercise read-only console sampling and synchronized Ethernet replay offline."""
import json
from pathlib import Path
import runpy
from struct import pack
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from discovery_trial import GROUP, PHASES, QUERY, SECOND
from studio_samples import COMMAND, collect, replay
from test_mdns_pcap import frame, header, record

reply = runpy.run_path(str(HERE / "studio_service.py"))["reply"]
fixture = runpy.run_path(str(HERE / "discovery_trial.py"))
ROUTER, BROWSER, PEER, response = (fixture[k] for k in ("ROUTER", "BROWSER", "PEER", "response"))
TIMES = [s * SECOND for s in (1, 13, 18, 23, 27, 220, 396, 402)]


class Console:
    def __init__(self):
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
        grant = max(t for t in (27, 117, 207) if t * SECOND <= self.now)
        ms = (grant + 180) * 1000 - self.now // 10**6
        return reply(ms if ms > 0 else "deleted", PEER)


def ethernet(expiry):
    goodbye = bytearray(response(3))
    for kind in (12, 33, 16, 28):
        marker = pack("!HHI", kind, 1, 3)
        assert goodbye.count(marker) == 1
        goodbye = goodbye.replace(marker, pack("!HHI", kind, 1, 0))
    events = [(2, QUERY), (24, response(2, True)), (expiry, goodbye),
              (390, QUERY), (403, response(4, True))]
    for t, version in ((14, 1), (19, 2), (28, 3), (214, 3), (397, 4)):
        events.extend([(t, QUERY), (t + 1, response(version))])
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

    def test_check(self):
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        stamps = self.root / "trial.times"
        stamps.write_text("".join(f"{phase} {ns}\n" for phase, ns in zip(PHASES, TIMES)))
        path = self.root / "trial.pcap"

        def check(expiry):
            path.write_bytes(ethernet(expiry))
            return subprocess.run([sys.executable, HERE.parent / "tools/discovery_trial.py", "check",
                                   stamps, path, *map(str, (ROUTER, BROWSER, PEER)), "--studio-log", self.log],
                                  text=True, capture_output=True)

        result = check(387)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)["studio"]
        self.assertEqual(info["renewals"], 2)
        self.assertEqual(info["verified_server_exchanges"], len(self.lines))
        self.assertEqual(info["deletion_bracket_ms"], 1000)
        self.assertNotIn(str(PEER), result.stdout)
        self.assertEqual(check(380).returncode, 2)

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
