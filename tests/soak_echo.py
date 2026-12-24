"""Timeout anchors, bounded callback histories and replay through the next poll."""
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path
import sys
import tempfile
import unittest

from soak_fixtures import mesh
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from fleet_endurance import build_directory
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_echo import analyze, observations, poll_ticks, relative_delay, sequences


def timeout(peer):
    return (f"ot ping {peer} 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
            "Packet loss = 100.0%.\nDone\nopen-br> ")


def sample(i, seqs):
    return dict(code=1, t=300*i, echo=dict(echo32_req=len(seqs), echo32_reply=0),
                echo_history=dict(req_seq=seqs[-16:], reply_seq=[]))


class Echo(unittest.TestCase):
    def test_anchors(self):
        values = [None, 65535, None, None, 2, None]
        raw = "".join((timeout("fd33::1") if seq is None else mesh("fd33::1", seq))
                      + mesh("fd33::2", i) for i, seq in enumerate(values)).encode()
        lost = {(i, "m") for i, seq in enumerate(values) if seq is None}
        self.assertEqual(sequences(raw, len(values), lost), {(2, "m"): 0, (3, "m"): 1})
        with self.assertRaises(ValueError):
            sequences(raw.replace(mesh("fd33::1", 2).encode(), mesh("fd33::1", 4).encode()), len(values), lost)

    def test_retained(self):
        def match(rows):
            return observations(rows, "req_seq", 0, 0, 330)
        old = list(range(1, 17))
        a = sample(0, old)
        b = sample(1, old + [0])
        self.assertEqual(match([a, b]), "current_pending")
        self.assertEqual(match([a, b, sample(2, old + [0, 1])]), "current")
        self.assertEqual(match([a, b, sample(2, old + [0, 0])]), "ambiguous")
        self.assertEqual(match([a, b, sample(2, old)]), "discontinuous")
        self.assertEqual(match([a, b, sample(3, old + [0])]), "discontinuous")
        self.assertEqual(match([a, sample(1, old + [0]*17)]), "overwritten")
        self.assertEqual(match([a, sample(1, old), sample(2, old)]), "not_observed")
        b["echo_history"]["req_seq"][0] = 999
        with self.assertRaises(ValueError):
            match([a, b])

    def test_equal_totals(self):
        # A same-size unrelated request can replace the missing callback
        # in the totals. Arrival order need not follow the CLI sequence.
        early = list(range(9))
        later = list(range(10, 20))
        def compare(last, following):
            first = early + [last]
            rows = [sample(0, []), sample(1, first), sample(2, first + following)]
            self.assertEqual([r["echo"]["echo32_req"] for r in rows], [0, 10, 20])
            return observations(rows, "req_seq", 0, 9, 330)
        self.assertEqual(compare(9, later), "current")
        self.assertEqual(compare(42, later), "not_observed")
        self.assertEqual(compare(10, [9] + later[1:]), "following")
        self.assertEqual(compare(9, [9] + later[1:]), "ambiguous")

    def test_poll_ticks(self):
        start = 2**32 // 1000
        self.assertTrue(poll_ticks([2**32-1, 0, 1000], start, start+300))
        self.assertFalse(poll_ticks([1000, 0], start, start+300))
        self.assertFalse(poll_ticks([299999], 300, 600))
        self.assertFalse(poll_ticks([313000], 0, 300))

    def test_opening_anchor(self):
        rows = [sample(1, [8]), sample(2, [8, 9, 10]), sample(3, [8, 9, 10])]
        for prior, expected in ((299000, 3), (313000, 0)):
            for row in rows:
                ticks = [prior, 329000, 359000][:len(row["echo_history"]["req_seq"])]
                row["echo_times"] = dict(req_ms=ticks)
            trace = []
            self.assertEqual(observations(rows, "req_seq", 0, 9, 330, trace=trace), "current")
            self.assertEqual(len(trace), expected)

    def test_independent_clocks(self):
        request = [(65535, 2**32 - 30000), (0, 0), (1, 30000)]
        reply = [(65535, 42), (0, 31245), (1, 60048)]
        self.assertEqual(relative_delay(request, reply, 0, 330)["return_excess_ms"], 1200)
        for bad in (reply[:2], reply + reply[:1], reply[::-1], reply[:2] + [(1, 31245)],
                    reply[:2] + [(1, 330043)]):
            self.assertIsNone(relative_delay(request, bad, 0, 330))
            self.assertIsNone(relative_delay(bad, request, 0, 330))

    def test_impossible_successful_anchors(self):
        request = [(8, 0), (9, 30000), (10, 60000)]
        for other in ([(8, 0), (9, 295000), (10, 300000)],
                      [(8, 0), (9, 10000), (10, 20000)]):
            self.assertIsNone(relative_delay(request, other, 9, 330))
            self.assertIsNone(relative_delay(other, other, 9, 330))
        self.assertIsNone(relative_delay(request, [(8, 0), (9, 30000), (10, 70000)], 9, 330))

    def test_delayed_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            logs = root / "logs"
            logs.mkdir()
            run_path(str(Path(__file__).with_name("soak_shortfall.py")))["fixture"](logs, root)
            timeline = logs / "timeline.jsonl"
            lines = timeline.read_text().splitlines()
            row = json.loads(lines[11])
            self.assertEqual(row["probes"], 9)
            row["results"]["m"] = False
            lines[11] = json.dumps(row)
            timeline.write_text("\n".join(lines[:24]) + "\n")
            radio = logs / "mesh.txt"
            radio.write_text(radio.read_text().replace(mesh("fd33::1", 9), timeout("fd33::1")))
            for board in ("s3", "waveshare", "p4", "mp10"):
                path = logs / (board + ".log")
                text = path.read_text().splitlines()
                headers = [j for j, line in enumerate(text) if line.startswith("app_elf_sha256=")]
                text = text[:headers[6]]
                i = 0
                output = []
                for line in text:
                    if line.startswith("ot_counters ") and board in ("mp10", "p4"):
                        n = i * 10
                        replies = [j for j in range(n) if board != "mp10" or j != 9]
                        if board == "mp10" and i == 2:
                            replies.insert(10, 9)
                        def encode(values):
                            return "".join(f"{v:04x}" for v in values[-16:]) or "-"
                        suffix = (" mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
                                  f" echo32_req={n} echo32_reply={len(replies)} req_seq={encode(list(range(n)))}"
                                  f" reply_seq={encode(replies)}")
                        line = line.replace(" sample_s=", suffix + " sample_s=")
                        i += 1
                    output.append(line)
                    if line.startswith("thread_router ") and board in ("mp10", "p4"):
                        output.append(("uart" if board == "mp10" else "p4") + "_boot_id=0123456789abcdef")
                path.write_text("\n".join(output) + "\n")
            def install(board, image):
                binary = root / build_directory(board) / "open_br_ping.elf"
                path = logs / (board + ".log")
                path.write_text(path.read_text().replace(sha256(binary.read_bytes()).hexdigest(),
                                                         sha256(image).hexdigest()))
                binary.write_bytes(image)

            history = b"req_seq\0reply_seq\0"
            install("mp10", history)
            install("p4", P4_BOOT_FORMAT + history)
            with self.assertRaisesRegex(ValueError, "boot ID disagrees"):
                analyze(logs, root, "soak")
            install("mp10", UART_BOOT_FORMAT)
            with self.assertRaisesRegex(ValueError, "history disagrees"):
                analyze(logs, root, "soak")
            install("mp10", UART_BOOT_FORMAT + history)
            result = analyze(logs, root, "soak")
            self.assertTrue(result["diagnostic_only"])
            event, = result["timeouts"]
            self.assertEqual((event["request"], event["reply"]), ("current", "following"))
            self.assertNotIn("0123456789abcdef", json.dumps(result))
            self.assertIsNone(event["timing"])
            timed = history + b"req_ms\0reply_ms\0"
            install("mp10", UART_BOOT_FORMAT + timed)
            with self.assertRaisesRegex(ValueError, "history disagrees"):
                analyze(logs, root, "soak")
            install("p4", P4_BOOT_FORMAT + timed)
            for board in ("mp10", "p4"):
                path = logs / (board + ".log")
                output = []
                for line in path.read_text().splitlines():
                    if line.startswith("ot_counters "):
                        line = line.replace("0008000a0009", "00080009000a")
                        fields = dict(part.split("=") for part in line.split()[1:])
                        def ticks(field, base, lag):
                            raw = fields[field]
                            if raw == "-":
                                return "-"
                            values = [int(raw[j:j+4], 16) for j in range(0, len(raw), 4)]
                            return "".join(f"{base + v*30000 + lag*(v == 9):08x}" for v in values)
                        req = ticks("req_seq", 12000, 0)
                        reply = ticks("reply_seq", 29000, 1200)
                        line = line.replace(" sample_s=", f" req_ms={req} reply_ms={reply} sample_s=")
                    output.append(line)
                path.write_text("\n".join(output) + "\n")
            event, = analyze(logs, root, "soak")["timeouts"]
            self.assertEqual(event["timing"]["return_excess_ms"], 1200)
            p4 = logs / "p4.log"
            original = p4.read_text()
            # A different echo reused sequence 10 before the poll that
            # precedes CLI round 10. Its tick is plausible for that poll
            # and the slot survives into the next one unchanged.
            early = original.replace("echo32_req=10 ", "echo32_req=11 ")
            early = early.replace("00080009 reply_seq=", "00080009000a reply_seq=")
            early = early.replace(f"{282000:08x} reply_ms=", f"{282000:08x}{299000:08x} reply_ms=")
            early = early.replace(f"{312000:08x}", f"{299000:08x}")
            # Keep the span at 60 s so span checks alone cannot catch it.
            early = early.replace(f"{252000:08x}", f"{239000:08x}")
            p4.write_text(early)
            event, = analyze(logs, root, "soak")["timeouts"]
            self.assertEqual((event["request"], event["reply"]), ("current", "following"))
            self.assertIsNone(event["timing"])
            # A new tick outside the preceding poll interval cannot support timing.
            p4.write_text(original.replace(f"{282000:08x}", f"{313000:08x}"))
            event, = analyze(logs, root, "soak")["timeouts"]
            self.assertIsNone(event["timing"])
            self.assertEqual(event["request"], "current")
            p4.write_text(original.replace(f"req_ms={132000:08x}", f"req_ms={132001:08x}"))
            with self.assertRaisesRegex(ValueError, "echo timestamps changed"):
                analyze(logs, root, "soak")
            p4.write_text(original)
            p4.write_text(p4.read_text().replace("0123456789abcdef", "1123456789abcdef", 1))
            with self.assertRaises(ValueError):
                analyze(logs, root, "soak")


if __name__ == "__main__":
    unittest.main()
