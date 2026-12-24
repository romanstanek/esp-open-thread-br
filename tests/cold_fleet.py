"""Synthetic four-board cold-start replay. No serial, network or device access."""
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))
from cold_fleet import review
from cold_start import PROFILES, SECOND
from handoff_peers import qualified_candidate

cold = run_path(str(HERE / "cold_start.py"))
HOST, PEER, Bench = cold["HOST"], cold["PEER"], cold["Bench"]
DAY = 86400 * SECOND
BOOT_IDS = ("0123456789abcdef", "fedcba9876543210")


def shift(path, delta):
    if not delta:
        return
    rows = []
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if "start" in row:
            for key in ("start", "end"):
                row[key] = [value + delta for value in row[key]]
        else:
            row["cut_ns"] += delta
            row["return_ns"] += delta
        rows.append(row)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def capture(root, builds, pin, offsets=None, name="run", *, rio=False):
    images = qualified_candidate(builds, pin)["app_elf_sha256"]
    offsets = {board: index for index, board in enumerate(PROFILES)} if offsets is None else offsets
    directory = root / name
    directory.mkdir()
    paths = {}
    for board in PROFILES:
        path = directory / (board + ".jsonl")
        Bench(root, board, images, builds=builds).run(path, builds, pin, rio=rio)
        shift(path, offsets[board] * DAY)
        paths[board] = path
    return paths


def private(report):
    text = json.dumps(report)
    return HOST not in text and PEER not in text and all(token not in text for token in BOOT_IDS)


class ColdFleet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.images, self.pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)

    def test_four_disjoint_transcripts(self):
        paths = capture(self.root, self.root, self.pin)
        report = review(paths, self.root, self.pin, HOST, PEER)
        self.assertEqual(report["candidate"]["app_elf_sha256"], self.images)
        self.assertEqual(set(report["boards"]), set(PROFILES))
        for board, row in report["boards"].items():
            self.assertEqual(row["board"], board)
            self.assertTrue(row["boot_check"] and row["rcp_coverage_complete"])
            self.assertEqual(row["power_off_ns"], 3 * SECOND)
            self.assertEqual(row["observed_ready_uptime_s"], 60)
        self.assertTrue(private(report))

    def test_cli_replays_named_transcripts(self):
        paths = capture(self.root, self.root, self.pin)
        command = [sys.executable, str(ROOT / "tools" / "cold_fleet.py")]
        for board in PROFILES:
            command += ["--" + board, str(paths[board])]
        command += ["--build-root", str(self.root), "--report-sha256", self.pin,
                    "--host", HOST, "--peer", PEER]
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        report = json.loads(result.stdout)
        self.assertEqual(set(report["boards"]), set(PROFILES))
        self.assertTrue(private(report) and HOST not in result.stderr and PEER not in result.stderr)
        result = subprocess.run([*command, "--delayed"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("[--delayed]", result.stderr)
        self.assertNotIn(HOST, result.stderr)
        self.assertNotIn(PEER, result.stderr)
        self.assertFalse(result.stdout)

    def test_ordinary_trials_are_not_delayed(self):
        paths = capture(self.root, self.root, self.pin)
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, HOST, PEER, delayed=True)

    def test_rio_requires_all_four_transcripts(self):
        paths = capture(self.root, self.root, self.pin, rio=True)
        command = [sys.executable, str(ROOT / "tools" / "cold_fleet.py"), "--rio",
                   "--build-root", str(self.root), "--report-sha256", self.pin, "--host", HOST, "--peer", PEER]
        for board, path in paths.items():
            command += ["--" + board, str(path)]
        result = json.loads(subprocess.check_output(command, text=True))
        self.assertTrue(private(result))
        self.assertEqual({board: row["rio"]["gap_us"] for board, row in result["boards"].items()},
                         dict.fromkeys(PROFILES, 500000))
        legacy = capture(self.root, self.root, self.pin, name="legacy")
        paths["p4"] = legacy["p4"]
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, HOST, PEER, rio=True)

    def test_common_channel_but_independent_router_identities(self):
        paths = capture(self.root, self.root, self.pin)
        path = paths["p4"]
        # Internally stable throughout this board's trial, but different
        # from the other three runs on the same bench.
        text = path.read_text().replace("channel=20", "channel=21")
        path.write_text(text)
        with self.assertRaisesRegex(ValueError, "Thread channel"):
            review(paths, self.root, self.pin, HOST, PEER)
        for other in paths.values():
            other.write_text(other.read_text().replace("channel=20", "channel=21"))
        path.write_text(text.replace("partition=12", "partition=13").replace("rloc16=0400", "rloc16=0800"))
        report = review(paths, self.root, self.pin, HOST, PEER)
        self.assertEqual({row["channel"] for row in report["boards"].values()}, {21})

    def test_reject_overlapping_or_shared_trials(self):
        paths = capture(self.root, self.root, self.pin, {board: 0 for board in PROFILES}, "overlap")
        with self.assertRaisesRegex(ValueError, "overlapping"):
            review(paths, self.root, self.pin, HOST, PEER)
        paths = capture(self.root, self.root, self.pin, name="shared")
        paths["waveshare"].unlink()
        paths["waveshare"].hardlink_to(paths["s3"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            review(paths, self.root, self.pin, HOST, PEER)

    def test_require_named_board_identities(self):
        paths = capture(self.root, self.root, self.pin)
        swapped = dict(paths, s3=paths["waveshare"], waveshare=paths["s3"])
        with self.assertRaises(ValueError):
            review(swapped, self.root, self.pin, HOST, PEER)
        missing = dict(paths)
        del missing["p4"]
        with self.assertRaisesRegex(ValueError, "four named"):
            review(missing, self.root, self.pin, HOST, PEER)
        extra = dict(paths, extra=paths["s3"])
        with self.assertRaisesRegex(ValueError, "four named"):
            review(extra, self.root, self.pin, HOST, PEER)

    def test_reject_one_failed_board_or_pin(self):
        paths = capture(self.root, self.root, self.pin, name="extra")
        rows = [json.loads(line) for line in paths["mp10"].read_text().splitlines()]
        rows.append(rows[-1])
        paths["mp10"].write_text("".join(json.dumps(row) + "\n" for row in rows))
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, HOST, PEER)
        paths = capture(self.root, self.root, self.pin, name="pin")
        with self.assertRaises(ValueError):
            review(paths, self.root, "0" * 64, HOST, PEER)
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, PEER, HOST)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        builds, pin = Path(sys.argv[2]).resolve(), sys.argv[4]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cold["replay"](root, builds, pin)
            paths = {board: root / (board + ".jsonl") for board in PROFILES}
            for index, path in enumerate(paths.values()):
                shift(path, index * DAY)
            result = review(paths, builds, pin, HOST, PEER)
            assert private(result) and set(result["boards"]) == set(PROFILES)
            print("PASS  four disjoint simulated cold starts on one pinned fleet")
    else:
        unittest.main()
