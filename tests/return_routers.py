"""Synthetic console timestamps for a leader preserving its partition across a return."""
import json
from itertools import permutations
from pathlib import Path
import re
from runpy import run_path
import tempfile
import unittest

cut = run_path(str(Path(__file__).with_name("power_survivor.py")))
Console, BOARDS, BASE, S, MS, HOST, PEER, LABELS = (
    cut[k] for k in ("Console", "BOARDS", "BASE", "S", "MS", "HOST", "PEER", "LABELS"))
from return_routers import collect, review
from soak_fixtures import add_echo_history

RETURN = BASE + 300*S
FIRST = BASE + 330500*MS
ARMED = ("boot_restore=armed started_ms=1000 finished_ms=13000 role_waits=10 link_waits=0 "
         "role_retries=0 link_retries=0\n")


def fixture(root, boards, builds=None, *, tagged=(), report_sha256=None):
    console = Console(root, boards, builds, tagged=tagged)

    def exchange(board, command):
        if board == boards[1]:
            text = console.exchange(board, command)
            if console.t > 400*S:
                text = text.replace("requests=182 replies=207", "requests=272 replies=307")
            return text
        assert console.t > 400*S
        if command == "lab health":
            key = next(k for k, name in LABELS.items() if name == board)
            console.lab.fleet.roles[key] = "router"
            console.lab.t = console.t // S - 300 - 3600
            console.t += 100*MS
            # The returning router starts a fresh ring after power-on.
            text = add_echo_history(console.lab.health(key), console.builds[board], count=0)
            return text.replace("ip_tx_ok=1 ", "ip_tx_ok=70 ").replace(
                "ip_rx_ok=1 ", "ip_rx_ok=60 ")
        assert command == "lab status"
        text = console.exchange(board, command).replace("role=leader", "role=router")
        text = re.sub(r"rloc16=....", "rloc16=1400", text)
        text = text.replace("requests=182 replies=207", "requests=62 replies=52")
        return ARMED + text.partition("election ")[0] + (
            "election promotions=0 enqueued=0 reinjected=0 expired=0 cancelled=0 full=0 no_memory=0 max_wait_ms=0\n")

    with tempfile.TemporaryDirectory() as tmp:
        prior, path = Path(tmp) / "prior", Path(tmp) / "polls"
        options = {}
        ready = []
        def pre_cut(board, command):
            if command == "lab boot check":
                assert board == boards[0]
                console.t += 100*MS
                return "boot_check=match\n"
            return console.exchange(board, command)

        if report_sha256 is not None:
            console.t -= 200*MS
            options = dict(builds=root, report_sha256=report_sha256, ready=lambda: ready.append(console.t))
        cut["collect"](prior, boards, pre_cut, 240, clock=console, **options)
        assert ready == ([-2700*MS] if options else [])
        console.t = 250*S
        collect(path, boards, exchange, 180, clock=console)
        assert path.stat().st_mode & 0o777 == 0o600
        return prior.read_text().splitlines(), path.read_text().splitlines()


class Return(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prior, self.lines = fixture(self.root, BOARDS)

    def check(self, lines, *, prior=None, power=RETURN, positive=FIRST):
        return review(lines, BOARDS, self.root, False, HOST, PEER, power,
                      self.prior if prior is None else prior, first_positive_ns=positive)

    def test_rejoin(self):
        cut["review"](self.prior, BOARDS, self.root, False, HOST, PEER, cut["Survivor"].cut)
        before, after, result = self.check(self.lines)
        self.assertEqual((before, after), (BASE + 250300*MS, BASE + 430100*MS))
        self.assertEqual(result["forwarding"], dict(requests=90, replies=100, denied=0))
        self.assertEqual(result["returned_forwarding"], dict(requests=62, replies=52, denied=0))
        self.assertEqual(result["health"]["usb_intervals"], 2)
        self.assertEqual(result["health"]["rcp_intervals"], 2)
        self.assertIsNone(result["health"]["mac_errors"])
        self.assertTrue(result["locator_changed"])
        unchanged = [line.replace("rloc16=1400", "rloc16=0c00") for line in self.lines]
        self.assertFalse(self.check(unchanged)[2]["locator_changed"])
        for secret in ("fd01:", "test radio", "1400", str(BASE), str(self.root)):
            self.assertNotIn(secret, json.dumps(result))

    def test_return_identity(self):
        for i, old, new in (
                (0, "role=leader", "role=router"), (5, "partition=0", "partition=17"),
                (0, "requests=182", "requests=181"), (5, "replies=307", "replies=206"),
                (0, "promotions=1", "promotions=2"), (5, "rcp=test", "rcp=wrong"),
                (3, "app_elf_sha256=", "app_elf_sha256=0"), (3, "rcp=test", "rcp=other"),
                (3, "channel=20", "channel=21"), (3, "role=router", "role=leader"),
                (3, "partition=0", "partition=17"), (3, "rloc16=1400", "rloc16=1000"),
                (3, "fd01:abcd", "fd01:1234"), (3, "routes ready", "routes inactive"),
                (3, "boot_restore=armed", "boot_restore=unarmed"), (3, "finished_ms=13000", "finished_ms=40000"),
                (3, "promotions=0", "promotions=1"), (3, "app_elf_sha256=", "lab auto\napp_elf_sha256="),
                (3, "role_waits=10", "role_waits=100"), (4, "reset=poweron reset_code=1", "reset=sw reset_code=3"),
                (4, "role=router", "role=leader"), (4, "rcp_reset=0", "rcp_reset=1"),
                (1, "mle_leader=1", "mle_leader=2"), (2, "usb_reopens=0", "usb_reopens=1"),
                (2, "mle_detached=0", "mle_detached=1"), (2, "role=leader", "role=router")):
            lines = self.lines.copy()
            self.assertIn(old, lines[i])
            lines[i] = lines[i].replace(old, new)
            with self.subTest(i=i, field=old), self.assertRaises(ValueError):
                self.check(lines)

    def test_all_pairs(self):
        for boards in permutations(LABELS.values(), 2):
            with self.subTest(boards=boards), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                prior, lines = fixture(root, boards)
                _, _, result = review(lines, boards, root, False, HOST, PEER, RETURN, prior,
                                      first_positive_ns=FIRST)
                self.assertEqual(result["forwarding"]["requests"], 90)
                self.assertEqual(result["returned_forwarding"]["requests"], 62)

    def test_times(self):
        # A new boot 50 seconds after power return cannot account for
        # A's first advertisement at +30.5 seconds.
        lines = self.lines.copy()
        lines[4] = lines[4].replace("uptime_s=130 uptime=0d00h02m10s", "uptime_s=80 uptime=0d00h01m20s")
        lines[4] = lines[4].replace("sample_s=130", "sample_s=80")
        with self.assertRaisesRegex(ValueError, "inconsistent with advertisement"):
            self.check(lines)
        for power in (BASE + 249*S, RETURN + 3*S):
            with self.assertRaises(ValueError):
                self.check(self.lines, power=power)
        for i, shift in ((0, -20*S), (1, 4*S), (2, -15*S), (4, 4*S)):
            rows = list(map(json.loads, self.lines))
            for row in rows[i:]:
                for key in ("start", "end"):
                    row[key] = [v + shift for v in row[key]]
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.check(map(json.dumps, rows))
        rows = list(map(json.loads, self.lines))
        rows[0]["end"][0] += 101*MS
        with self.assertRaises(ValueError):
            self.check(map(json.dumps, rows))
        for lines in (self.lines[:-1], self.lines[1:], self.lines[::-1], self.lines + self.lines[:1]):
            with self.assertRaises(ValueError):
                self.check(lines)

    def test_exclusive(self):
        path = self.root / "existing"
        path.write_text("original")
        with self.assertRaises(FileExistsError):
            collect(path, BOARDS, self.fail, 10)
        self.assertEqual(path.read_text(), "original")


if __name__ == "__main__":
    unittest.main()
