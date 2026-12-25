"""Four-board CLI replies for the injected handoff runner. No live I/O."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_topology import StaleDemotion, check_pair, parse_status, snapshot


class Fleet:
    def __init__(self):
        self.enabled = set("mp")
        self.low = set()
        self.roles = dict(s="leader", w="router", m="router", p="router")
        self.counts = {k: (0, 0, 0) for k in "swmp"}
        self.calls = []

    def exchange(self, label, command):
        self.calls.append((label, command))
        index = "swmp".index(label) + 1
        locator = index << 10
        if command == "lab status":
            host = {"p": "esp32p4 usb_cdc=303a:831a", "m": "esp32s3 uart=1 rx=18 tx=17"}.get(
                label, "esp32s3 uart=1 rx=17 tx=18")
            req, rep, deny = self.counts[label]
            active = int(label in self.enabled)
            routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\nRoute update failures=0\n" if active else ""
            return f"""app_elf_sha256={str(index)*64}
host={host} baud=460800 role={self.roles[label]} channel=20 rcp=test radio
thread_router rloc16={locator:04x} partition=17
{routes}lab enabled={active} requests={req} replies={rep} denied={deny}
"""
        if command == "ot ipaddr -v":
            return f"""fd10::ff:fe00:{locator:x} origin:thread plen:64 preferred:0 valid:1
fd22::{index} origin:slaac plen:64 preferred:1 valid:1
fe80::{index} origin:thread plen:64 preferred:1 valid:1
Done
"""
        if command == "ot br onlinkprefix favored":
            return "fd11::/64\nDone"
        if command == "ot br omrprefix favored":
            return "fd22::/64 prf:low\nDone"
        if command in ("ot br routeprf", "ot br rioprf"):
            return ("low" if label in self.low else "med") + "\nDone"
        if command == "ot netdata show local":
            pref = "low" if label in self.low else "med"
            return (f"Prefixes:\nfd22::/64 paos low {locator:04x}\nRoutes:\n"
                    f"fc00::/7 sa {pref} {locator:04x}\nServices:\nDone")
        if command == "ot netdata show":
            rows = ["Prefixes:"]
            rows.extend(f"fd22::/64 paos low {i<<10:04x}" for i, k in enumerate("swmp", 1)
                        if k in self.enabled)
            rows.append("Routes:")
            for i, k in enumerate("swmp", 1):
                if k in self.enabled:
                    rows.append(f"fc00::/7 sa {'low' if k in self.low else 'med'} {i<<10:04x}")
            return "\n".join(rows + ["Services:", "Contexts:", "Commissioning:", "Done"])
        raise AssertionError("unexpected command")


class Topology(unittest.TestCase):
    def setUp(self):
        self.lab = Fleet()
        self.start = snapshot(self.lab.exchange)

    def test_rotation(self):
        for a in "swmp":
            for b in "swmp":
                if a == b:
                    continue
                self.lab.enabled = {a, b}
                self.lab.low = set()
                self.lab.counts[b] = (1, 2, 3)
                ready = check_pair(self.lab.exchange, a, b, self.start)
                self.assertEqual(ready[b].counters, (1, 2, 3))
                self.assertTrue(ready[b].ready)
                self.assertEqual(ready[b].address, self.start[b].address)
                with self.assertRaises(ValueError):
                    check_pair(self.lab.exchange, a, b, self.start, steered=True)
                self.lab.low = {a}
                check_pair(self.lab.exchange, a, b, self.start, steered=True)
                with self.assertRaises(ValueError):
                    check_pair(self.lab.exchange, b, a, self.start, steered=True)

    def test_steered_requires_current_route_and_rio_preferences(self):
        self.lab.low = {"m"}
        commands = ("ot br routeprf", "ot br rioprf")
        check_pair(self.lab.exchange, "m", "p", self.start, steered=True)
        self.assertCountEqual([(k, cmd) for k, cmd in self.lab.calls if cmd in commands],
                              [(k, cmd) for k in "mp" for cmd in commands])
        # All four Network Data views still show the expected demotion.
        for board, expected, wrong in (("m", "low", "med"), ("p", "med", "low")):
            for name in commands:
                for reply in (wrong + "\nDone", "high\nDone", expected, f"{expected}\n{expected}\nDone"):
                    def changed(key, command):
                        if (key, command) == (board, name):
                            return reply
                        return self.lab.exchange(key, command)

                    with self.subTest(board=board, command=name, reply=reply), self.assertRaises(ValueError):
                        check_pair(changed, "m", "p", self.start, steered=True)

    def test_overlap_checks_current_preferences_before_retiring_spares(self):
        self.lab.enabled = set("swmp")
        self.lab.low = set("sw")

        def check(exchange):
            check_pair(exchange, "m", "p", self.start, overlap=True, demoted=["s", "w"])

        check(self.lab.exchange)
        for label in "swmp":
            for getter in ("ot br routeprf", "ot br rioprf"):
                def stale(board, command):
                    if (board, command) == (label, getter):
                        return "med\nDone" if board in "sw" else "low\nDone"
                    return self.lab.exchange(board, command)

                with self.subTest(label=label, getter=getter), self.assertRaises(ValueError):
                    check(stale)

    def test_fault_after_status(self):
        status = self.lab.exchange("m", "lab status")
        for banner in ("open-br> UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.",
                       "ESP-ROM:esp32s3-20210327", "Guru Meditation Error: Core 0 panic"):
            with self.subTest(banner=banner), self.assertRaises(ValueError):
                parse_status(status + banner + "\n")

    def test_stale_demotion_requires_otherwise_complete_views(self):
        self.lab.low = {"m"}
        with self.assertRaises(StaleDemotion):
            check_pair(self.lab.exchange, "m", "p", self.start)
        # A locally low manager is not just a stale copy at the leader.
        with self.assertRaises(ValueError) as failure:
            check_pair(self.lab.exchange, "m", "p", self.start, rollback=True)
        self.assertNotIsInstance(failure.exception, StaleDemotion)

        def changed(board, command):
            answer = self.lab.exchange(board, command)
            if board == "p" and command == "ot netdata show":
                return answer.replace("fc00::/7 sa med 1000", "fc00::/7 sa low 1000")
            return answer

        # The last board also shows a low survivor. Do not extend the wait.
        with self.assertRaises(ValueError) as failure:
            check_pair(changed, "m", "p", self.start)
        self.assertNotIsInstance(failure.exception, StaleDemotion)

    def test_rollback_checks_local_publications_on_both_gateways_only(self):
        link, omr = "ot br onlinkprefix favored", "ot br omrprefix favored"
        manager, rio, local = "ot br routeprf", "ot br rioprf", "ot netdata show local"
        check_pair(self.lab.exchange, "m", "p", self.start)
        self.assertFalse(any(cmd in (link, omr, manager, rio, local) for _, cmd in self.lab.calls))

        def pending(board, command):
            text = self.lab.exchange(board, command)
            if command == local:
                return text.replace("sa med 0c00", "s med fffe")
            return text

        check_pair(pending, "m", "p", self.start, rollback=True)
        self.assertEqual([(k, cmd) for k, cmd in self.lab.calls if cmd in (link, omr, manager, rio, local)],
                         [(k, cmd) for k in "mp" for cmd in (link, omr, manager, rio, local)])
        for board in "mp":
            route = "fc00::/7 sa med " + ("0c00" if board == "m" else "1000")
            for name, old, new in [
                (link, "fd11::/64", "::/0"), (link, "fd11", "fd33"),
                (omr, "fd22", "fd33"), (omr, "prf:low", "prf:med"),
                (manager, "med", "low"), (manager, "med", "med\nmed"),
                (rio, "med", "low"), (rio, "med", "high"), (rio, "Done", ""),
                (local, route, ""), (local, route, route + "\n" + route),
                (local, "sa med", "sa low"), (local, "sa med", "sna med"),
                (local, "sa med", "a med"), (local, "fc00::/7", "::/0"),
                (local, "Done", "Contexts:\nDone"), (local, "Done", ""),
            ]:
                def altered(key, command):
                    reply = self.lab.exchange(key, command)
                    return reply.replace(old, new) if (key, command) == (board, name) else reply

                with self.subTest(board=board, command=name, new=new), self.assertRaises(ValueError) as failure:
                    check_pair(altered, "m", "p", self.start, rollback=True)
                self.assertNotIsInstance(failure.exception, StaleDemotion)

    def test_inactive(self):
        text = self.lab.exchange("m", "lab status").replace(
            "routes ready ethernet=fd11::/64 thread=fd22::/64", "automatic routes inactive")
        self.assertTrue(parse_status(text).enabled)
        self.assertFalse(parse_status(text).ready)
        self.assertFalse(self.start["s"].enabled)

    def test_omr_published_by_both_gateways_in_every_view(self):
        self.lab.roles.update(m="leader", s="router")
        baseline = snapshot(self.lab.exchange)
        self.lab.low = {"m"}
        check_pair(self.lab.exchange, "m", "p", baseline, steered=True)
        survivor = "fd22::/64 paos low 1000"
        for board in "swmp":
            for replacement in ("", survivor.replace("1000", "0c00"), survivor.replace("1000", "0400"),
                                survivor.replace("fd22", "fd11"), survivor.replace("low", "med"),
                                survivor.replace("paos", "paros"), survivor.replace("paos", "pos"),
                                survivor + "\nfd22::/64 paos low 0400"):
                def changed(key, command):
                    text = self.lab.exchange(key, command)
                    if key == board and command == "ot netdata show":
                        self.assertIn(survivor, text)
                        return text.replace(survivor, replacement)
                    return text
                with self.subTest(board=board, replacement=replacement), self.assertRaises(ValueError):
                    check_pair(changed, "m", "p", baseline, steered=True)

    def test_bad_snapshot(self):
        for key, command, old, new in [
            ("m", "lab status", "failures=0", "failures=1"),
            ("m", "lab status", "role=router", "role=leader"),
            ("m", "lab status", "partition=17", "partition=18"),
            ("m", "lab status", "fd11::", "fd12::"),
            ("p", "lab status", "4"*64, "3"*64),
            ("p", "lab status", "rloc16=1000", "rloc16=0c00"),
            ("s", "lab status", "channel=20", "channel=19"),
            ("s", "lab status", "enabled=0", "enabled=1"),
            ("s", "lab status", "rcp=test radio", "rcp=changed"),
            ("w", "ot ipaddr -v", "fd22::2", "fd22::8"),
            ("w", "ot ipaddr -v", "fd10::", "fd12::"),
            ("w", "ot ipaddr -v", "preferred:1", "preferred:0"),
            ("s", "ot netdata show", "med 1000", "med 0c00"),
            ("s", "ot netdata show", "fc00::/7", "::/0"),
            ("s", "ot netdata show", "Services:", "fc00::/7 s low 0400\nServices:"),
            ("s", "ot netdata show", "Done", ""),
        ]:
            def altered(board, name):
                reply = self.lab.exchange(board, name)
                if (board, name) == (key, command):
                    self.assertIn(old, reply)
                    return reply.replace(old, new)
                return reply
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                check_pair(altered, "m", "p", self.start)


if __name__ == "__main__":
    unittest.main()
