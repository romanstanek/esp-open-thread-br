"""Exercise clean gateway changes and a complete synthetic smoke replay."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from soak_fixtures import TASKS, mesh, record, wired

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from fleet_endurance import build_directory
from soak_paths import summarize


class Paths(unittest.TestCase):
    def test_lossless_changes(self):
        # Requests move first, replies catch up, both return, then traffic
        # is mixed. Shifts within mixed intervals also change distributions.
        mp = [(40, 40), (40, 40), (0, 40), (0, 0), (40, 40), (25, 40), (24, 40), (24, 40)]
        traces = {}
        for board in ("mp10", "p4"):
            rows = []
            for requests, replies in mp:
                if board == "p4":
                    requests, replies = 40 - requests, 40 - replies
                rows.append([requests, replies, 0])
            traces[board] = rows
        result = summarize(traces, 9)
        self.assertEqual(result["intervals"], 8)
        self.assertEqual(result["same_gateway_intervals"], 4)
        self.assertEqual(result["split_intervals"], 1)
        self.assertEqual(result["mixed_intervals"], 3)
        self.assertEqual(result["changes"], dict(requests=4, replies=2))
        self.assertEqual([run["sample_bounds"] for run in result["runs"]],
                         [[0, 2], [2, 3], [3, 4], [4, 5], [5, 6], [6, 8]])
        self.assertEqual(result["runs"][1]["requests"], dict(mp10=0, p4=40))
        self.assertEqual(result["runs"][-1]["requests"], dict(mp10=24, p4=16))
        with self.assertRaises(ValueError):
            summarize(traces, 8)

    def test_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = [(0, dict(mode="smoke", span=60, interval=30)), (4, dict(sample=0)),
                      (10, dict(probes=0, results=dict(m=True, p=True, s1232=True, w8=True))),
                      (34, dict(sample=1)),
                      (40, dict(probes=1, results=dict(m=True, p=True, s8=True, w1232=True))),
                      (64, dict(sample=2)), (65, dict(completed=True, probe_anomalies=0))]
            timeline = root / "timeline.jsonl"
            timeline.write_text("".join(json.dumps(dict(utc=f"2026-12-22T20:{s//60:02}:{s%60:02}Z", **row))
                                        + "\n" for s, row in events))
            for i, board in enumerate(TASKS, 1):
                build = root / build_directory(board)
                build.mkdir()
                (build / "open_br_ping.elf").write_bytes(board.encode())
                digest = hashlib.sha256(board.encode()).hexdigest()
                role = "leader" if board == "s3" else "router"
                gateway = board in ("mp10", "p4")
                routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\n" if gateway else ""
                with (root / (board + ".log")).open("w") as out:
                    for n in range(3):
                        requests = 4 if (board == "mp10" and n >= 1) or (board == "p4" and n == 2) else 0
                        replies = 4 * n if board == "mp10" else 0
                        status = (f"app_elf_sha256={digest}\nhost=fixture role={role} channel=20 rcp=private-marker\n"
                                  f"thread_router rloc16={i << 10:04x} partition=17\n{routes}Route update failures=0\n"
                                  f"lab enabled={int(gateway)} requests={requests} replies={replies} denied=0\n")
                        health = record(board, n, 30).replace("role=router", "role=" + role)
                        out.write(status + health.replace("m00s", f"m{n % 2 * 30:02}s") + status)
            (root / "wired.txt").write_text("".join(
                wired(5 + 30 * i + 2 * j, f"fd22::{j+1}", 1232 if i == j else 8)
                for i in range(2) for j in range(2)))
            (root / "mesh.txt").write_text("".join(mesh(f"fd33::{j+1}", i) for i in range(2) for j in range(2)))
            cmd = [sys.executable, "-B", TOOLS / "soak_paths.py", "smoke", root, "--build-root", root]
            output = subprocess.check_output(cmd, text=True)
            for hidden in ("private-marker", "fd22", "2026-", digest, tmp):
                self.assertNotIn(hidden, output)
            result = json.loads(output)
            self.assertTrue(result["diagnostic_only"])
            self.assertEqual(result["changes"], dict(requests=1, replies=0))
            self.assertEqual(result["split_intervals"], 1)
            log = root / "p4.log"
            good = log.read_text()
            log.write_text(good.replace("ip_tx_ok=2", "ip_tx_ok=1"))
            for extra in ([], ["--progress"]):
                self.assertEqual(subprocess.run(cmd + extra, capture_output=True).returncode, 2)
            log.write_text(good)
            timeline.write_text("".join(timeline.read_text().splitlines(keepends=True)[:-1]))
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
            self.assertTrue(json.loads(subprocess.check_output(cmd + ["--progress"]))["progress"])
            loss = cmd + ["--progress", "--diagnose-loss"]
            self.assertEqual(subprocess.run(cmd + ["--diagnose-loss"], capture_output=True).returncode, 2)
            timeline.write_text(timeline.read_text().replace('"m": true', '"m": false', 1))
            self.assertEqual(subprocess.run(loss, capture_output=True).returncode, 2)
            mesh_log = root / "mesh.txt"
            missing = "ot ping fd33::1 32 1 1 64 1\n1 packets transmitted, 0 packets received. Packet loss = 100.0%.\nDone\nopen-br> "
            mesh_log.write_text(mesh_log.read_text().replace(mesh("fd33::1", 0), missing))
            self.assertEqual(subprocess.run(cmd + ["--progress"], capture_output=True).returncode, 2)
            self.assertEqual(json.loads(subprocess.check_output(loss))["mesh_losses"], 1)
            log.write_text(good.replace("requests=4", "requests=3"))
            for extra in (["--progress", "--diagnose-loss"], ["--private-marker"]):
                error = subprocess.run(cmd + extra, capture_output=True, text=True)
                self.assertEqual(error.returncode, 2)
                self.assertFalse(error.stdout)
                self.assertNotIn("private-marker", error.stderr)


if __name__ == "__main__":
    unittest.main()
