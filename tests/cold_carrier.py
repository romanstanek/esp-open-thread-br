"""Delayed carrier cold-start rehearsal with virtual clocks and console replies."""
import json
from pathlib import Path
from runpy import run_path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
fleet = run_path(str(HERE / "cold_fleet.py"))
from cold_start import collect, review, PROFILES, SECOND
from handoff_peers import qualified_candidate

HOST, PEER, DAY = fleet["HOST"], fleet["PEER"], fleet["DAY"]
NOON = fleet["cold"]["NOON"]


class Delayed(fleet["Bench"]):
    def __init__(self, root, board, images, *, builds=None):
        super().__init__(root, board, images, builds=builds)
        self.links = 0
        self.offset = list(PROFILES).index(board) * DAY
        original = self.replies["ready"]["lab status"]
        waiting = original.replace(fleet["cold"]["cold"]["ARMED"], "boot_restore=pending")
        waiting = waiting.replace("routes ready ethernet=fd11::/64 thread=fd22::/64\nRoute update failures=0\n", "")
        waiting = waiting.replace("lab enabled=1 requests=4 replies=4", "lab enabled=0 requests=0 replies=0")
        self.replies["waiting"] = {"lab status": waiting}
        for phase in ("ready", "after"):
            reply = self.replies[phase]["lab status"].replace("link_waits=0", "link_waits=5")
            self.replies[phase]["lab status"] = reply.replace("role_waits=3", "role_waits=2")

    def time_ns(self):
        return super().time_ns() + self.offset

    def power(self, board):
        edges = super().power(board)
        self.phase = "waiting"
        self.now = NOON - 54 * SECOND
        edges["link_down_ns"] = edges["cut_ns"] + SECOND
        return {key: stamp + self.offset for key, stamp in edges.items()}

    def carrier(self, board):
        assert self.phase == "waiting" and board == self.board
        self.links += 1
        self.phase = "ready"
        self.now = NOON - 500_000_000
        return {"link_up_ns": NOON - 51 * SECOND + self.offset}

    def run(self, path, builds, pin):
        return collect(path, self.board, builds, pin, HOST, PEER, exchange=self.exchange,
                       power=self.power, carrier=self.carrier, ping=self.ping, clock=self)


def rehearse(root, builds, pin):
    images = qualified_candidate(builds, pin)["app_elf_sha256"]
    files = {}
    for board in PROFILES:
        bench = Delayed(root, board, images, builds=builds)
        files[board] = root / (board + ".jsonl")
        report = bench.run(files[board], builds, pin)
        assert (bench.cuts, bench.links, bench.probes) == (1, 1, 1)
        assert report["delayed"] and report["link_waits"] == 5
        assert report["return_to_link_ns"] == 10 * SECOND
        assert report["link_to_ready_health_ns"] == report["return_to_ready_health_ns"] - 10 * SECOND
    result = fleet["review"](files, builds, pin, HOST, PEER, delayed=True)
    assert fleet["private"](result) and all(row["delayed"] for row in result["boards"].values())


class Carrier(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.images, self.pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)
        self.path = self.root / "trial.jsonl"

    def test_fleet(self):
        rehearse(self.root, self.root, self.pin)

    def test_reboot_while_waiting_for_carrier(self):
        # Both boots differ from the pre-cut boot. Only the pending
        # observation belongs to the intermediate boot, so the later
        # status, health, and restore records still agree with each other.
        for board in PROFILES:
            bench = Delayed(self.root, board, self.images)
            waiting = bench.replies["waiting"]
            key = "p4_boot_id" if board == "p4" else "uart_boot_id"
            marker = f"{key}=0123456789abcdef"
            self.assertIn(marker, waiting["lab status"])
            waiting["lab status"] = waiting["lab status"].replace(marker, f"{key}=123456789abcdef0")
            with self.subTest(board=board):
                with self.assertRaisesRegex(ValueError, "missing same-boot Ethernet wait"):
                    bench.run(self.root / (board + ".jsonl"), self.root, self.pin)
                self.assertEqual((bench.cuts, bench.links, bench.probes), (1, 1, 0))

    def test_pending_before_release(self):
        for i, (old, new) in enumerate((("pending", "not_started"), ("pending", "unarmed"),
                                        ("pending", "armed"), ("enabled=0", "enabled=1"),
                                        ("requests=0", "requests=1"), ("channel=20", "channel=21"),
                                        ("0123456789abcdef", "fedcba9876543210"),
                                        ("matter_grants=0", "matter_grants=1"),
                                        ("pending", "pending\not br disable"))):
            bench = Delayed(self.root, "p4", self.images)
            bench.replies["waiting"]["lab status"] = bench.replies["waiting"]["lab status"].replace(old, new)
            with self.subTest(change=new), self.assertRaises(ValueError):
                bench.run(self.root / str(i), self.root, self.pin)
            self.assertEqual((bench.cuts, bench.links, bench.probes), (1, 0, 0))

    def test_no_ping_without_correlated_restore(self):
        for i, (old, new) in enumerate((("link_waits=5", "link_waits=0"),
                                        ("finished_ms=10500", "finished_ms=9000"),
                                        ("0123456789abcdef", "1223456789abcdef"))):
            bench = Delayed(self.root, "s3", self.images)
            for phase in ("ready", "after"):
                status = bench.replies[phase]["lab status"].replace(old, new)
                bench.replies[phase]["lab status"] = status
            with self.subTest(change=new), self.assertRaises(ValueError):
                bench.run(self.root / str(i), self.root, self.pin)
            self.assertEqual((bench.cuts, bench.links, bench.probes), (1, 1, 0))

    def test_pending_cannot_precede_this_boot(self):
        Delayed(self.root, "s3", self.images).run(self.path, self.root, self.pin)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        # An earlier power cycle and pending reply cannot be spliced
        # onto a later ready sample with only 60 seconds of uptime.
        for row in rows[:7]:
            if "start" in row:
                for key in ("start", "end"):
                    row[key] = [v - 20 * SECOND for v in row[key]]
            else:
                for key in row:
                    row[key] -= 20 * SECOND
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with self.assertRaisesRegex(ValueError, "pending status predates boot"):
            review(self.path, "s3", self.root, self.pin, HOST, PEER, delayed=True)

    def test_instrument_order(self):
        Delayed(self.root, "s3", self.images).run(self.path, self.root, self.pin)
        with self.assertRaises(ValueError):
            review(self.path, "s3", self.root, self.pin, HOST, PEER)
        original = self.path.read_text()
        for i, field, seconds in ((5, "link_down_ns", 65), (5, "link_down_ns", 61),
                                  (7, "link_up_ns", 54), (7, "link_up_ns", 0),
                                  (7, "link_up_ns", 40)):
            rows = [json.loads(line) for line in original.splitlines()]
            rows[i][field] = NOON - seconds * SECOND
            self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.subTest(field=field, seconds=seconds), self.assertRaises(ValueError):
                review(self.path, "s3", self.root, self.pin, HOST, PEER, delayed=True)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        with tempfile.TemporaryDirectory() as tmp:
            rehearse(Path(tmp), Path(sys.argv[2]).resolve(), sys.argv[4])
        print("PASS  four simulated cold starts with delayed carrier on pinned images")
    else:
        unittest.main()
