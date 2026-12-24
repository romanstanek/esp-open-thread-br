"""Synthetic console and Ethernet evidence for four independent cold starts."""
import json
from pathlib import Path
import re
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))
from cold_start import collect, SECOND
from cold_taps import review
from endurance import snapshots
from handoff_peers import BOARDS, build_directory, digest, qualified_candidate
from handoff_tap_fixture import INVENTORY

fleet = run_path(str(HERE / "cold_fleet.py"))
Delayed = run_path(str(HERE / "cold_carrier.py"))["Delayed"]
capture = run_path(str(HERE / "cold_wire.py"))["capture"]
HOST, PEER = fleet["HOST"], fleet["PEER"]
NOON = {board: fleet["cold"]["NOON"] + index * fleet["DAY"] for index, board in enumerate(fleet["PROFILES"])}
UNCERTAINTY = 5_000_000


def candidate(root, missing=None):
    run_path(str(HERE / "power_return.py"))["candidate"](root)
    path = root / "build-fleet-qualification/report.json"
    report = json.loads(path.read_text())
    for row in report["builds"]:
        elf = root / build_directory(row["board"], True) / "open_br_ping.elf"
        image = elf.read_bytes() + b"rio epoch=%u installed_us=%lld advertised_us=%lld now_us=%lld\n\0rio unavailable\0"
        if missing and row["board"] == "mp10":
            image = image.replace(missing, b"")
        elf.write_bytes(image)
        row["app_elf_sha256"] = digest(elf)
    path.write_text(json.dumps(report))
    return digest(path)


def write_tap(board, tap, *, first_ns=None):
    tap["path"].write_bytes(capture(NOON[board], tap["gateway_mac"], tap["router"], tap["client_mac"],
                                    first_ns=first_ns))


def fixture(root, builds, pin, *, delayed=False):
    if delayed:
        images = qualified_candidate(builds, pin)["app_elf_sha256"]
        paths = {}
        for board in NOON:
            bench = Delayed(root, board, images, builds=builds)
            paths[board] = root / (board + ".jsonl")
            collect(paths[board], board, builds, pin, HOST, PEER, exchange=bench.exchange,
                    power=bench.power, ping=bench.ping, carrier=bench.carrier, clock=bench, rio=True)
    else:
        paths = fleet["capture"](root, builds, pin, rio=True)
    taps = {}
    for label, board in BOARDS.items():
        # The baseline fixture advertises 500 ms early. Model the gated
        # manager announcing one second after the 12 s installation.
        path = paths[board]
        text = path.read_text()
        assert text.count("advertised_us=11500000") == 2
        path.write_text(text.replace("advertised_us=11500000", "advertised_us=13000000"))
        router = INVENTORY["routers"][label]
        taps[board] = dict(path=path.with_suffix(".pcap"), client_mac=INVENTORY["host"],
                           gateway_mac=router["mac"], router=router["link_local"], uncertainty_ns=UNCERTAINTY)
        write_tap(board, taps[board])
    return paths, taps


def redacted(text, root):
    sensitive = [HOST, PEER, str(root), INVENTORY["host"], *fleet["BOOT_IDS"]]
    for router in INVENTORY["routers"].values():
        sensitive.extend(router.values())
    return not any(value in text for value in sensitive)


def rehearse(root, builds, pin, *, delayed=False):
    paths, taps = fixture(root, builds, pin, delayed=delayed)
    result = review(paths, builds, pin, HOST, PEER, taps, delayed=delayed)
    assert redacted(json.dumps(result), root)
    assert set(result["boards"]) == set(NOON)
    for board, row in result["boards"].items():
        assert row["board"] == board and row["delayed"] == delayed
        assert row["rio"]["gap_us"] == -1_000_000
        assert row["wire"]["return_to_first_rio_ns"] == 13_500_000_000
        assert row["wire"]["replies"] == 2


class ColdTaps(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.pin = candidate(self.root)

    def test_four_boards(self):
        rehearse(self.root, self.root, self.pin)

    def test_delayed_carrier(self):
        rehearse(self.root, self.root, self.pin, delayed=True)

    def test_retained_echo_formats(self):
        # Keep the image checkout separate from the generated transcripts.
        with TemporaryDirectory() as tmp:
            builds = Path(tmp).resolve()
            pin = candidate(builds, b"req_ms\0reply_ms\0")  # MP10 predates timing.
            for delayed in (False, True):
                root = self.root / str(delayed)
                root.mkdir()
                paths, taps = fixture(root, builds, pin, delayed=delayed)
                review(paths, builds, pin, HOST, PEER, taps, delayed=delayed)
                for board, path in paths.items():
                    samples = [next(snapshots(row["reply"].splitlines()))
                               for row in map(json.loads, path.read_text().splitlines())
                               if row.get("command") == "lab health"]
                    for key in ("req_seq", "reply_seq"):
                        self.assertEqual([len(s["echo_history"][key]) for s in samples], [16, 0, 0])
                    if board == "mp10":
                        self.assertTrue(all("echo_times" not in s for s in samples))
                    else:
                        for key in ("req_ms", "reply_ms"):
                            self.assertEqual([len(s["echo_times"][key]) for s in samples], [16, 0, 0])

    def test_missing_echo_times(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        path = paths["p4"]
        original = path.read_text()
        for omit in ((0,), (1,), (2,), (0, 1, 2)):
            rows = list(map(json.loads, original.splitlines()))
            health = [r for r in rows if r.get("command") == "lab health"]
            for index in omit:
                reply, count = re.subn(r" req_ms=\S+ reply_ms=\S+", "", health[index]["reply"])
                self.assertEqual(count, 1)
                # This remains a well-formed sequence-only snapshot.
                self.assertIn("echo_history", next(snapshots(reply.splitlines())))
                health[index]["reply"] = reply
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            with self.subTest(omit=omit), self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, taps)

    def test_legacy_without_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            pin = candidate(root, b"req_seq\0reply_seq\0req_ms\0reply_ms\0")
            paths, taps = fixture(root, root, pin)
            self.assertNotIn(" req_seq=", paths["mp10"].read_text())
            review(paths, root, pin, HOST, PEER, taps)

    def test_missing_command_marker(self):
        for marker in (b"rio epoch=", b"advertised_us=", b"rio unavailable"):
            with self.subTest(marker=marker), TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                pin = candidate(root, marker)
                paths, taps = fixture(root, root, pin)
                with self.assertRaises(ValueError):
                    review(paths, root, pin, HOST, PEER, taps)

    def test_timing_and_early_advertisement(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        # Move the tap alone while retaining a valid RIO and two echoes.
        write_tap("s3", taps["s3"], first_ns=NOON["s3"] - 45 * SECOND)
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, HOST, PEER, taps)
        # Now both clocks agree but the advertisement preceded installation.
        write_tap("s3", taps["s3"], first_ns=NOON["s3"] - 49 * SECOND)
        path = paths["s3"]
        path.write_text(path.read_text().replace("advertised_us=13000000", "advertised_us=11500000"))
        with self.assertRaises(ValueError):
            review(paths, self.root, self.pin, HOST, PEER, taps)

    def test_probe_metadata_must_match_tap(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        path = paths["waveshare"]
        raw = path.read_text()
        # Both logs still have plausible endpoints, RTTs and command
        # intervals. Only correlation with the wire detects these edits.
        for old, new in (("12:00:01.000000", "12:00:01.080000"), ("hlim=254", "hlim=253")):
            self.assertIn(old, raw)
            path.write_text(raw.replace(old, new))
            fleet["review"](paths, self.root, self.pin, HOST, PEER, rio=True)
            with self.subTest(new=new), self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, taps)

    def test_missing_or_misattributed_tap(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        for wrong in ({k: taps[k] for k in taps if k != "s3"}, dict(taps, extra=taps["p4"]),
                      dict(taps, mp10=taps["s3"], s3=taps["mp10"])):
            with self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, wrong)
        for value in (-1, True, SECOND):
            with self.subTest(uncertainty=value), self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, dict(taps, p4=dict(taps["p4"], uncertainty_ns=value)))
        with self.assertRaises(ValueError):
            review(paths, self.root, "0" * 64, HOST, PEER, taps)

    def test_reused_capture(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        source = taps["waveshare"]["path"]
        alias = self.root / "alias.pcap"
        alias.hardlink_to(source)
        link = self.root / "linked.pcap"
        link.symlink_to(taps["mp10"]["path"])
        for path in (source, alias, link):
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, dict(taps, mp10=dict(taps["mp10"], path=path)))

    def test_distinct_gateways_one_client(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        # Each individual capture matches its metadata. Only the fleet
        # comparison can catch these identity conflicts across days.
        for key, value in (("router", taps["s3"]["router"]), ("gateway_mac", taps["s3"]["gateway_mac"]),
                           ("client_mac", "02:00:00:00:01:ab")):
            p4 = dict(taps["p4"], **{key: value})
            write_tap("p4", p4)
            with self.subTest(key=key), self.assertRaises(ValueError):
                review(paths, self.root, self.pin, HOST, PEER, dict(taps, p4=p4))

    def test_private_cli(self):
        paths, taps = fixture(self.root, self.root, self.pin)
        inventory = self.root / "inventory.json"
        inventory.write_text(json.dumps(INVENTORY))
        args = [sys.executable, str(ROOT / "tools/cold_taps.py"), str(paths["s3"].parent),
                "--inventory", str(inventory), "--uncertainty-ns", str(UNCERTAINTY),
                "--host", HOST, "--peer", PEER, "--build-root", str(self.root), "--report-sha256", self.pin]
        ok = subprocess.run(args, capture_output=True, text=True, check=True)
        self.assertTrue(redacted(ok.stdout + ok.stderr, self.root))
        report = review(paths, self.root, self.pin, HOST, PEER, taps)
        self.assertEqual(json.loads(ok.stdout), json.loads(json.dumps(report)))
        taps["p4"]["path"].write_bytes(b"truncated")
        bad = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertFalse(bad.stdout)
        self.assertTrue(redacted(bad.stderr, self.root))


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        for delayed in (False, True):
            with TemporaryDirectory() as tmp:
                rehearse(Path(tmp).resolve(), Path(sys.argv[2]).resolve(), sys.argv[4], delayed=delayed)
        print("PASS  eight simulated cold starts with paired console and tap evidence, normal and delayed carrier")
    else:
        unittest.main()
