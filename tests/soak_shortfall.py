"""Replay a synthetic 48-hour baseline with only P4 short of the required uptime."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from soak_fixtures import mesh, record, wired

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from fleet_endurance import HOST_LINKS, build_directory
from soak_report import MODES, expected_probe_results
from soak_shortfall import check


START = datetime(2026, 12, 1, tzinfo=timezone.utc)
SPAN = 172800


def stamp(seconds):
    return (START + timedelta(seconds=seconds)).isoformat()


def fixture(directory, root, *, mode="soak", offset=0, initial=0, delay=0, probe_lag=10):
    span, interval = MODES[mode]
    assert interval == 300
    periods = span // interval
    for i, (board, host) in enumerate(HOST_LINKS.items(), 1):
        build = root / build_directory(board)
        build.mkdir()
        image = board.encode()
        (build / "open_br_ping.elf").write_bytes(image)
        digest = hashlib.sha256(image).hexdigest()
        role = "leader" if board == "waveshare" else "router"
        gateway = board in ("mp10", "p4")
        routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\n" if gateway else ""
        with (directory / (board + ".log")).open("w") as log:
            for i_sample in range(initial, initial + periods + 1):
                requests = 40 * i_sample if board == "p4" else 0
                replies = 40 * i_sample if board == "mp10" else 0
                status = f"""app_elf_sha256={digest}
{host} role={role} channel=20 rcp=fixture
thread_router rloc16={i << 10:04x} partition=123
{routes}Route update failures=0
lab enabled={int(gateway)} requests={requests} replies={replies} denied=0
"""
                health = record(board, i_sample, 300).replace("role=router", "role=" + role)
                log.write(status + health + status)

    with (directory / "timeline.jsonl").open("w") as events, (directory / "mesh.txt").open("w") as radio, \
            (directory / "wired.txt").open("w") as lan:
        def emit(t, **fields):
            print(json.dumps(dict(utc=stamp(offset + t), **fields)), file=events)

        emit(0, mode=mode, span=span, interval=interval)
        for n in range(span // 30):
            if not n % 10:
                emit(30*n + 4, sample=n // 10)
            emit(30*n + probe_lag, probes=n, results=expected_probe_results(n))
            for j, size in enumerate((8, 1232) if n % 2 else (1232, 8)):
                text = wired(0, f"fd22::{j+1}", size)
                for seq in range(2):
                    local = START + timedelta(hours=-8, seconds=offset + 30*n + 5 + 2*j + seq, microseconds=n)
                    text = text.replace(f"12:00:0{seq}.000000", local.strftime("%H:%M:%S.%f"))
                lan.write(text)
                radio.write(mesh(f"fd33::{j+1}", initial * 10 + n))
        emit(span + delay + 4, sample=periods)
        emit(span + delay + 8, completed=True, probe_anomalies=0)


def shorten(text, seconds):
    # Advance the initial device reading only. Keep the printed uptime,
    # tagged health sample and all packet counts internally consistent.
    return text.replace("uptime_s=0 uptime=0d00h00m00s",
                        f"uptime_s={seconds} uptime=0d00h00m{seconds:02}s", 1).replace(
                            "sample_s=0\n", f"sample_s={seconds}\n", 1)


class Shortfall(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.logs = cls.root / "logs"
        cls.logs.mkdir()
        fixture(cls.logs, cls.root)
        cls.p4 = cls.logs / "p4.log"
        cls.complete = cls.p4.read_text()

    def setUp(self):
        self.p4.write_text(shorten(self.complete, 1))

    def reject(self, path, changed):
        original = path.read_text()
        self.assertNotEqual(changed, original)
        path.write_text(changed)
        try:
            with self.assertRaises(ValueError):
                check(self.logs, self.root)
        finally:
            path.write_text(original)

    def test_diagnostic_only(self):
        for seconds in (1, 10):
            with self.subTest(seconds=seconds):
                self.p4.write_text(shorten(self.complete, seconds))
                result = check(self.logs, self.root)
                self.assertIs(result["passed"], False)
                self.assertIs(result["diagnostic_only"], True)
                self.assertEqual(result["end"], stamp(SPAN + 8))
                self.assertEqual((result["board"], result["shortfall_s"]), ("p4", seconds))
                self.assertEqual((result["samples"], result["rounds"]), (577, 5760))
                self.assertFalse((self.logs / "validated.json").exists())

    def test_exclusive_health_issue(self):
        self.reject(self.p4, self.complete)
        self.reject(self.p4, shorten(self.complete, 11))
        self.reject(self.p4, self.p4.read_text().replace("mle_detached=0", "mle_detached=1", 1))
        peer = self.logs / "s3.log"
        self.reject(peer, shorten(peer.read_text(), 1))
        self.p4.write_text(self.complete)
        self.reject(peer, shorten(peer.read_text(), 1))

    def test_duration_is_distinct_from_clock_agreement(self):
        self.p4.write_text(shorten(self.complete, 8))
        path = self.logs / "timeline.jsonl"
        # Eight seconds short plus a three-second UTC margin exceeds
        # the ten-second per-board alignment bound.
        self.reject(path, path.read_text().replace(stamp(SPAN + 4), stamp(SPAN + 7)))

    def test_complete_evidence(self):
        path = self.logs / "timeline.jsonl"
        text = path.read_text()
        self.reject(path, text.rsplit("\n", 2)[0] + "\n")
        self.reject(path, text.replace('"probe_anomalies": 0', '"probe_anomalies": 1'))
        self.reject(path, text.replace(stamp(SPAN + 4), stamp(SPAN + 3)))
        self.reject(path, text.replace('"m": true', '"m": false', 1))
        self.reject(self.p4, self.p4.read_text().replace("requests=40 ", "requests=39 ", 2))
        radio = self.logs / "mesh.txt"
        self.reject(radio, radio.read_text() + mesh("fd33::1", 5760))


if __name__ == "__main__":
    unittest.main()
