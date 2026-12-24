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
from soak_echo import analyze, observations, sequences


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

            with self.assertRaisesRegex(ValueError, "boot ID disagrees"):
                analyze(logs, root, "soak")
            install("mp10", UART_BOOT_FORMAT)
            with self.assertRaisesRegex(ValueError, "history disagrees"):
                analyze(logs, root, "soak")
            history = b"req_seq\0reply_seq\0"
            install("mp10", UART_BOOT_FORMAT + history)
            install("p4", P4_BOOT_FORMAT + history)
            result = analyze(logs, root, "soak")
            self.assertTrue(result["diagnostic_only"])
            event, = result["timeouts"]
            self.assertEqual((event["request"], event["reply"]), ("current", "following"))
            self.assertNotIn("0123456789abcdef", json.dumps(result))
            p4 = logs / "p4.log"
            p4.write_text(p4.read_text().replace("0123456789abcdef", "1123456789abcdef", 1))
            with self.assertRaises(ValueError):
                analyze(logs, root, "soak")


if __name__ == "__main__":
    unittest.main()
