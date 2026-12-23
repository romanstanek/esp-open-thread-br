"""Synthetic grant observations on two isolated gateway consoles."""
from io import BytesIO
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from grant_fixture import Gateways, stats
from matter_commands import verify
from matter_grants import OFF, STATS, window

fixture = run_path(str(HERE / "matter_handoff.py"))
ENDPOINTS = tuple(fixture[key] for key in ("HOST", "FIRST", "SECOND"))
PORT, MACS = fixture["PORT"], fixture["MACS"]


class GrantTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "window"
        self.lab = Gateways(ENDPOINTS, PORT)
        pair = fixture["paired"]()
        self.wire = pair["paired_capture"].read()
        self.records = pair["paired_commands"]
        self.rows = list(map(json.loads, self.records.splitlines()))

    def review(self, *paths):
        return verify(BytesIO(self.wire), *ENDPOINTS, MACS, ("a", "b"), self.records, grants=paths)

    def test_cli(self):
        self.lab.run(self.log, self.rows)
        self.assertFalse(self.lab.started)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        report = self.review(self.log)
        self.assertEqual(report["grant_windows"][0]["commands"], 6)
        self.assertNotIn("fd00:", json.dumps(report))
        capture, records = self.root / "wire", self.root / "commands"
        capture.write_bytes(self.wire)
        records.write_text(self.records)
        output = subprocess.check_output([sys.executable, HERE.parent / "tools/matter_commands.py",
                                          capture, *map(str, ENDPOINTS), "--macs", *MACS,
                                          "--expect-path", "a", "b", "--commands", records, "--grants", self.log])
        self.assertEqual(json.loads(output), report)
        with self.assertRaises(FileExistsError):
            self.lab.run(self.log, self.rows)

    def test_renewal(self):
        # Separate the two device operations by more than the grant lifetime.
        gap = 320000
        for row in self.rows[3:]:
            row["started_ms"] += gap
            row["completed_ms"] += gap
        self.records = fixture["serialize"](*self.rows)
        wire = bytearray(self.wire)
        offset = 24
        while offset < len(wire):
            sec, ns, size, _ = struct.unpack_from("<4I", wire, offset)
            if sec * 1000 + ns // 1000000 > self.rows[2]["completed_ms"]:
                struct.pack_into("<I", wire, offset, sec + gap // 1000)
            offset += 16 + size
        self.wire = bytes(wire)
        later = self.root / "later"
        self.lab.run(self.log, self.rows[:3])
        self.lab.run(later, self.rows[3:])
        report = self.review(self.log, later)
        self.assertEqual([w["commands"] for w in report["grant_windows"]], [3, 3])
        for paths in ((later,), (self.log,), (later, self.log), (self.log, self.log)):
            with self.assertRaises(ValueError):
                self.review(*paths)

    def test_paired_windows(self):
        self.lab.run(self.log, self.rows)
        controls, frames = [], []
        for index, row in enumerate(self.rows):
            if row["action"] == "pair":
                continue
            start = row["started_ms"] + 1000
            result = dict(row, started_ms=start, completed_ms=start + 90)
            peer = ENDPOINTS[1 if row["role"] == "always_on" else 2]
            for j, direction in enumerate(("outbound", "inbound")):
                body = fixture["secured"](5+j, index+1)
                result[direction] = dict(count=1, sha256=sha256(len(body).to_bytes(2, "big") + body).hexdigest())
                frames.append(((start+j+1)*10**6, fixture["packet"](peer, bool(j), fixture["B"], body)))
            controls.append(result)
        later = self.root / "recovered"
        Gateways(ENDPOINTS, PORT, ("b", "b")).run(later, controls)
        def check(initial, current, paired=True):
            return verify(BytesIO(fixture["pcap"](frames)), *ENDPOINTS, MACS, ("b", "b"),
                          fixture["serialize"](*controls), retained_from=self.records,
                          paired_capture=BytesIO(self.wire) if paired else None,
                          paired_path=("a", "b") if paired else None,
                          paired_grants=initial, grants=current)
        report = check([self.log], [later])
        self.assertEqual(report["paired_grant_windows"][0]["commands"], 6)
        self.assertEqual(report["grant_windows"][0]["commands"], 4)
        for name, data in (("pair.pcap", self.wire), ("control.pcap", fixture["pcap"](frames)),
                           ("pair.log", self.records.encode()), ("control.log", fixture["serialize"](*controls).encode())):
            (self.root / name).write_bytes(data)
        output = subprocess.check_output([sys.executable, HERE.parent / "tools/matter_commands.py",
                                          "control.pcap", *map(str, ENDPOINTS), "--macs", *MACS,
                                          "--expect-path", "b", "b", "--commands", "control.log",
                                          "--paired-capture", "pair.pcap", "--paired-path", "a", "b",
                                          "--retained-from", "pair.log", "--paired-grants", self.log,
                                          "--grants", later], cwd=self.root)
        self.assertEqual(json.loads(output), report)
        for initial, current, paired in (([later], [self.log], True), ([self.log], None, True),
                                         ([self.log], [later], False), ([], [later], True)):
            with self.assertRaises(ValueError):
                check(initial, current, paired)
        # Initial cleanup can overlap recovery setup without overlapping
        # either set of commands. Each individual replay still succeeds.
        records = list(map(json.loads, self.log.read_text().splitlines()))
        for stamp in records[-1]["start"], records[-1]["end"]:
            stamp[:] = [value + 500 * 10**6 for value in stamp]
        self.log.write_text(fixture["serialize"](*records))
        self.review(self.log)
        with self.assertRaises(ValueError):
            check([self.log], [later])

    def test_inconsistent(self):
        self.lab.run(self.log, self.rows)
        rows = list(map(json.loads, self.log.read_text().splitlines()))
        for index, key, value in (
                (2, "command", rows[2]["command"].replace("5550", "5551")),
                (3, "reply", "auto_matter=0"), (4, "reply", stats(1, 299996, 1)),
                (5, "reply", stats(1, 500, 2)), (6, "reply", stats(2, 299378, 2, requests=8)),
                (6, "reply", stats(1, 299378, 2, requests=7)),
                (7, "reply", stats(1, 299378, 2, replies=8, errors=1)),
                (7, "reply", rows[7]["reply"].replace("fd00:2:", "fd00:3:")),
                (8, "reply", "auto_matter=0"), (11, "reply", stats(1, 1000, 2, requests=8)),
                (6, "start", rows[5]["end"]), (6, "end", [True, 1]), (7, "router", "a")):
            changed = rows.copy()
            changed[index] = dict(rows[index], **{key: value})
            self.log.write_text(fixture["serialize"](*changed))
            with self.subTest(index=index, key=key), self.assertRaises(ValueError):
                self.review(self.log)
        self.log.write_text(fixture["serialize"](*rows[:-1]))
        with self.assertRaises(ValueError):
            self.review(self.log)

    def test_timing(self):
        self.lab.run(self.log, self.rows)
        rows = list(map(json.loads, self.log.read_text().splitlines()))
        for issue in ("clock", "too_late", "too_early"):
            changed = json.loads(json.dumps(rows))
            if issue == "clock":
                for row in changed[6:]:
                    for stamp in ("start", "end"):
                        row[stamp][1] += 300000000
            elif issue == "too_late":
                changed[5]["end"] = [self.rows[0]["started_ms"] * 10**6] * 2
            else:
                changed[6]["start"] = [self.rows[-1]["completed_ms"] * 10**6] * 2
            self.log.write_text(fixture["serialize"](*changed))
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                self.review(self.log)

    def test_no_reservation(self):
        with self.assertRaises(ValueError):
            with window(self.log, ENDPOINTS, PORT, self.lab.exchange, exclusive=lambda: False, clock=self.lab):
                self.fail()
        self.assertFalse(self.lab.calls)
        self.assertFalse(self.log.exists())

    def test_refuse_existing(self):
        self.lab.started["b"] = self.lab.ms
        self.lab.grants["b"] = 1
        with self.assertRaisesRegex(ValueError, "existing grant"):
            with window(self.log, ENDPOINTS, PORT, self.lab.exchange, exclusive=lambda: True, clock=self.lab):
                self.fail()
        self.assertEqual(self.lab.calls, [("a", STATS), ("b", STATS)])

    def test_cleanup(self):
        for fault in ("timeout", "body", "revoke"):
            def exchange(r, command):
                response = self.lab.exchange(r, command)
                if r == "b" and ((fault == "timeout" and command.startswith("lab service matter")) or
                                 (fault == "revoke" and command == OFF)):
                    raise TimeoutError()
                return response
            with self.subTest(fault=fault), self.assertRaises(
                    {"timeout": TimeoutError, "body": LookupError, "revoke": RuntimeError}[fault]):
                with window(self.root / fault, ENDPOINTS, PORT, exchange, exclusive=lambda: True, clock=self.lab):
                    if fault == "body":
                        raise LookupError()
            self.assertFalse(self.lab.started)
            self.assertEqual(self.lab.calls[-2:], [("a", OFF), ("a", STATS)])


if __name__ == "__main__":
    unittest.main()
