"""Exercise clean gateway changes and a complete synthetic smoke replay."""
import hashlib
from datetime import datetime
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from soak_fixtures import TASKS, lose_first_wave, mesh, record, wired

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from fleet_endurance import HOST_LINKS, build_directory
from soak_paths import mesh_by_target, summarize
from soak_report import report


def smoke(root):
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
                status = (f"app_elf_sha256={digest}\n{HOST_LINKS[board]} role={role} channel=20 rcp=private-marker\n"
                          f"thread_router rloc16={i << 10:04x} partition=17\n{routes}Route update failures=0\n"
                          f"lab enabled={int(gateway)} requests={requests} replies={replies} denied=0\n")
                health = record(board, n, 30).replace("role=router", "role=" + role)
                out.write(status + health.replace("m00s", f"m{n % 2 * 30:02}s") + status)
    (root / "wired.txt").write_text("".join(
        wired(5 + 30 * i + 2 * j, f"fd22::{j+1}", 1232 if i == j else 8)
        for i in range(2) for j in range(2)))
    (root / "mesh.txt").write_text("".join(mesh(f"fd33::{j+1}", i) for i in range(2) for j in range(2)))
    return timeline, digest


class Paths(unittest.TestCase):
    def test_mesh_target_roles(self):
        counters = {"mp10": [[40, 0, 0], [0, 40, 0], [40, 40, 0], [37, 40, 0]],
                    "p4": [[0, 40, 0], [40, 0, 0], [0, 0, 0], [3, 0, 0]]}
        losses = [dict(round=9, direction="m"), dict(round=10, direction="p"),
                  dict(round=21, direction="p"), dict(round=21, direction="m"), dict(round=39, direction="p")]
        probes = dict(rounds=40, mesh_replies=75, mesh_losses=losses)
        roles = mesh_by_target(counters, probes, 10)
        for board in ("mp10", "p4"):
            self.assertEqual(roles[board]["replies_only"], dict(attempts=10, losses=1))
            self.assertEqual(roles[board]["requests_only"], dict(attempts=10, losses=0))
        self.assertEqual(roles["mp10"]["both"], dict(attempts=10, losses=1))
        self.assertEqual(roles["p4"]["neither"], dict(attempts=10, losses=1))
        self.assertEqual(roles["mp10"]["mixed"], dict(attempts=10, losses=1))
        self.assertEqual(roles["p4"]["mixed"], dict(attempts=10, losses=0))
        with self.assertRaisesRegex(ValueError, "accounting"):
            mesh_by_target(counters, dict(probes, mesh_replies=76), 10)
        with self.assertRaisesRegex(ValueError, "invalid mesh"):
            mesh_by_target(counters, dict(probes, mesh_losses=losses + losses[:1]), 10)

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
        self.assertEqual(result["runs"][-2]["split_pairs_per_interval"], dict(min=15, max=15))
        self.assertEqual(result["split_pairs_total"], dict(min=87, max=87))
        with self.assertRaises(ValueError):
            summarize(traces, 8)

    def test_ambiguous_pairs(self):
        traces = dict(mp10=[[20, 20, 0]] * 2 + [[4, 7, 0]],
                      p4=[[20, 20, 0]] * 2 + [[36, 33, 0]])
        result = summarize(traces, 4)
        self.assertEqual(result["runs"][0]["split_pairs_per_interval"], dict(min=0, max=40))
        self.assertEqual(result["runs"][1]["split_pairs_per_interval"], dict(min=3, max=11))
        self.assertEqual(result["split_pairs_total"], dict(min=3, max=91))

    def test_all_four_probe_paths(self):
        # Enumerate every assignment to verify tight bounds independently.
        possible = {}
        for requests in product((0, 1), repeat=4):
            for replies in product((0, 1), repeat=4):
                key = sum(requests), sum(replies)
                possible.setdefault(key, set()).add(sum(a != b for a, b in zip(requests, replies)))
        for (r, s), splits in possible.items():
            traces = dict(mp10=[[r, s, 0]], p4=[[4-r, 4-s, 0]])
            bounds = summarize(traces, 2)["split_pairs_total"]
            self.assertEqual(set(range(bounds["min"], bounds["max"] + 1, 2)), splits)

    def test_unanswered_requests(self):
        possible = {}
        for requests in product("mp", repeat=4):
            for replies in product("mp-", repeat=4):
                if "-" not in replies:
                    continue
                key = requests.count("m"), replies.count("m"), replies.count("p")
                splits = sum(x != y and y != "-" for x, y in zip(requests, replies))
                possible.setdefault(key, set()).add(splits)
        for (r, m, p), splits in possible.items():
            traces = dict(mp10=[[r, m, 0]], p4=[[4-r, p, 0]])
            result = summarize(traces, 2, missing=4-m-p)
            self.assertEqual(result["split_pairs_total"], dict(min=min(splits), max=max(splits)))
            self.assertEqual(result["incomplete_intervals"], 1)
            for wrong in (0, 5-m-p):
                with self.assertRaises(ValueError):
                    summarize(traces, 2, missing=wrong)

    def test_usb_timing_replay(self):
        from soak_usb import FORMAT
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, digest = smoke(root)
            image = b"\0timing\0" + FORMAT
            (root / build_directory("p4") / "open_br_ping.elf").write_bytes(image)
            path = root / "p4.log"
            boot = "abcddcba00000001"
            text = path.read_text().replace(digest, hashlib.sha256(image).hexdigest())
            text = text.replace("partition=17\n", f"partition=17\np4_boot_id={boot}\n")
            text = text.replace("alloc_blocks=20", "alloc_blocks=20 usb_ready=1 usb_fault=0 usb_halted=0"
                                " usb_disconnects=0 usb_errors=0 usb_overflows=0 usb_tx_failures=0"
                                " usb_attempts=0 usb_reopens=0 usb_restore_requests=0")
            for i, peak in enumerate((200, 999000, 999000)):
                marker = f"sample_s={i*30}\n"
                text = text.replace(marker, marker + f"usb_timing boot={boot} tx_max_us={peak}"
                                    f" tx_failures=0 tx_bytes={100*i}\n")
            path.write_text(text)
            cmd = [sys.executable, "-B", TOOLS / "soak_usb.py", "smoke", root, "--build-root", root]
            output = subprocess.check_output(cmd, text=True)
            self.assertNotIn(boot, output)
            result = json.loads(output)
            self.assertFalse(result["passed"])
            self.assertEqual(result["increases"], [dict(sample=1, tx_max_us=999000)])
            path.write_text(text.replace("tx_failures=0 tx_bytes=100", "tx_failures=1 tx_bytes=100"))
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

    def test_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            timeline, digest = smoke(root)
            cmd = [sys.executable, "-B", TOOLS / "soak_paths.py", "smoke", root, "--build-root", root]
            output = subprocess.check_output(cmd, text=True)
            for hidden in ("private-marker", "fd22", "2026-", digest, tmp):
                self.assertNotIn(hidden, output)
            result = json.loads(output)
            self.assertTrue(result["diagnostic_only"])
            self.assertEqual(result["changes"], dict(requests=1, replies=0))
            self.assertEqual(result["mesh_by_wired_target"]["p4"]["requests_only"], dict(attempts=1, losses=0))
            self.assertEqual(result["split_intervals"], 1)
            self.assertEqual(result["split_pairs_total"], dict(min=4, max=4))
            self.assertIn("isolated", result["split_pairs_assumption"])
            route_cmd = self.route_replay(root)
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
            route_loss = route_cmd + ["--progress", "--diagnose-loss"]
            self.assertEqual(subprocess.run(route_loss, capture_output=True).returncode, 2)
            self.assertEqual(subprocess.run(loss, capture_output=True).returncode, 2)
            mesh_log = root / "mesh.txt"
            missing = "ot ping fd33::1 32 1 1 64 1\n1 packets transmitted, 0 packets received. Packet loss = 100.0%.\nDone\nopen-br> "
            mesh_log.write_text(mesh_log.read_text().replace(mesh("fd33::1", 0), missing))
            self.assertEqual(subprocess.run(cmd + ["--progress"], capture_output=True).returncode, 2)
            self.assertEqual(json.loads(subprocess.check_output(loss))["mesh_losses"], 1)
            for flags in (["--progress"], ["--diagnose-loss"]):
                self.assertEqual(subprocess.run(route_cmd + flags, capture_output=True).returncode, 2)
            output = subprocess.check_output(route_loss, text=True)
            for hidden in ("private-marker", "fe80:", "fd22:", "en0", tmp):
                self.assertNotIn(hidden, output)
            result = json.loads(output)
            self.assertTrue(result["diagnostic_only"])
            self.assertEqual(result["mesh_windows"], {"stable": 1, "uncovered": 1})
            for group in result["latency"]:
                self.assertEqual([r["seq"] for r in group["by_sequence"]], [0, 1])
                for field in ("count", "over_500_ms", "at_least_1s"):
                    self.assertEqual(sum(r[field] for r in group["by_sequence"]), group[field])
            self.assertEqual(result["mesh_losses"], [dict(round=0, direction="mp10_to_p4",
                             wired_lookups={"s3": "host", "waveshare": "prefix"}, mesh_window="stable")])
            log.write_text(good.replace("requests=4", "requests=3"))
            for extra in (["--progress", "--diagnose-loss"], ["--private-marker"]):
                error = subprocess.run(cmd + extra, capture_output=True, text=True)
                self.assertEqual(error.returncode, 2)
                self.assertFalse(error.stdout)
                self.assertNotIn("private-marker", error.stderr)
            log.write_text(good)
            lose_first_wave(root)
            for flags in (["--progress", "--diagnose-loss"], ["--progress", "--diagnose-wired"],
                          ["--diagnose-loss", "--diagnose-wired"]):
                self.assertEqual(subprocess.run(route_cmd + flags, capture_output=True).returncode, 2)
            mixed = route_loss + ["--diagnose-wired"]
            result = json.loads(subprocess.check_output(mixed))
            self.assertFalse(result["passed"])
            self.assertEqual(result["wired_losses"], [dict(round=1, board="waveshare", payload=1232,
                                                            second_rtt_ms=32, window="stable")])
            self.assertEqual(result["lookup_pairs"], {"host": 2, "prefix": 1})
            self.assertEqual(result["send_spacing"]["other_pairs"]["count"], 3)
            self.assertEqual(result["mesh_windows"], {"stable": 1, "uncovered": 1})
            self.assertEqual(len(result["mesh_losses"]), 1)
            lan = root / "wired.txt"
            prefix, last = lan.read_text().rsplit("PING6(", 1)
            last = last.replace("38.032000", "39.032000").replace("32.000", "1032.000")
            lan.write_text(prefix + "PING6(" + last)
            late, = json.loads(subprocess.check_output(mixed))["slow_replies"]
            self.assertTrue(late["timeout_notice"])
            self.assertIsNone(late["send_spacing_ms"])
            self.assertEqual(late["lookup"], "unknown_send")
            probes = report(root, root, "smoke", progress=True, diagnose_loss=True, diagnose_wired=True)["probes"]
            self.assertEqual(probes["wired_interim_timeouts"], 0)
            self.assertTrue(probes["slowest_wired_at_least_1s"][0]["pair_timeout_notice"])
            table = root / "table"
            rows = table.read_text().splitlines()
            rows[38] = rows[38].replace("fe80::a", "fe80::b")
            table.write_text("\n".join(rows) + "\n")
            self.assertEqual(json.loads(subprocess.check_output(mixed))["wired_losses"][0]["window"], "unstable")


    def route_replay(self, root):
        start = datetime.fromisoformat("2026-12-22T20:00:00+00:00").timestamp()
        table, events = root / "table", root / "events"
        meta = dict(interface="en0", prefix="fd22::/64")
        table.write_text("".join(json.dumps(dict(sample=i, at=start+i, gateways=["fe80::a"],
                                                interface_index=7, **meta)) + "\n" for i in range(45)))
        rows = [(0, dict(kind="start", index=7, **meta)), (40, dict(kind="end"))]
        rows.extend((i, dict(kind="heartbeat")) for i in (10, 20, 30))
        for i in (4.9, 34.9):
            common = dict(kind="get", gateway="fe80::a", interface_match=True, error=0)
            rows.append((i, dict(common, target="host", destination="fd22::1", flags=7)))
            rows.append((i+2, dict(common, target="prefix", destination="fd22::", flags=3)))
        events.write_text("".join(json.dumps(dict(seq=i, elapsed=t, at=start+t, **data)) + "\n"
                                  for i, (t, data) in enumerate(sorted(rows))))
        cmd = [sys.executable, TOOLS / "soak_routes.py", "smoke", root, table, events, "--build-root", root]
        for extra in ([], ["--progress"]):
            out = subprocess.check_output(cmd + extra, text=True)
            result = json.loads(out)
            self.assertEqual(result["lookup_pairs"], {"host": 2, "prefix": 2})
            self.assertTrue(result["diagnostic_only"] and result["interface_index_verified"])
            for private in ("fe80:", "fd22:", str(root), "en0"):
                self.assertNotIn(private, out)
        good = events.read_text()
        events.write_text(events.read_text().replace('"seq": 1', '"seq": 3', 1))
        self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
        events.write_text(good)
        return cmd


if __name__ == "__main__":
    unittest.main()
