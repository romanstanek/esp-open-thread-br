"""Offline controls for one synthetic guarded cut with an edited discovery endpoint."""
import json
from pathlib import Path
import re
import subprocess
import sys
from runpy import run_path
import tempfile
import unittest


scenario = run_path(str(Path(__file__).with_name("power_discovery.py")))


def mac(frame, address, *, destination=False):
    stamp, packet = frame
    pos = 0 if destination else 6
    return stamp, packet[:pos] + address + packet[pos+6:]


def at(frame, stamp):
    return stamp, frame[1]


class Controls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        builds, cls.pin = scenario["case"]["candidate"](cls.root)
        cls.row, cls.frames, cls.log = scenario["fixture"](cls.root, cls.root, builds, cls.pin)
        # Exercise the same parser and candidate before any mutations.
        cls.replay(cls.frames)

    @classmethod
    def replay(cls, frames):
        return scenario["verify"](cls.root, cls.root, cls.pin, cls.row.copy(), frames.copy(), cls.log)

    def test_saved_paired_trial(self):
        a, b = self.row["departing"], self.row["surviving"]
        path = self.root / f"{a}-{b}-8"
        (path / "combined.pcap").write_bytes(scenario["case"]["pcap"](self.frames))
        (path / "udp.jsonl").write_text(self.log)
        gateways = scenario["gateways"]
        cli = [sys.executable, "-B", scenario["power_return"].__file__, "combined.pcap", "return.pcap",
               str(scenario["HOST"]), str(scenario["PEER"]), "--macs", scenario["case"]["MACS"][0],
               gateways[a]["mac"], gateways[b]["mac"], "--routers", gateways[a]["router"], gateways[b]["router"],
               "--boards", a, b, "--size", "8", "--cut-ping", "ping.log", "--ping", "return-ping.log",
               "--cut-polls", "polls.jsonl", "--polls", "return.jsonl", "--build-root", self.root,
               "--btmf", "--discovery-edit", "udp.jsonl", "desk", "lab-node", "12347", "v=1", "v=2"]
        for name in ("cut_ns", "return_ns", "cut_count", "count"):
            cli.extend(["--" + name.replace("_", "-"), str(self.row[name])])
        command = cli + ["--report-sha256", self.pin]
        result = json.loads(subprocess.check_output(command, cwd=path))
        self.assertEqual(result["discovery"], self.replay(self.frames))
        self.assertTrue(result["discovery"]["echo"]["survivor_mac_checked"])
        for bad in (cli, cli + ["--report-sha256", "0" * 64], command):
            if bad is command:
                (path / "udp.jsonl").write_text("{}\n")
            proc = subprocess.run(bad, cwd=path, capture_output=True)
            self.assertEqual(proc.returncode, 2)
            self.assertFalse(proc.stdout)
            self.assertNotIn(str(self.root).encode(), proc.stderr)

    def test_cut_boundary(self):
        cut = self.row["cut_ns"]
        for key, stamp in (("original", cut), ("original", cut+1), ("replacement", cut-1),
                           ("replacement", cut)):
            with self.subTest(key=key, stamp=stamp), self.assertRaises(ValueError):
                self.replay(dict(self.frames, **{key: at(self.frames[key], stamp)}))

    def test_replacement_after_confirmed_promotion(self):
        # The fixture's first confirmed survivor leader poll ends 127 s
        # after the cut. A complete record set alone cannot establish that.
        end = self.row["cut_ns"] + 127 * scenario["S"]
        for delta in (-1, 0, 1):
            frames = dict(self.frames, replacement=at(self.frames["replacement"], end + delta))
            with self.subTest(delta=delta):
                if delta > 0:
                    self.replay(frames)
                else:
                    with self.assertRaisesRegex(ValueError, "outside survivor window"):
                        self.replay(frames)

    def test_wrong_survivor(self):
        # Keep both the replacement's MAC and the UDP return path consistent
        # with each other. They still disagree with the power trial's gateway.
        wrong = bytes.fromhex("0200000000ee")
        frames = self.frames.copy()
        for key in ("replacement", "srv", "txt", "request", "reply"):
            frames[key] = mac(frames[key], wrong, destination=key == "request")
        with self.assertRaises(ValueError):
            self.replay(frames)

    def test_stale_udp_client(self):
        # The controller is consistent in both directions but no longer
        # matches the wired MAC used by the ICMP power-cut trial.
        wrong = bytes.fromhex("0200000000ed")
        frames = dict(self.frames, request=mac(self.frames["request"], wrong),
                      reply=mac(self.frames["reply"], wrong, destination=True))
        with self.assertRaisesRegex(ValueError, "wrong UDP client MAC"):
            self.replay(frames)

    def poll_file(self):
        path = self.root / "mp10-p4-8/polls.jsonl"
        self.addCleanup(path.write_bytes, path.read_bytes())
        return path

    def test_contradictory_service_status(self):
        path = self.poll_file()
        original = path.read_text()
        for before, after in (("service_requests=1", "service_requests=0"),
                              ("service_replies=1", "service_replies=2"),
                              ("service_errors=0", "service_errors=1"),
                              ("auto_matter=1", "auto_matter=0"),
                              ("matter_peers=1", "matter_peers=2"),
                              ("matter_grants=1", "matter_grants=2"),
                              ("manual_service_reports=0", "manual_service_reports=1")):
            with self.subTest(field=before):
                prefix, found, suffix = original.rpartition(before)
                self.assertTrue(found)
                path.write_text(prefix + after + suffix)
                with self.assertRaises(ValueError):
                    self.replay(self.frames)
        path.write_text(re.sub(r"matter_remaining_ms=\d+", "matter_remaining_ms=250000", original))
        with self.assertRaisesRegex(ValueError, "inconsistent service timer"):
            self.replay(self.frames)

    def test_echo_must_finish_before_last_wired_reply(self):
        path = self.poll_file()
        original = path.read_text()
        end = max(t for k, (t, _) in self.frames.items() if isinstance(k, int))
        # Preserve the observed RTT and all publication lifetimes. Only the
        # ordering relative to the last power-cut echo changes.
        for delta in (-1, 0, 1):
            frames = self.frames.copy()
            shift = end + delta - frames["reply"][0]
            for key in ("request", "reply"):
                stamp, packet = frames[key]
                frames[key] = stamp + shift, packet
            with self.subTest(delta=delta):
                if delta < 0:
                    with self.assertRaisesRegex(ValueError, "outside echo window"):
                        self.replay(frames)
                    samples = [json.loads(line) for line in original.splitlines()]
                    for sample in samples:
                        for key in ("request", "reply"):
                            field = "service_requests" if key == "request" else "service_replies"
                            count = int(sample["end"][0] >= frames[key][0])
                            sample["reply"] = re.sub(field + "=[01]", f"{field}={count}", sample["reply"])
                    path.write_text("".join(json.dumps(s) + "\n" for s in samples))
                    self.replay(frames)
                else:
                    with self.assertRaisesRegex(ValueError, "outside survivor window"):
                        self.replay(frames)

    def test_one_way(self):
        old = self.frames["original"][1][6:12]
        for key in ("request", "reply"):
            with self.subTest(key=key, fault="missing"), self.assertRaises(ValueError):
                frames = self.frames.copy()
                del frames[key]
                self.replay(frames)
            with self.subTest(key=key, fault="old path"), self.assertRaises(ValueError):
                frames = self.frames.copy()
                frames[key] = mac(frames[key], old, destination=key == "request")
                self.replay(frames)

    def test_incomplete_edit(self):
        # A full SRV edit has arrived. A TXT edit arriving at or just after
        # the request cannot justify it even though it precedes the reply.
        sent = self.frames["request"][0]
        for delta in (0, 1):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.replay(dict(self.frames, txt=at(self.frames["txt"], sent + delta)))


if __name__ == "__main__":
    unittest.main()
