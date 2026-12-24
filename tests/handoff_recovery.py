"""Simulated failures after a board has already accepted withdrawal."""
from contextlib import contextmanager
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

fixture = runpy.run_path(str(Path(__file__).with_name("handoff_trial.py")))
Lab, run, schedule = (fixture[k] for k in ("Lab", "run", "schedule"))
from handoff_trial import MacHost


class Recovery(unittest.TestCase):
    def collect(self, mode, edge, *, fail_return=False, lost_clears=(), missing_prefix=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "session"
        lab = Lab(mode, True)
        clears = []
        recovery = []
        survivors = []

        def exchange(k, command):
            if len(lab.departures) == edge:
                if command.endswith("prf clear"):
                    clears.append((k, command))
                    if command in lost_clears:
                        # Clear took effect but its acknowledgement was lost.
                        lab.exchange(k, command)
                        raise TimeoutError("clear acknowledgement lost")
                if command == "lab auto":
                    recovery.append(k)
                    if fail_return and k == "m":
                        raise TimeoutError("MP10 unavailable")
            reply = lab.exchange(k, command)
            if missing_prefix and len(lab.departures) == edge and command == "ot netdata show":
                return reply.replace("fd22::/64 paos low 0c00\n", "")
            if command == "lab stop":
                survivors.append(set(lab.fleet.enabled))
                if lab.start is not None and len(lab.departures) == edge and not lost_clears:
                    raise TimeoutError("withdrawal acknowledgement lost")
            return reply

        message = ("MP10 unavailable" if fail_return else
                   "clear acknowledgement lost" if lost_clears else "withdrawal acknowledgement lost")
        failure = ValueError if missing_prefix else TimeoutError
        with self.assertRaisesRegex(failure, "inconsistent handoff topology" if missing_prefix else message):
            run(root, mode, alternate=True, exchange=exchange, host=lab, clock=lab,
                builds=lab.builds(root.parent), preflight=lambda: True)
        edges = schedule(True)[:edge]
        self.assertEqual(lab.departures, [a for a, _, _ in edges])
        self.assertTrue(all(survivors))
        self.assertFalse(lab.fleet.low)
        expected = [edges[-1][0]] if mode == "staged" else []
        if edge == 7 and not (fail_return or missing_prefix):
            expected.append("s")
            self.assertTrue((root / "overlap-s.large").exists())
            self.assertTrue((root / "overlap-s.json").exists())
        for board in expected:
            for key in ("routeprf", "rioprf"):
                cmd = f"ot br {key} clear"
                self.assertEqual(clears.count((board, cmd)), 2 if cmd in lost_clears else 1)
        transcript = (root / "runner.txt").read_text()
        self.assertEqual(transcript.count(" final "), edge - 1)
        if fail_return or missing_prefix:
            self.assertEqual(recovery, ["m", "p"])
            self.assertEqual(lab.fleet.enabled, ({"p"} if fail_return else {"m", "p"}) | {edges[-1][1]})
            self.assertIn(edges[-1][1], lab.custom)
            self.assertNotIn("restored True", transcript)
            self.assertFalse((root / "restored.large").exists())
        else:
            self.assertEqual(lab.fleet.enabled, set("mp"))
            self.assertTrue(transcript.endswith(f"restored {not lost_clears}\n"))
            self.assertTrue((root / "restored.large").is_file())

    def test_lost_withdrawal_reply(self):
        for edge in (1, 7):
            for mode in ("immediate", "staged"):
                with self.subTest(mode=mode, edge=edge):
                    self.collect(mode, edge)

    def test_failed_mp10_return_preserves_s3(self):
        # Edge seven takes P4 down with only S3 left to carry traffic.
        self.collect("staged", 7, fail_return=True)

    def test_return_without_omr_publication_preserves_spare(self):
        self.collect("staged", 7, missing_prefix=True)

    def test_clear_timeouts_still_attempt_both_and_restore(self):
        route, rio = "ot br routeprf clear", "ot br rioprf clear"
        for lost in ((route,), (rio,), (route, rio)):
            with self.subTest(lost=lost):
                self.collect("staged", 1, lost_clears=lost)

    def test_both_spares_active(self):
        # Abort before withdrawing W in the W -> S trial. Both
        # originals have stopped and both spares are still enabled.
        for fault, stopped in (("none", "sw"), ("asymmetric", "sw"), ("route", ""), ("timeout", ""),
                               ("stuck", ""), ("denied", ""), ("bypass", ""),
                               ("late", ""), ("no_second", "s"), ("drift", "s"), ("clear", ""),
                               ("reject", "s"), ("stale", "s"),
                               ("cached_s", ""), ("cached_w", "s"), ("slow_host", "s")):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "session"
                lab = Lab("staged" if fault == "clear" else "immediate", False)
                original = lab.ping
                recovery = False
                retired = []
                probes = []
                rio_low = set()

                if fault in ("reject", "stale", "cached_s", "cached_w", "slow_host"):
                    selected = lab.gateway
                    mac = MacHost("en7", {k: f"fe80::{i}" for i, k in enumerate("swmp", 1)})
                    lookups = []
                    host_routes = []

                    def gateway(target):
                        if probes and len(probes) > len(retired) and target == f"fd22::{len(probes)}":
                            # A cached /128 to the retiring board can differ from
                            # the MP10 route to its successfully probed neighbor.
                            spare = probes[-1]
                            hop = len(probes) if fault == "cached_" + spare else 4
                            if fault == "slow_host" and spare == "w":
                                lab.t += 6
                            host_routes.append((spare, hop))
                            route = (f"destination: {target}\ngateway: fe80::{hop}%en7\n"
                                     "interface: en7\nflags: <UP,GATEWAY,HOST,DONE,WASCLONED>\n")
                            with patch("handoff_trial.subprocess.check_output", return_value=route):
                                return mac.gateway(target)
                        if probes != ["s", "w"] or probes == retired:
                            return selected(target)
                        self.assertEqual(target, "fd22::1")
                        if lookups and fault == "stale":
                            lab.t += 60
                        flags = "UP,GATEWAY,REJECT" if lookups and fault == "reject" else "UP,GATEWAY"
                        lookups.append(flags)
                        route = ("destination: fd22::\nmask: ffff:ffff:ffff:ffff::\n"
                                 f"gateway: fe80::3%en7\ninterface: en7\nflags: <{flags}>\n")
                        with patch("handoff_trial.subprocess.check_output", return_value=route):
                            return mac.gateway(target)

                    lab.gateway = gateway

                @contextmanager
                def ping(target, count, size, path):
                    nonlocal recovery
                    if path.name == "session-ws.ping" and fault != "clear":
                        self.assertEqual(lab.fleet.enabled, set("sw"))
                        recovery = True
                        raise TimeoutError("interrupted trial")
                    with original(target, count, size, path) as proc:
                        yield proc
                    if path.match("overlap-*.large"):
                        self.assertTrue(set("mp") <= lab.fleet.enabled)
                        self.assertEqual(lab.fleet.low & lab.fleet.enabled, lab.fleet.enabled - set("mp"))
                        probes.append(path.stem[-1])
                        x, y, z = lab.fleet.counts["m"]
                        if fault == "asymmetric":
                            # The pair carries all traffic, even though neither
                            # returning router handles both directions alone.
                            self.assertEqual(lab.gateway(target), "m")
                            lab.fleet.counts["m"] = x, y - 3, z
                            req, rep, denied = lab.fleet.counts["p"]
                            lab.fleet.counts["p"] = req, rep + 3, denied
                        if fault == "denied":
                            lab.fleet.counts["m"] = x, y, z + 1
                        if fault == "bypass":
                            lab.fleet.counts["w"] = (1, 1, 0)
                        if fault == "late":
                            text = fixture["capture"](size, lab.t - 3, [40, 40, 1000])
                            path.write_text(text.replace("fd02::2", target).replace("fd01::1", "fd11::1"))
                        if len(probes) == 2:
                            if fault == "no_second":
                                lab.fleet.counts["m"] = x, y - 3, z
                            if fault == "drift":
                                lab.selected = "p"

                def exchange(board, cmd):
                    nonlocal recovery
                    if fault == "clear" and cmd == "ot br rioprf low" and board == "w":
                        recovery = True
                        raise TimeoutError("steering interrupted")
                    if recovery and fault == "clear" and cmd == "ot br rioprf clear":
                        raise TimeoutError("preference unresolved")
                    reply = lab.exchange(board, cmd)
                    if recovery:
                        if cmd == "lab stop":
                            retired.append(board)
                            self.assertEqual(probes, retired)
                        if cmd == "ot br rioprf low":
                            rio_low.add(board)
                            if fault == "timeout":
                                raise TimeoutError("steering timeout")
                            if fault == "stuck":
                                lab.selected = "w"
                        if cmd == "ot br rioprf clear":
                            rio_low.discard(board)
                        if fault == "route" and cmd == "ot netdata show" and board == "p":
                            return reply.replace("sa low 0400", "sa med 0400")
                    return reply

                lab.ping = ping
                with self.assertRaises((ValueError, TimeoutError)) as error:
                    run(root, lab.mode, alternate=False, exchange=exchange, host=lab, clock=lab,
                        builds=lab.builds(root.parent), preflight=lambda: True)
                self.assertEqual(retired, list(stopped))
                self.assertEqual(lab.fleet.enabled, set("swmp") - set(stopped))
                self.assertEqual(lab.custom, set("swp") - set(stopped))
                self.assertFalse(lab.fleet.low)
                self.assertFalse(rio_low)
                self.assertEqual("restored True" in (root / "runner.txt").read_text(), fault in ("none", "asymmetric"))
                if fault == "asymmetric":
                    for spare in retired:
                        record = json.loads((root / f"overlap-{spare}.json").read_text())
                        _, _, first, before, last, after = record["probe"]
                        self.assertEqual((first, last), ("m", "m"))
                        self.assertEqual([[b - a for a, b in zip(old, new)] for old, new in zip(before, after)],
                                         [[3, 0, 0], [0, 3, 0]])
                        self.assertEqual(record["counters"][0], record["counters"][1])
                reasons = {"none": "interrupted trial", "asymmetric": "interrupted trial",
                           "route": "inconsistent handoff topology",
                           "timeout": "steering timeout", "stuck": "spare still selected",
                           "denied": "unexpected restored transit", "bypass": "spare still forwarding",
                           "late": "late overlap reply", "no_second": "missing or extra restored replies",
                           "drift": "unstable restored route", "clear": "uncleared preference",
                           "reject": "missing or unusable peer route", "stale": "stale overlap probes",
                           "cached_s": "spare still selected", "cached_w": "spare still selected",
                           "slow_host": "stale overlap probes"}
                self.assertIn(reasons[fault], str(error.exception))
                if fault in ("cached_s", "cached_w", "slow_host"):
                    self.assertEqual(host_routes, {"cached_s": [("s", 1)], "cached_w": [("s", 4), ("w", 2)],
                                                   "slow_host": [("s", 4), ("w", 4)]}[fault])
                if fault == "reject":
                    self.assertEqual(lookups, ["UP,GATEWAY", "UP,GATEWAY,REJECT"])
                if fault == "clear":
                    self.assertEqual(probes, [])


if __name__ == "__main__":
    unittest.main()
