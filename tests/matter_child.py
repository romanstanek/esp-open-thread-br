"""Join simulated Thread parent observations to pinned Ethernet commissioning evidence."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from matter_child import collect
from matter_commands import verify
from matter_grants import GatewayPair, STATUS

transcript = run_path(str(HERE / "sleepy_child.py"))["transcript"]
AGE = "         2 |     3 |"


def observations(lab, root, *, rows=None, labels=("a", "b"), prefix="child"):
    """Simulate the two lights roaming between the selected gateway parents."""
    rows = rows or lab.rows
    endpoints = lab.endpoints
    paths = []
    for phase, label, stamp in zip(("before", "after"), labels,
                                   (rows[0]["started_ms"] - 10, rows[-1]["completed_ms"] + 10)):
        board = lab.pair.boards[label]
        path = root / "-".join((prefix, *lab.pair.boards.values(), phase))
        status = lab.exchange(label, STATUS)
        parent = int(status.split("rloc16=")[1][:4], 16)
        raw = transcript(board, parent, 2)
        table, childip = raw.split("open-br> ot child table\n")[1].split("ot childip\n")
        if phase == "after":
            # The sleepy light was last heard during its final command, milliseconds earlier.
            table = table.replace(AGE, "         0 |     3 |")
        childip = childip.replace("fd22::3", str(endpoints[1])).replace("fd22:0:0:0:0:0:0:4", str(endpoints[2]))
        replies = {STATUS: status, "ot child table": table, "ot childip": childip}

        def exchange(selected, command):
            assert selected == board
            return replies[command]

        lab.ticks = stamp * 5
        collect(path, board, exchange, clock=lab)
        paths.append(path)
    return tuple(paths)


class MatterChild(unittest.TestCase):
    def setUp(self):
        from matter_gateways import Bench, MACS, fixture

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.images, pin = run_path(str(HERE / "power_return.py"))["candidate"](self.root)
        self.lab = Bench(GatewayPair(self.root, pin, ("s3", "p4")))
        self.macs, self.fixture = MACS, fixture
        self.log = self.root / "grants"
        self.lab.capture(self.log)
        self.paths = observations(self.lab, self.root)

    def review(self, paths):
        lab = self.lab
        return verify(BytesIO(lab.wire), *lab.endpoints, self.macs, lab.path, lab.commands,
                      grants=[self.log], pair=lab.pair, child_observations=paths)

    def test_roaming_and_stable_parent(self):
        report = self.review(self.paths)
        self.assertEqual(report["grant_windows"][0]["commands"], 6)
        self.assertEqual(report["child"], dict(parent_changed=True, locator_changed=True,
            before=dict(board="s3", age_s=2, timeout_s=240, always_on_seen=True),
            after=dict(board="p4", age_s=0, timeout_s=240, always_on_seen=True)))
        for secret in ("a672a601d2ce37d8", "4ecede68435358ac", "boot_id", "fd00:"):
            self.assertNotIn(secret, json.dumps(report))
        for path in self.paths:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            observations(self.lab, self.root)
        stable = observations(self.lab, self.root, labels=("b", "b"), prefix="stable")
        self.assertFalse(self.review(stable)["child"]["parent_changed"])

    def test_identity_mismatch(self):
        path = self.paths[1]
        original = path.read_text()
        for old, new in (('"p4"', '"mp10"'), (self.images["p4"], self.images["s3"]),
                         ("b"*16, "c"*16), ("partition=12", "partition=11"),
                         ("channel=20", "channel=21"), ("rcp=test", "rcp=other"),
                         ("a672a601d2ce37d8", "a672a601d2ce37d9"),
                         ("4ecede68435358ac", "4ecede68435358ad"),
                         ("fd00:2::4", "fd00:2::5"), ("0801: fd00:2::3", "0802: fd00:2::3")):
            self.assertIn(old, original)
            path.write_text(original.replace(old, new))
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.review(self.paths)

    def test_cli_requires_grants_and_selected_fleet(self):
        wire, commands = self.root / "wire", self.root / "commands"
        wire.write_bytes(self.lab.wire)
        commands.write_text(self.lab.commands)
        args = [sys.executable, "-B", HERE.parent / "tools/matter_commands.py", wire,
                *map(str, self.lab.endpoints), "--macs", *self.macs, "--expect-path", *self.lab.path,
                "--commands", commands, "--child-observations", *self.paths]
        selection = ["--build-root", self.root, "--report-sha256", self.lab.pair.pin, "--gateways", "s3", "p4"]
        grants = ["--grants", self.log]
        self.assertEqual(json.loads(subprocess.check_output(args + selection + grants)), self.review(self.paths))
        for extra in (grants, selection, selection + grants + ["--paired-child-observations", *self.paths]):
            result = subprocess.run(args + extra, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(str(self.root), result.stderr)

    def test_observation_clocks(self):
        for phase, wall, mono in ((0, 10, 10), (1, -10, -10), (0, -30000, -30000),
                                  (1, 30000, 30000), (1, 0, 251)):
            path = self.paths[phase]
            original = path.read_text()
            rows = list(map(json.loads, original.splitlines()))
            for row in rows:
                for key in ("start", "end"):
                    row[key][0] += wall * 10**6
                    row[key][1] += mono * 10**6
            path.write_text(self.fixture["serialize"](*rows))
            with self.subTest(phase=phase, wall=wall, mono=mono), self.assertRaises(ValueError):
                self.review(self.paths)
            path.write_text(original)

    def test_consistent_parent_clocks_must_match_grants(self):
        originals = [path.read_text() for path in self.paths]
        for offset in (250, 251):
            for path, text in zip(self.paths, originals):
                rows = list(map(json.loads, text.splitlines()))
                for row in rows:
                    for key in ("start", "end"):
                        row[key][1] += offset * 10**6
                path.write_text(self.fixture["serialize"](*rows))
            if offset == 250:
                self.review(self.paths)
            else:
                with self.assertRaises(ValueError):
                    self.review(self.paths)

    def test_expiring_child(self):
        path = self.paths[0]
        original = path.read_text()
        self.assertIn(AGE, original)
        path.write_text(original.replace(AGE, "       238 |     3 |"))
        self.review(self.paths)
        path.write_text(original.replace(AGE, "       239 |     3 |"))
        with self.assertRaises(ValueError):
            self.review(self.paths)

    def test_leftover_registration_after_commands(self):
        # The closing table follows the last sleepy command's start by about
        # 100 ms. A row last heard a second or more ago did not relay it.
        path = self.paths[1]
        original = path.read_text()
        fresh = "         0 |     3 |"
        self.assertEqual(original.count(fresh), 2)
        for age in (1, 100, 238):
            path.write_text(original.replace(fresh, f"{age:10d} |     3 |"))
            with self.subTest(age=age), self.assertRaises(ValueError):
                self.review(self.paths)
        # Only the closing table bounds the age. The always-on row stays at 24 s.
        self.assertIn("        24 |     3 |", original)
        rows = list(map(json.loads, original.splitlines()))
        rows[1]["reply"] = rows[1]["reply"].replace(fresh, AGE)
        path.write_text(self.fixture["serialize"](*rows))
        self.assertEqual(self.review(self.paths)["child"]["after"]["age_s"], 0)

    def shift(self, path, tenths):
        rows = list(map(json.loads, path.read_text().splitlines()))
        for row in rows:
            for key in ("start", "end"):
                row[key] = [stamp + tenths * 10**5 for stamp in row[key]]
        path.write_text(self.fixture["serialize"](*rows))
        return rows

    def test_parent_reads_cannot_overlap_grant_exchanges(self):
        grants = list(map(json.loads, self.log.read_text().splitlines()))
        poll = grants[4]
        self.assertEqual((poll["router"], self.lab.pair.boards["a"]), ("a", "s3"))
        path = self.paths[0]
        original = path.read_text()
        # The closing status now coincides with gateway A's live poll on the same console.
        rows = self.shift(path, 60)
        self.assertEqual((rows[-1]["start"], rows[-1]["end"]), (poll["start"], poll["end"]))
        with self.assertRaises(ValueError):
            self.review(self.paths)
        path.write_text(original)
        # A partial overlap with the same poll is also impossible.
        rows = self.shift(path, 61)
        self.assertTrue(poll["start"] < rows[-1]["start"] < poll["end"] < rows[-1]["end"])
        with self.assertRaises(ValueError):
            self.review(self.paths)

    def test_parent_outside_gateway_pair(self):
        path = self.paths[0]
        raw = path.read_text().replace('"s3"', '"waveshare"').replace(self.images["s3"], self.images["waveshare"])
        # Waveshare and S3 have identical UART settings, but distinct locators and ELFs.
        path.write_text(raw)
        with self.assertRaises(ValueError):
            self.review(self.paths)
        rows = list(map(json.loads, raw.splitlines()))
        for row in rows:
            row["reply"] = row["reply"].replace("rloc16=0400", "rloc16=0c00")
            if row["command"] != STATUS:
                row["reply"] = row["reply"].replace("0401", "0c01").replace("0402", "0c02")
        active = self.fixture["serialize"](*rows)
        path.write_text(active.replace("thread=fd00:2::/64", "thread=fd00:3::/64"))
        with self.assertRaises(ValueError):
            self.review(self.paths)
        for row in (rows[0], rows[-1]):
            row["reply"] = row["reply"].split("withdrawal_ra=")[0] + "lab enabled=0 requests=0 replies=0 denied=0"
        path.write_text(self.fixture["serialize"](*rows))
        self.assertEqual(self.review(self.paths)["child"]["before"]["board"], "waveshare")
        # Waveshare has its own console, so its reads may coincide with gateway exchanges.
        self.shift(path, 60)
        self.assertEqual(self.review(self.paths)["child"]["before"]["board"], "waveshare")

    def test_retained_control_keeps_both_child_identities(self):
        lab, fixture = self.lab, self.fixture
        controls, frames = [], []
        for i, row in enumerate(lab.rows):
            if row["action"] == "pair":
                continue
            start = row["started_ms"] + 5000
            result = dict(row, started_ms=start, completed_ms=start + 90)
            peer = lab.endpoints[1 if row["role"] == "always_on" else 2]
            for j, direction in enumerate(("outbound", "inbound")):
                data = fixture["secured"](5+j, i+1)
                result[direction] = dict(count=1, sha256=sha256(len(data).to_bytes(2, "big") + data).hexdigest())
                frames.append(((start+j+1)*10**6, fixture["packet"](peer, bool(j), fixture["B" if j else "A"], data)))
            controls.append(result)
        later = self.root / "later"
        lab.capture(later, rows=controls)
        current = observations(lab, self.root, rows=controls, labels=("b", "a"), prefix="later")

        def replay():
            return verify(BytesIO(fixture["pcap"](frames)), *lab.endpoints, self.macs, lab.path,
                          fixture["serialize"](*controls), grants=[later], pair=lab.pair, child_observations=current,
                          paired_capture=BytesIO(lab.wire), paired_path=lab.path, retained_from=lab.commands,
                          paired_grants=[self.log], paired_child_observations=self.paths)

        report = replay()
        self.assertEqual(report["paired_child"]["after"], dict(report["child"]["before"], age_s=0))
        # Start recovery grant baselines early. Only B overlaps the previous
        # closing parent read. Moving both baselines past it must pass.
        saved = later.read_text()
        last = json.loads(self.paths[1].read_text().splitlines()[-1])
        for delay in (0, 1000000):
            grants = list(map(json.loads, saved.splitlines()))
            delta = last["start"][0] + delay - grants[1]["start"][0]
            for row in grants[:2]:
                for key in ("start", "end"):
                    row[key] = [stamp + delta for stamp in row[key]]
            later.write_text(fixture["serialize"](*grants))
            if delay:
                replay()
            else:
                with self.assertRaises(ValueError):
                    replay()
        later.write_text(saved)
        originals = [path.read_text() for path in current]
        # The recovery baseline closes about 4.6 s after the last initial
        # sleepy command began. An older row predates that exchange.
        current[0].write_text(originals[0].replace(AGE, "         4 |     3 |"))
        replay()
        current[0].write_text(originals[0].replace(AGE, "         5 |     3 |"))
        with self.assertRaises(ValueError):
            replay()
        current[0].write_text(originals[0])
        # Both excerpts still bracket their own commands, but the later
        # "before" observation now precedes the initial "after" observation.
        rows = list(map(json.loads, originals[0].splitlines()))
        for row in rows:
            for key in ("start", "end"):
                row[key] = [stamp - 5 * 10**9 for stamp in row[key]]
        current[0].write_text(fixture["serialize"](*rows))
        with self.assertRaises(ValueError):
            replay()
        for mac in ("a672a601d2ce37d8", "4ecede68435358ac"):
            for path, raw in zip(current, originals):
                path.write_text(raw.replace(mac, "1234567890abcdef"))
            with self.subTest(mac=mac), self.assertRaises(ValueError):
                replay()


if __name__ == "__main__":
    unittest.main()
