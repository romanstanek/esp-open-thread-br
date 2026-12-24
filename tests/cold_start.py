"""Simulated power edges and read-only console replies. No serial or network access."""
from datetime import datetime, timezone
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from cold_start import collect, review, review_window, PROFILES, SECOND
from handoff_peers import build_directory, qualified_candidate
from recovery_images import bind, fixture
from soak_fixtures import add_echo_history

cold = fixture("restore")
HOST, PEER = "fd11::1", "fd22::ab"
NOON = int(datetime(2026, 12, 23, 20, tzinfo=timezone.utc).timestamp()) * SECOND


class Bench:
    def __init__(self, root, board, images, *, builds=None):
        self.board = board
        self.now = NOON - 65 * SECOND
        self.cuts = self.probes = 0
        self.phase = "before"
        self.replies = {}
        cold["fixture"](root, board, counters=cold["MAC"] + cold["SPINEL"], boot_check=True)
        bind(root, cold, images[board], "p4_boot_id" if board == "p4" else "uart_boot_id", reboot=True)
        build = (builds if builds is not None else root) / build_directory(board, btmf=True)
        for phase in ("before", "ready", "after"):
            text = (root / (phase + ".log")).read_text()
            status, _, body = text.partition(cold["BOOT"])
            health = body[body.index("health uptime_s="):]
            if phase == "after":
                health = health.replace("=120", "=62").replace("02m00s", "01m02s")
            # Reboot clears the rings. The 8-byte forwarding probes do
            # not contribute to the local 32-byte echo histories.
            health = add_echo_history(health, build, count=16 if phase == "before" else 0)
            self.replies[phase] = {"lab status": status + cold["QUIET"], "lab health": health,
                                   "lab boot": cold["BOOT"], "lab boot check": "boot_check=match"}
            if board == "p4":
                self.replies[phase]["lab usb"] = cold["USB"]

    def time_ns(self):
        return self.now

    def monotonic_ns(self):
        return self.now - NOON + 90 * SECOND

    def exchange(self, board, command):
        assert board == self.board
        self.now += 20_000_000
        if command == "lab rio" and command not in self.replies[self.phase]:
            assert self.phase in ("ready", "after")
            uptime = (self.now - NOON) // 1000 + 60_500_000
            return f"rio epoch=7 installed_us=12000000 advertised_us=11500000 now_us={uptime}\r\n"
        return self.replies[self.phase][command]

    def power(self, board):
        assert board == self.board
        self.cuts += 1
        self.phase = "ready"
        self.now = NOON - 500_000_000
        return dict(cut_ns=NOON - 64 * SECOND, return_ns=NOON - 61 * SECOND)

    def ping(self, host, peer):
        assert (host, peer) == (HOST, PEER)
        self.probes += 1
        self.phase = "after"
        self.now += 2 * SECOND
        return cold["PING"]

    def run(self, path, builds, pin, *, rio=False):
        return collect(path, self.board, builds, pin, HOST, PEER, exchange=self.exchange,
                       power=self.power, ping=self.ping, clock=self, rio=rio)


def replay(root, builds, pin):
    images = qualified_candidate(builds, pin)["app_elf_sha256"]
    for board in PROFILES:
        path = root / (board + ".jsonl")
        bench = Bench(root, board, images, builds=builds)
        fields = " mac_unknown=0 mac_sec=0"
        extended = fields in bench.replies["before"]["lab health"]
        # Pre-boot errors cannot contribute to the post-boot probe interval.
        if extended:
            for phase, counters in (("before", " mac_unknown=9 mac_sec=8"),
                                    ("after", " mac_unknown=1 mac_sec=2")):
                row = bench.replies[phase]
                row["lab health"] = row["lab health"].replace(fields, counters)
        result = bench.run(path, builds, pin)
        assert result == review(path, board, builds, pin, HOST, PEER)
        assert result["boot_check"] and result["power_off_ns"] == 3 * SECOND
        assert result["rcp_coverage_complete"] and result["observed_ready_uptime_s"] == 60
        assert (bench.cuts, bench.probes) == (1, 1) and path.stat().st_mode & 0o777 == 0o600
        assert HOST not in json.dumps(result) and "fedcba9876543210" not in json.dumps(result)
        mac = result["probe_traffic"]["mac"]
        if extended:
            assert (mac["mac_unknown"], mac["mac_sec"]) == (1, 2)
        else:
            assert "mac_unknown" not in mac and "mac_sec" not in mac
        # A consistent but wrong layout must fail before the simulated cut.
        bad = Bench(root, board, images, builds=builds)
        for row in bad.replies.values():
            text = row["lab health"]
            row["lab health"] = (text.replace(fields, "") if extended else
                                 text.replace(" mac_fcs=0", " mac_fcs=0" + fields))
        try:
            bad.run(root / (board + ".bad.jsonl"), builds, pin)
        except ValueError as error:
            assert "MAC counters disagree" in str(error) and not bad.cuts and not bad.probes
        else:
            raise AssertionError("accepted wrong cold-start MAC layout")


class ColdStart(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.images, self.pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)
        self.path = self.root / "power.jsonl"

    def test_four_profiles(self):
        replay(self.root, self.root, self.pin)

    def test_startup_rio(self):
        bench = Bench(self.root, "s3", self.images)
        result = bench.run(self.path, self.root, self.pin, rio=True)
        self.assertEqual(result["rio"], dict(installed_us=12000000, advertised_us=11500000,
                                             gap_us=500000, ready_now_us=60080000, after_now_us=62200000))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([i for i, row in enumerate(rows) if row.get("command") == "lab rio"], [9, 16])
        for i in (9, 16):
            self.assertEqual(rows[i+1]["command"], "lab health")
        command = [sys.executable, str(HERE.parent / "tools" / "cold_start.py"), "s3", str(self.path),
                   "--build-root", str(self.root), "--report-sha256", self.pin,
                   "--host", HOST, "--peer", PEER, "--rio"]
        self.assertEqual(json.loads(subprocess.check_output(command, text=True)), json.loads(json.dumps(result)))
        with self.assertRaises(ValueError):
            review(self.path, "s3", self.root, self.pin, HOST, PEER)
        self.path.write_text(self.path.read_text().replace("advertised_us=11500000", "advertised_us=13000000"))
        later = review(self.path, "s3", self.root, self.pin, HOST, PEER, rio=True)
        self.assertEqual(later["rio"]["gap_us"], -1000000)

    def test_invalid_startup_rio(self):
        bench = Bench(self.root, "mp10", self.images)
        bench.run(self.path, self.root, self.pin, rio=True)
        raw = self.path.read_text()
        for which, old, new in [
            (0, "epoch=7", "epoch=4294967296"), (0, "epoch=7", "epoch=-1"),
            (0, "epoch=7", "epoch=07"), (0, "epoch=7", "epoch=7 epoch=7"),
            (0, "12000000", "0"), (0, "12000000", "60080001"),
            (0, "11500000", "10499999"), (0, "11500000", "60080001"),
            (0, "60080000", "59500000"), (0, "60080000", "60700000"),
            (0, "rio epoch", "Done\nrio epoch"), (0, "rio epoch", "rio unavailable"),
            (1, "epoch=7", "epoch=8"), (1, "12000000", "12000001"),
            (1, "11500000", "11500001"), (1, "62200000", "62500000"),
        ]:
            rows = [json.loads(line) for line in raw.splitlines()]
            row = [r for r in rows if r.get("command") == "lab rio"][which]
            self.assertIn(old, row["reply"])
            row["reply"] = row["reply"].replace(old, new)
            self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            with self.subTest(which=which, new=new), self.assertRaisesRegex(ValueError, "RIO"):
                review(self.path, "mp10", self.root, self.pin, HOST, PEER, rio=True)

    def test_wire_replay(self):
        Bench(self.root, "s3", self.images).run(self.path, self.root, self.pin, rio=True)
        wire = dict(stream=BytesIO(), client_mac="02:00:00:00:00:01", gateway_mac="02:00:00:00:00:02",
                    router=IPv6Address("fe80::2"), uncertainty_ns=500000)
        args = self.path, "s3", self.root, self.pin, HOST, PEER
        with patch("cold_wire.inspect", autospec=True, return_value={"replies": 2}) as inspect:
            with self.assertRaisesRegex(ValueError, "requires startup RIO"):
                review_window(*args, wire=wire)
            with self.assertRaisesRegex(ValueError, "preceded route installation"):
                review_window(*args, rio=True, wire=wire)
            inspect.assert_not_called()
            # The second clock reading tightens the lower bound by 5 ms.
            raw = self.path.read_text().replace("advertised_us=11500000", "advertised_us=13000000")
            self.path.write_text(raw.replace("now_us=62200000", "now_us=62195000"))
            result, window = review_window(*args, rio=True, wire=wire)
            self.assertEqual(result["wire"], {"replies": 2})
            self.assertEqual(window[0], NOON - 65 * SECOND)
            inspect.assert_called_once_with(
                wire["stream"], IPv6Address(HOST), IPv6Address(PEER), wire["client_mac"], wire["gateway_mac"],
                wire["router"], cut_ns=NOON - 64 * SECOND, return_ns=NOON - 61 * SECOND,
                earliest_ns=NOON - 47_615_000_000, latest_ns=NOON - 47_400_000_000,
                ping_start_ns=NOON - 380_000_000, ping_end_ns=NOON + 1_620_000_000,
                rtts_ns=[30_000_000, 32_000_000], reply_ns=[NOON, NOON + SECOND],
                reply_order=(0, 1), hops=[254, 254],
                link_up_ns=None, uncertainty_ns=wire["uncertainty_ns"])
            inspect.side_effect = ValueError("missing wire evidence")
            with self.assertRaisesRegex(ValueError, "missing wire evidence"):
                review_window(*args, rio=True, wire=wire)

    def test_wire_carrier_bound(self):
        delayed = run_path(str(HERE / "cold_carrier.py"))["Delayed"]
        bench = delayed(self.root, "s3", self.images)
        collect(self.path, "s3", self.root, self.pin, HOST, PEER, exchange=bench.exchange,
                power=bench.power, carrier=bench.carrier, ping=bench.ping, clock=bench, rio=True)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        up = NOON + bench.offset - 50_050_000_000
        for row in rows:
            if "link_up_ns" in row:
                row["link_up_ns"] = up
            if row.get("command") == "lab rio":
                row["reply"] = row["reply"].replace("12000000", "10500000").replace("11500000", "10500000")
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        wire = dict(stream=BytesIO(), client_mac="02:00:00:00:00:01", gateway_mac="02:00:00:00:00:02",
                    router=IPv6Address("fe80::2"), uncertainty_ns=500000)
        with patch("cold_wire.inspect", autospec=True) as inspect:
            review_window(self.path, "s3", self.root, self.pin, HOST, PEER, delayed=True, rio=True, wire=wire)
        bounds = inspect.call_args.kwargs
        self.assertEqual(bounds["return_ns"], NOON + bench.offset - 61 * SECOND)
        self.assertEqual(bounds["link_up_ns"], up)
        self.assertEqual(bounds["earliest_ns"], up)
        self.assertEqual(bounds["latest_ns"], NOON + bench.offset - 49_900_000_000)

    def test_rio_missing_before_ping(self):
        bench = Bench(self.root, "p4", self.images)
        bench.replies["ready"]["lab rio"] = "rio unavailable"
        with self.assertRaisesRegex(ValueError, "RIO"):
            bench.run(self.path, self.root, self.pin, rio=True)
        self.assertEqual((bench.cuts, bench.probes), (1, 0))

    def test_delayed_carrier_with_rio(self):
        delayed = run_path(str(HERE / "cold_carrier.py"))["Delayed"]
        bench = delayed(self.root, "s3", self.images)
        report = collect(self.path, "s3", self.root, self.pin, HOST, PEER, exchange=bench.exchange,
                         power=bench.power, carrier=bench.carrier, ping=bench.ping, clock=bench, rio=True)
        self.assertEqual(report, review(self.path, "s3", self.root, self.pin, HOST, PEER,
                                        rio=True, delayed=True))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        edge, = (row for row in rows if "link_up_ns" in row)
        # Whole seconds permit this time. The RIO clock places restore
        # completion 150 ms before the claimed carrier return.
        edge["link_up_ns"] = NOON + bench.offset - 50 * SECOND + 150_000_000
        self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
        with self.assertRaisesRegex(ValueError, "before carrier return"):
            review(self.path, "s3", self.root, self.pin, HOST, PEER, rio=True, delayed=True)

    def test_stop_before_cut(self):
        for cmd, bad in (("lab boot check", "boot_check=unverified"), ("lab status", "wrong board"),
                         ("lab health", "partial")):
            bench = Bench(self.root, "s3", self.images)
            bench.replies["before"][cmd] = bad
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                bench.run(self.root / cmd, self.root, self.pin)
            self.assertEqual((bench.cuts, bench.probes), (0, 0))
        bench = Bench(self.root, "p4", self.images)
        with self.assertRaises(ValueError):
            bench.run(self.path, self.root, "0"*64)
        with self.assertRaises(FileExistsError):
            bench.run(self.path, self.root, self.pin)
        self.assertEqual(bench.cuts, 0)

    def test_stop_before_ping(self):
        for i, (old, new) in enumerate((("0123456789abcdef", "fedcba9876543210"),
                                        ("armed", "unarmed"), ("fd22", "fd23"))):
            bench = Bench(self.root, "mp10", self.images)
            state = bench.replies["ready"]
            state["lab status"] = state["lab status"].replace(old, new)
            with self.subTest(old=old), self.assertRaises(ValueError):
                bench.run(self.root / str(i), self.root, self.pin)
            self.assertEqual((bench.cuts, bench.probes), (1, 0))

    def test_restore_precedes_first_status(self):
        # The two intervening commands take 2.04 s. A status claiming
        # completion at the later health uptime cannot be genuine.
        class SlowBootRead(Bench):
            def exchange(self, board, command):
                if self.phase == phase and command == "lab boot":
                    self.now += 2 * SECOND
                return super().exchange(board, command)

        for phase, finished, expected in (("before", 900000, (0, 0)),
                                          ("ready", 60000, (1, 0)),
                                          ("after", 62000, (1, 1))):
            bench = SlowBootRead(self.root, "s3", self.images)
            if phase == "before":
                bench.now -= 2 * SECOND
            status = bench.replies[phase]["lab status"]
            armed = cold["ARMED"].replace("finished_ms=10500", f"finished_ms={finished}")
            bench.replies[phase]["lab status"] = armed + "\n" + status.partition("\n")[2]
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, "restore and health"):
                bench.run(self.root / phase, self.root, self.pin)
            self.assertEqual((bench.cuts, bench.probes), expected)

    def test_restore_clock_allowance(self):
        Bench(self.root, "s3", self.images).run(self.path, self.root, self.pin)
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        # Move the first status two seconds earlier. At health uptime
        # 900 s, completion must precede 901 s + 100 ms - 2.04 s.
        for key in ("start", "end"):
            rows[0][key] = [v - 2 * SECOND for v in rows[0][key]]
        for index in (0, 4):
            armed = cold["ARMED"].replace("finished_ms=10500", "finished_ms=899059")
            rows[index]["reply"] = rows[index]["reply"].replace("boot_restore=not_started", armed)
        raw = "".join(json.dumps(row)+"\n" for row in rows)
        self.path.write_text(raw)
        review(self.path, "s3", self.root, self.pin, HOST, PEER)
        self.path.write_text(raw.replace("finished_ms=899059", "finished_ms=899060"))
        with self.assertRaisesRegex(ValueError, "restore and health"):
            review(self.path, "s3", self.root, self.pin, HOST, PEER)

    def test_close_brackets_and_recent_cut(self):
        Bench(self.root, "s3", self.images).run(self.path, self.root, self.pin)
        raw = self.path.read_text()
        for index in (4, 10, 16):
            rows = [json.loads(line) for line in raw.splitlines()]
            rows[index]["reply"] = rows[index]["reply"].replace("matter_grants=0", "matter_grants=1")
            self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "grant"):
                review(self.path, "s3", self.root, self.pin, HOST, PEER)
        for change in ("unarmed", "duplicate", "too early"):
            rows = [json.loads(line) for line in raw.splitlines()]
            if change == "unarmed":
                rows[10]["reply"] = rows[10]["reply"].replace("armed", "unarmed")
            elif change == "duplicate":
                rows[10]["reply"] += cold["ARMED"] + "\n"
            else:
                for index in (6, 10):
                    rows[index]["reply"] = rows[index]["reply"].replace("finished_ms=10500", "finished_ms=60999")
            self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "restore"):
                review(self.path, "s3", self.root, self.pin, HOST, PEER)
        rows = [json.loads(line) for line in raw.splitlines()]
        for row in rows[:5]:
            for key in ("start", "end"):
                row[key] = [v - 20 * SECOND for v in row[key]]
        self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
        with self.assertRaisesRegex(ValueError, "stale"):
            review(self.path, "s3", self.root, self.pin, HOST, PEER)

    def test_reject_inconsistent_timeline(self):
        Bench(self.root, "s3", self.images).run(self.path, self.root, self.pin)
        raw = self.path.read_text()
        for change in ("power", "timestamp", "clock", "boot", "extra"):
            rows = [json.loads(line) for line in raw.splitlines()]
            if change == "power":
                rows[5]["return_ns"] += 10 * SECOND
            elif change == "timestamp":
                rows[11]["reply"] = rows[11]["reply"].replace("12:00:", "12:01:")
            elif change == "clock":
                rows[-1]["end"][0] += SECOND
            elif change == "boot":
                rows[-1]["reply"] = rows[0]["reply"]
            else:
                rows.append(rows[-1])
            self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            with self.subTest(change=change), self.assertRaises(ValueError):
                review(self.path, "s3", self.root, self.pin, HOST, PEER)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
        with tempfile.TemporaryDirectory() as tmp:
            replay(Path(tmp), Path(sys.argv[2]).resolve(), sys.argv[4])
            print("PASS  four simulated cold starts with pinned live profile checks, power edges and two echoes each")
    else:
        unittest.main()
