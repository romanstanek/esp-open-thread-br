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
from endurance import MAC
from fleet_endurance import build_directory
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_echo import (analyze, gap_candidate, host_evidence, mac_context, matching_sequences, observations, poll_ticks, relative_delay,
                       retry_evidence, sequences, submission)


def timeout(peer):
    return (f"ot ping {peer} 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
            "Packet loss = 100.0%.\nDone\nopen-br> ")


def sample(i, seqs):
    return dict(code=1, t=300*i, echo=dict(echo32_req=len(seqs), echo32_reply=0),
                echo_history=dict(req_seq=seqs[-16:], reply_seq=[]))


class Echo(unittest.TestCase):
    def test_queue_cross_poll(self):
        admission = (0, 0xfffffffd, "w")
        accepted = (0, 7, "q")
        args = dict(index=0, seq=0, request=[(65535, 12), (0, 0xfffffffc)],
                    incoming="current", outgoing="not_observed", outcome="skipped",
                    target="non_locator", max_gap=330, pattern="reply")

        def check(windows, **kwargs):
            return host_evidence(windows, **dict(args, **kwargs))

        pair = [[admission, accepted], []]
        observed = dict(stages="wq", submission_ms=10)
        self.assertEqual(check(pair), (observed, "reply"))
        self.assertEqual(check([[admission], [accepted]]), (observed, None))
        self.assertEqual(check([[admission], [accepted]], outgoing="current"), (None, None))
        timing = dict(request_offset_ms=30000, reply_offset_ms=30010)
        self.assertEqual(check([[admission], [accepted]], outgoing="following"), (None, None))
        self.assertEqual(check([[admission], [accepted]], outgoing="following", timing=timing), (observed, None))
        self.assertEqual(check([[admission, (0, 28996, "q")], []], outgoing="current", timing=timing),
                         (None, None))
        self.assertEqual(check(None), (None, "reply"))
        self.assertEqual(check([[], []], pattern="request"), (None, "request"))
        self.assertEqual(check(pair, pattern="request"), (observed, None))
        for stage in ("u", "a", "p", "f", "w", "e"):
            event = [[(0, 1, stage)], []]
            self.assertEqual(check(event), (dict(stages=stage, submission_ms=None), None))
            self.assertEqual(check(event, outgoing="current"), (None, None))
        for stage in ("d", "x"):
            event = [[admission, (0, 1, stage)], []]
            self.assertEqual(check(event), (dict(stages="w" + stage, submission_ms=None), None))
        for windows in ([[]], [[], []], [None, []], [pair[0], None], [[accepted], []],
                        [[accepted, admission], []], [pair[0], [admission]], [[admission, (0, 700000, "q")], []]):
            self.assertEqual(check(windows), (None, None))
        for key, value in (("outcome", "queued"), ("request", []), ("target", "locator"),
                           ("incoming", "following"), ("request", [(0, 8)]), ("request", [(0, 8), (0, 9)])):
            self.assertEqual(check(pair, **{key: value}), (None, None))

    def test_local_submission(self):
        def classify(entries, more=(), *, incoming="current", outgoing="not_observed",
                     boot=True, adjacent=True, position=1, initial=(), pending=False):
            rows = []
            history = list(initial)
            for i, added in enumerate(((), entries, more)):
                history.extend(added)
                rows.append(dict(t=i*300, code=1, echo32_attempts=len(history),
                                 echo32_outcomes=history[-16:]))
            return submission(rows[:2] if pending else rows, boot, position, 10, 0, incoming,
                              outgoing, adjacent_success=adjacent)

        for code, meaning in (("s", "skipped"), ("a", "allocation_failed"), ("p", "ambiguous"),
                              ("f", "ambiguous"), ("q", "queued")):
            self.assertEqual(classify(["0000" + code]), meaning)
            # Skipping the OT responder leaves the host stack able to answer.
            for reply in ("current", "following"):
                self.assertEqual(classify(["0000" + code], outgoing=reply),
                                 meaning if code in "sq" else "ambiguous")
        self.assertEqual(classify([], ["0000s"], incoming="following", outgoing="current"), "ambiguous")
        self.assertEqual(classify([], ["0000s"], incoming="following", outgoing="following"), "skipped")
        self.assertEqual(classify(["0000s"], incoming="not_observed"), "ambiguous")
        self.assertEqual(classify([], ["0000q"], incoming="following"), "queued")
        self.assertEqual(classify([], ["0000q"], incoming="following", outgoing="current"), "ambiguous")
        self.assertEqual(classify(["0000q"], ["0000s"]), "ambiguous")
        self.assertEqual(classify(["0000q"], incoming="following"), "ambiguous")
        self.assertEqual(classify(["0000q"], pending=True), "unknown")
        self.assertEqual(classify(["0000q"], boot=False), "unknown")
        self.assertEqual(classify(["0000q"], ["0001q"] * 17), "unknown")
        self.assertEqual(classify([], initial=["0000q"], incoming="not_observed"), "absent")
        self.assertEqual(classify([]), "ambiguous")
        # A handler error can bypass the request callback. Require the entire
        # interval in sequence order, including across sequence and poll wrap.
        for code in ("f", "p"):
            entries = ["ffffq", "0000" + code] + [f"{n:04x}q" for n in range(1, 9)]
            expected = "submission_failed" if code == "f" else "preparation_failed"
            self.assertEqual(classify(entries, incoming="not_observed"), expected)
            self.assertEqual(classify(entries, incoming="not_observed", adjacent=False), "ambiguous")
            self.assertEqual(classify(entries[1:], incoming="not_observed"), "ambiguous")
            self.assertEqual(classify(["002aq"] + entries[1:], incoming="not_observed"), "ambiguous")
            edge = [f"{n:04x}q" for n in range(65527, 65536)] + ["0000" + code]
            self.assertEqual(classify(edge, ["0001q"], incoming="not_observed", position=9), expected)
            self.assertEqual(classify(edge, ["0002q"], incoming="not_observed", position=9), "ambiguous")

    def test_overwritten_submission_cannot_restore_retry_match(self):
        boot = {"mp10": True, "p4": True}
        counts = {"mp10": 1, "p4": 0}
        loss = dict(interval_mac={k: dict(mac_direct_exp=v) for k, v in counts.items()})
        # The local failure at sequence 4 bypassed the request callback.
        # Only the number of attempts in the following interval changes.
        history = [f"{i:04x}q" for i in range(27)]
        history[4] = "0004f"
        for added, expected in ((10, "submission_failed"), (17, "unknown")):
            with self.subTest(added=added):
                rows = [dict(t=i*300, code=1, echo32_attempts=n, echo32_outcomes=history[:n][-16:])
                        for i, n in enumerate((0, 10, 10 + added))]
                outcome = submission(rows, True, 4, 10, 4, "not_observed", "not_observed",
                                     adjacent_success=True)
                self.assertEqual(outcome, expected)
                self.assertEqual(retry_evidence(loss, boot, "mp10", "p4", "request", outcome),
                                 (counts, None))
        # Legacy images never recorded outcomes. Preserve their MAC comparison.
        self.assertEqual(retry_evidence(loss, boot, "mp10", "p4", "request", None),
                         (counts, "request"))

    def test_mac_windows(self):
        old = dict(mac_direct_exp=1)
        extra = dict(mac_direct_exp=0, mac_unknown=3, mac_sec=2)
        mac = {"mp10": [None, old, None], "p4": [None, None, extra]}
        boot = {"mp10": True, "p4": True}
        context = mac_context(mac, boot, 1, 4)
        self.assertEqual(context["current"], dict(sample_bounds=[1, 2], p4=None,
                         mp10=dict(mac_direct_exp=1, mac_unknown=None, mac_sec=None)))
        self.assertEqual(context["following"], dict(sample_bounds=[2, 3], mp10=None, p4=extra))
        boot["p4"] = False
        last = mac_context(mac, boot, 2, 4)
        self.assertEqual(last["current"], dict(sample_bounds=[2, 3], mp10=None, p4=None))
        self.assertIsNone(last["following"])

    def test_retry_streams_across_wrap(self):
        success = [65533, 65534, 65535, 1]
        requests = [65533, 65534, 65535, 0, 1]
        self.assertTrue(matching_sequences(success, success, 0, 2, 4, "request"))
        self.assertTrue(matching_sequences(requests, success, 0, 2, 4, "reply"))
        self.assertFalse(matching_sequences(requests, [65534, 42, 1], 0, 2, 4, "reply"))
        self.assertFalse(matching_sequences([65534, 1, 65535], success, 0, 2, 4, "request"))
        self.assertTrue(matching_sequences([2], [1], 2, 0, 1, "reply"))

    def test_retry_evidence(self):
        boot = {"mp10": True, "p4": True}
        mac = {"mp10": {"mac_direct_exp": 1}, "p4": {"mac_direct_exp": 0}}
        forward = dict(cli_sent=10, cli_received=9, requests_observed=9, replies_observed=9)
        reverse = dict.fromkeys(forward, 10)
        loss = dict(interval_mac=mac, interval_mesh={"mp10_to_p4": forward, "p4_to_mp10": reverse})

        def check(request="not_observed", reply="not_observed"):
            gap = gap_candidate(loss, "mp10", "p4", request, reply)
            return retry_evidence(loss, boot, "mp10", "p4", gap)

        counts = {"mp10": 1, "p4": 0}
        self.assertEqual(check(), (counts, "request"))
        failures = ("allocation_failed", "preparation_failed", "submission_failed", "ambiguous", "unknown")
        for failure in ("skipped", *failures):
            self.assertEqual(retry_evidence(loss, boot, "mp10", "p4", "request", failure),
                             (counts, None))
        for status in ("ambiguous", "current_pending", "following", "pending", "unanchored"):
            self.assertEqual(check(status), (counts, None))
            self.assertEqual(check(reply=status), (counts, None))
        reverse["cli_received"] = 9
        self.assertEqual(check(), (counts, None))
        reverse["cli_received"] = 10
        forward["cli_received"] = 8
        self.assertEqual(check(), (counts, None))
        forward["cli_received"] = 9
        boot["p4"] = False
        self.assertEqual(check(), ({"mp10": 1, "p4": None}, None))
        boot["p4"] = True
        mac["mp10"] = None
        self.assertEqual(gap_candidate(loss, "mp10", "p4", "not_observed", "not_observed"), "request")
        self.assertEqual(check(), ({"mp10": None, "p4": 0}, None))
        mac["mp10"] = {"mac_direct_exp": 0}
        mac["p4"]["mac_direct_exp"] = 1
        self.assertIsNone(check()[1])
        self.assertIsNone(check("current")[1])
        forward["requests_observed"] = 10
        self.assertEqual(check("current")[1], "reply")
        self.assertEqual(retry_evidence(loss, boot, "mp10", "p4", "reply", "skipped"),
                         ({"mp10": 0, "p4": 1}, "reply"))
        for failure in failures:
            self.assertIsNone(retry_evidence(loss, boot, "mp10", "p4", "reply", failure)[1])
        mac["p4"]["mac_direct_exp"] = 0
        self.assertEqual(gap_candidate(loss, "mp10", "p4", "current", "not_observed"), "reply")
        self.assertIsNone(check("current")[1])
        mac["p4"]["mac_direct_exp"] = 2
        self.assertIsNone(check("current")[1])

    def test_anchors(self):
        values = [None, 65535, None, None, 2, None]
        raw = "".join((timeout("fd33::1") if seq is None else mesh("fd33::1", seq))
                      + mesh("fd33::2", i) for i, seq in enumerate(values)).encode()
        lost = {(i, "m") for i, seq in enumerate(values) if seq is None}
        self.assertEqual(sequences(raw, len(values), lost), {(2, "m"): 0, (3, "m"): 1})
        for direction, address in (("m", b"fd33::1"), ("p", b"fd33::2")):
            kinds = {}
            targeted = raw.replace(address, b"fd33::ff:fe00:4000")
            self.assertEqual(sequences(targeted, len(values), lost, target_kinds=kinds),
                             {(2, "m"): 0, (3, "m"): 1})
            self.assertEqual(kinds, {d: "locator" if d == direction else "non_locator" for d in "mp"})
        with self.assertRaisesRegex(ValueError, "changed mesh target kind"):
            sequences(raw.replace(b"fd33::1", b"fd33::ff:fe00:4000", 1),
                      len(values), lost, target_kinds={})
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
            self.assertEqual(event["reply_submission"], "unknown")
            self.assertEqual(event["direct_expirations"], {"mp10": None, "p4": None})
            self.assertIsNone(event["no_direct_expirations"])
            self.assertIsNone(event["callback_gap"])
            self.assertEqual(event["mac_context"]["following"], dict(sample_bounds=[1, 2], mp10=None, p4=None))
            self.assertIsNone(event["retry_pattern"])
            self.assertEqual((event["request"], event["reply"]), ("current", "following"))
            self.assertNotIn("0123456789abcdef", json.dumps(result))
            self.assertIsNone(event["timing"])
            # A late callback shares its following interval with unrelated
            # receiver errors and an expiration. Keep these out of retry_pattern.
            install("p4", P4_BOOT_FORMAT + history + b" mac_unknown=%u mac_sec=%u")
            path = logs / "p4.log"
            text = path.read_text()
            for i in range(3):
                values = dict.fromkeys(MAC, 0)
                values.update(mac_tx=100*i, mac_rx=100*i, mac_direct_exp=int(i == 2),
                              mac_unknown=i*i, mac_sec=2*i)
                text = text.replace("mac_counters=unavailable",
                                    " ".join(f"{k}={v}" for k, v in values.items()), 1)
            path.write_text(text)
            event, = analyze(logs, root, "soak")["timeouts"]
            self.assertEqual(event["mac_context"]["current"]["p4"],
                             dict(mac_direct_exp=0, mac_unknown=1, mac_sec=2))
            self.assertEqual(event["mac_context"]["following"]["p4"],
                             dict(mac_direct_exp=1, mac_unknown=3, mac_sec=2))
            self.assertEqual(event["direct_expirations"]["p4"], 0)
            self.assertIsNone(event["no_direct_expirations"])
            self.assertIsNone(event["callback_gap"])
            self.assertIsNone(event["retry_pattern"])
            timed = history + b"req_ms\0reply_ms\0"
            install("mp10", UART_BOOT_FORMAT + timed)
            with self.assertRaisesRegex(ValueError, "history disagrees"):
                analyze(logs, root, "soak")
            install("p4", P4_BOOT_FORMAT + timed + b" mac_unknown=%u mac_sec=%u")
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
            p4.write_text(original.replace("0123456789abcdef", "1123456789abcdef", 1))
            with self.assertRaises(ValueError):
                analyze(logs, root, "soak")
            p4.write_text(original)
            # Only the receiver has the submission marker. The CLI timed out
            # despite a queued reply that reached the sender in the next poll.
            image = P4_BOOT_FORMAT + timed + b" mac_unknown=%u mac_sec=%u router_events=%u router_log="
            install("p4", image + b" echo32_attempts=%u echo32_outcomes=")
            lines = p4.read_text().splitlines()
            for i, line in enumerate(lines):
                if line.startswith("ot_counters "):
                    n = int(line.partition(" echo32_req=")[2].split()[0])
                    log = "".join(f"{k:04x}q" for k in range(max(0, n - 16), n)) or "-"
                    suffix = f" router_events=0 router_log=- echo32_attempts={n} echo32_outcomes={log}"
                    lines[i] = line.replace(" sample_s=", suffix + " sample_s=")
            p4.write_text("\n".join(lines) + "\n")
            event, = analyze(logs, root, "soak")["timeouts"]
            self.assertEqual(event["reply_submission"], "queued")
            valid = p4.read_text()
            stripped = " ".join(part for part in valid.split(" ")
                                if not part.startswith(("echo32_attempts=", "echo32_outcomes=")))
            p4.write_text(stripped)
            with self.assertRaisesRegex(ValueError, "outcomes disagree"):
                analyze(logs, root, "soak")
            p4.write_text(valid)
            install("p4", image)
            with self.assertRaisesRegex(ValueError, "outcomes disagree"):
                analyze(logs, root, "soak")


if __name__ == "__main__":
    unittest.main()
