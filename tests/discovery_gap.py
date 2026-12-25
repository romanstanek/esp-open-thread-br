"""Synthetic LAN mDNS timing evidence. No private capture or network needed."""
import json
from io import BytesIO
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

fixtures = run_path(str(Path(__file__).with_name("discovered_wire.py")))
capture, publication, tagged = (fixtures[key] for key in ("capture", "publication", "tagged"))
from discovery_gap import SECOND, report
from test_mdns_pcap import header, record

OLD = ("fe80::1", "desk", "lab-node", "5540", "v=1", "fd00:2::3")
NEW = ("fe80::2", *OLD[1:])
UPDATE = (*NEW[:4], "v=2", NEW[-1])
PORT = 12347
EDIT = (*NEW[:3], str(PORT), *UPDATE[4:])
CHANGES = dict(updated_port=PORT, updated_txt="v=2")
RENUMBERED = (*NEW[:-1], "fd00:3::4")
ARGS = (OLD[0], NEW[0], OLD[1], OLD[2], OLD[4], OLD[5])
FAULT = 110 * SECOND
BASE = publication(OLD)
RETURN = publication(NEW, second=130)


def check(*items, fault=FAULT, **kwargs):
    return report(capture(*items), fault, *ARGS, **kwargs)


class Gap(unittest.TestCase):
    def test_first_replacement_interruption(self):
        key = "first_replacement_interruption_ns"
        self.assertNotIn(key, check(BASE, RETURN))

        def interruption(*items, **kwargs):
            return check(BASE, *items, track_interruption=True, **kwargs)[key]

        short = publication(NEW, ttl=2, second=130)
        tail = publication(OLD, ttl=0, second=135)
        early = publication(NEW, second=131)
        goodbye = publication(NEW, (3,), ttl=0, second=131)
        self.assertIsNone(interruption(short))  # Expiry beyond the capture.
        self.assertIsNone(interruption(short, early, tail))
        self.assertEqual(interruption(short, tail), 22 * SECOND)
        for refresh in (132, 133):
            later = publication(NEW, second=refresh)
            self.assertEqual(interruption(short, later), 22 * SECOND)
            self.assertEqual(interruption(short, goodbye, later), 21 * SECOND)
        # A coherent edit stays live even when the old value is withdrawn
        # at the same instant. A mixed version interrupts the complete set.
        srv = publication(EDIT, (1,), second=131)
        txt = publication(EDIT, (2,), second=131)
        old = publication(NEW, (1, 2), ttl=0, second=131)
        for changes in ((srv, old, txt), (old, txt, srv)):
            self.assertIsNone(interruption(RETURN, *changes, **CHANGES))
        self.assertEqual(interruption(RETURN, srv, publication(EDIT, (2,), second=132), **CHANGES), 21 * SECOND)

    def test_one_nanosecond_between_edits(self):
        srv = record(publication(EDIT, (1,))[16:], sec=135, frac=1)
        txt = record(publication(EDIT, (2,))[16:], sec=135, frac=2)
        stream = BytesIO(header(nano=True) + BASE + RETURN + srv + txt)
        result = report(stream, FAULT, *ARGS, **CHANGES)
        self.assertEqual(result["first_mixed_replacement_ns"], 25 * SECOND + 1)
        self.assertEqual(result["first_complete_updated_ns"], 25 * SECOND + 2)

    def test_expiry_with_host_only_tail(self):
        # Synthetic replay of Nexus seed 46. The service is 144.547 s
        # old and the host is 87 ms old when the registration expires.
        def at(indices, sec, usec):
            packet = publication(OLD, indices, ttl=180)
            return record(packet[16:], sec=sec, frac=usec)

        service = at((0, 1, 2), 155, 453000)
        address = at((3,), 299, 913000)
        goodbye = publication(OLD, ttl=0, second=301)
        result = check(service, address, goodbye, fault=300 * SECOND)
        self.assertEqual(result["old_service_records_expire_ns"], 35453000000)
        self.assertEqual(result["old_host_only_tail_ns"], 144460000000)
        self.assertIsNone(result["first_complete_replacement_ns"])
        # An earlier host expiry leaves no host-only interval.
        result = check(at((3,), 155, 453000), at((0, 1, 2), 299, 913000), goodbye,
                       fault=300 * SECOND)
        self.assertEqual(result["first_natural_expiry_ns"], 35453000000)
        self.assertEqual(result["old_host_only_tail_ns"], 0)

    def test_tied_version_change(self):
        retire = publication(NEW, (1, 2), ttl=0, second=135)
        change = publication(EDIT, (1, 2), second=135)
        for pair in ((retire, change), (change, retire)):
            result = check(BASE, RETURN, *pair, **CHANGES)
            self.assertEqual(result["first_complete_updated_ns"], 25 * SECOND)
            self.assertIsNone(result["first_mixed_replacement_ns"])
        for extra in (dict(priority=1), dict(weight=1)):
            for ttl in (0, 60):
                with self.assertRaises(ValueError):
                    check(BASE, RETURN, publication(NEW, (1,), second=135, ttl=ttl, **extra))

    def test_port_only(self):
        srv = publication(EDIT, (1,), second=135)
        result = check(BASE, RETURN, srv, updated_port=PORT)
        self.assertEqual(result["first_complete_replacement_ns"], 20 * SECOND)
        self.assertEqual(result["first_complete_updated_ns"], 25 * SECOND)
        self.assertIsNone(result["first_mixed_replacement_ns"])
        for invalid in (0, -1, 65536, True, str(PORT), int(OLD[3])):
            with self.subTest(port=invalid), self.assertRaises(ValueError):
                check(BASE, RETURN, updated_port=invalid)
        for row in (NEW[:3] + ("12348",) + NEW[4:], (NEW[0], NEW[1], "other", *EDIT[3:])):
            with self.assertRaises(ValueError):
                check(BASE, publication(row, (1,), second=135), updated_port=PORT)

    def test_mixed_service_is_not_recovery(self):
        for first, second in ((1, 2), (2, 1)):
            hybrid = (publication(NEW, (0, second, 3), second=120),
                      publication(EDIT, (first,), second=125))
            partial = check(BASE, *hybrid, **CHANGES)
            self.assertEqual(partial["first_mixed_replacement_ns"], 15 * SECOND)
            self.assertIsNone(partial["first_complete_replacement_ns"])
            self.assertIsNone(partial["first_complete_updated_ns"])
            fixed = publication(EDIT, (second,), second=135)
            complete = check(BASE, *hybrid, fixed, **CHANGES)
            self.assertEqual(complete["first_mixed_replacement_ns"], 15 * SECOND)
            self.assertEqual(complete["first_complete_replacement_ns"], 25 * SECOND)
            self.assertEqual(complete["first_complete_updated_ns"], 25 * SECOND)
            # A coherent original publication still counts before the edit.
            original = check(BASE, publication(NEW, second=115), *hybrid, fixed, **CHANGES)
            self.assertEqual(original["first_complete_replacement_ns"], 5 * SECOND)
            self.assertEqual(original["first_mixed_replacement_ns"], 15 * SECOND)
            self.assertEqual(original["first_complete_updated_ns"], 25 * SECOND)

    def test_mixed_requires_live_overlap(self):
        address = publication(RENUMBERED, (3,), second=130)
        for ttl, mixed in ((10, None), (11, 20 * SECOND)):
            result = check(BASE, publication(NEW, (0, 2), second=120, ttl=ttl),
                           publication(EDIT, (1,), second=125), address,
                           new_peer=RENUMBERED[-1], **CHANGES)
            self.assertEqual(result["first_mixed_replacement_ns"], mixed)
            self.assertIsNone(result["first_complete_replacement_ns"])
        # Two updates at the same tap timestamp cannot establish a hybrid.
        srv, txt = (publication(EDIT, (k,), second=135) for k in (1, 2))
        for pair in ((srv, txt), (txt, srv)):
            result = check(BASE, RETURN, *pair, **CHANGES)
            self.assertIsNone(result["first_mixed_replacement_ns"])
            self.assertEqual(result["first_complete_updated_ns"], 25 * SECOND)

    def test_rollback_is_per_field(self):
        for kind in (1, 2):
            update = publication(EDIT, (kind,), second=125)
            stale = publication(NEW, (kind,), second=140)
            for changes in ((update,), (publication(EDIT, (kind,), ttl=2, second=125),),
                            (update, publication(EDIT, (kind,), ttl=0, second=130))):
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    check(BASE, *changes, stale, **CHANGES)
            # Withdrawing the old value leaves the updated field live.
            result = check(BASE, update, publication(NEW, (kind,), ttl=0, second=130),
                           publication(EDIT, (0, 3-kind, 3), second=135), **CHANGES)
            self.assertEqual(result["first_complete_updated_ns"], 25 * SECOND)

    def test_refresh_and_replacement(self):
        refresh = publication(OLD, (1, 3), ttl=10, second=107)
        result = check(BASE, refresh, publication(NEW, (0, 1), second=120),
                       publication(NEW, (2, 3), second=130), publication(UPDATE, (2,), second=150),
                       updated_txt="v=2")
        self.assertEqual(result["first_natural_expiry_ns"], 7 * SECOND)
        self.assertEqual(result["first_complete_replacement_ns"], 20 * SECOND)
        self.assertEqual(result["first_complete_updated_ns"], 40 * SECOND)
        self.assertEqual(result["capture_end_ns"], 40 * SECOND)
        self.assertEqual(result["records"]["PTR"], dict(last_refresh_ns=-10 * SECOND,
                         ttl_s=60, natural_expiry_ns=50 * SECOND, old_goodbye_ns=None,
                         first_replacement_ns=10 * SECOND))
        self.assertEqual(result["records"]["AAAA"], dict(last_refresh_ns=-3 * SECOND,
                         ttl_s=10, natural_expiry_ns=7 * SECOND, old_goodbye_ns=None,
                         first_replacement_ns=20 * SECOND))

    def test_renumbering(self):
        peer = RENUMBERED[-1]
        three = publication(NEW, (0, 1, 2), second=115)
        goodbye = publication(OLD, (3,), ttl=0, second=120)
        last = publication(RENUMBERED, (3,), second=130)
        change = publication((*UPDATE[:-1], peer), second=135)
        r = check(BASE, three, goodbye, last, change, updated_txt="v=2", new_peer=peer)
        self.assertTrue(r["expect_prefix_change"])
        self.assertEqual(r["records"]["AAAA"]["old_goodbye_ns"], 10 * SECOND)
        self.assertEqual(r["first_complete_replacement_ns"], 20 * SECOND)
        self.assertEqual(r["first_complete_updated_ns"], 25 * SECOND)
        self.assertIsNone(check(BASE, three, goodbye, new_peer=peer)["first_complete_replacement_ns"])
        for rows in ((BASE, RETURN), (BASE, three, last, publication(NEW, second=140)),
                     (BASE, publication((OLD[0], *RENUMBERED[1:]), ttl=0, second=125), last)):
            with self.assertRaises(ValueError):
                check(*rows, new_peer=peer)
        for bad in (OLD[-1], "fd00:2::5", "fd00:3::", "fe80::4", peer+"%en0"):
            with self.assertRaises(ValueError):
                check(BASE, three, new_peer=bad)
        with self.assertRaises(ValueError):
            check(BASE, three, last)

    def test_no_live_rollback_after_update(self):
        update = publication(UPDATE, (2,), second=135)
        stale = publication(NEW, (2,), second=140)
        for prefix in ((RETURN, update), (update,), (update, publication(UPDATE, (2,), ttl=0, second=137)),
                       (publication(UPDATE, (2,), ttl=2, second=135),)):
            with self.assertRaisesRegex(ValueError, "stale live TXT"):
                check(BASE, *prefix, stale, updated_txt="v=2")
        # A late goodbye for the superseded value cannot remove the new one.
        result = check(BASE, update, publication(NEW, (2,), ttl=0, second=140),
                       publication(NEW, (0, 1, 3), second=145), updated_txt="v=2")
        self.assertEqual(result["first_complete_updated_ns"], 35 * SECOND)

    def test_renumbered_update_rejects_conflicting_refresh(self):
        peer = RENUMBERED[-1]
        fresh = publication((*UPDATE[:-1], peer), second=125)
        for kind, conflicting in ((1, (*RENUMBERED[:3], "12345", *RENUMBERED[4:])),
                                  (1, (NEW[0], NEW[1], "other", *RENUMBERED[3:])),
                                  (2, RENUMBERED), (3, UPDATE)):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                check(BASE, fresh, publication(conflicting, (kind,), second=130),
                      new_peer=peer, updated_txt="v=2")

    def test_no_replacement(self):
        goodbye = publication(OLD, ttl=0, second=111)
        result = check(BASE, goodbye, publication(NEW, second=115, flags=0),
                       publication(NEW, second=120, dst="fe80::4"), fault=FAULT + 1)
        self.assertEqual(result["records"]["SRV"]["old_goodbye_ns"], SECOND - 1)
        self.assertEqual(result["first_natural_expiry_ns"], 50 * SECOND - 1)
        self.assertIsNone(result["first_complete_replacement_ns"])
        self.assertIsNone(result["records"]["TXT"]["first_replacement_ns"])

    def test_replacement_must_overlap(self):
        last = publication(NEW, (3,), second=130)
        first = publication(NEW, (0, 1, 2), second=115, ttl=15)
        for subset in ((first,), (publication(NEW, (0, 1, 2), second=115),
                                 publication(NEW, (0,), second=120, ttl=0))):
            self.assertIsNone(check(BASE, *subset, last)["first_complete_replacement_ns"])
        result = check(BASE, first, last, publication(NEW, (0, 1, 2), second=135))
        self.assertEqual(result["first_complete_replacement_ns"], 25 * SECOND)

    def test_bad_initial_evidence(self):
        for items in ((BASE,), (RETURN,), (publication(OLD, (1, 2, 3)), RETURN),
                      (publication(OLD, ttl=10), RETURN),
                      (BASE, publication(OLD, (0,), ttl=0, second=108), RETURN),
                      (BASE, publication(NEW, second=109), RETURN),
                      (BASE, publication(OLD, second=110), RETURN),
                      (BASE, publication(OLD, second=112), RETURN),
                      (BASE, publication(UPDATE, second=130)),
                      (BASE, tagged(RETURN)), (BASE, RETURN[:-1])):
            with self.assertRaises(ValueError):
                check(*items)
        self.assertEqual(check(tagged(BASE), tagged(RETURN))["first_complete_replacement_ns"], 20 * SECOND)

    def test_tied_changes_are_ambiguous(self):
        for change in (publication(UPDATE, (2,), second=130), publication(NEW, ttl=0, second=130)):
            with self.assertRaises(ValueError):
                check(BASE, RETURN, change, updated_txt="v=2")
        self.assertEqual(check(BASE, RETURN, RETURN)["first_complete_replacement_ns"], 20 * SECOND)

    def test_goodbye_tied_with_last_missing_record(self):
        initial = publication(UPDATE, (0, 1, 2), second=120)
        address = publication(NEW, (3,), second=130)
        goodbye = publication(NEW, (0,), ttl=0, second=130)
        restore = publication(NEW, (0,), second=135)
        for pair in ((address, goodbye), (goodbye, address)):
            for tail, expected in (((), None), ((restore,), 25 * SECOND)):
                result = check(BASE, initial, *pair, *tail, updated_txt="v=2")
                self.assertEqual(result["first_complete_replacement_ns"], expected)
                self.assertEqual(result["first_complete_updated_ns"], expected)

    def test_replacement_needs_distinct_stable_publishers(self):
        def alter(item, offset, value):
            frame = bytearray(item)
            frame[16 + offset] = value  # classic pcap record header
            return bytes(frame)

        for items in ((alter(BASE, 5, 1), RETURN), (BASE, alter(RETURN, 5, 1)),
                      (BASE, alter(RETURN, 11, 1)), (BASE, alter(RETURN, 6, 3)),
                      (BASE, alter(publication(OLD, second=105), 11, 3), RETURN),
                      (BASE, alter(publication(NEW, (1,), second=120), 11, 3), RETURN)):
            with self.assertRaises(ValueError):
                check(*items)

    def test_inputs(self):
        for kwargs in (dict(fault=0), dict(fault=130 * SECOND), dict(port=0),
                       dict(port=2000), dict(updated_txt=OLD[4])):
            with self.assertRaises(ValueError):
                check(BASE, RETURN, **kwargs)
        for bad in (OLD[0], "fe80::2%en0", OLD[-1]):
            with self.assertRaises(ValueError):
                report(capture(BASE, RETURN), FAULT, OLD[0], bad, *ARGS[2:])

    def test_private_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.pcap"
            path.write_bytes(capture(BASE, RETURN).getvalue())
            cmd = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "tools/discovery_gap.py"),
                   str(path), str(FAULT), *ARGS]
            for args in (cmd, cmd[:-1] + ["private-marker"]):
                result = subprocess.run(args, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0 if args == cmd else 2)
                if args == cmd:
                    self.assertEqual(json.loads(result.stdout)["first_complete_replacement_ns"], 20 * SECOND)
                for marker in ("private-marker", *ARGS):
                    self.assertNotIn(marker, result.stdout + result.stderr)
            path.write_bytes(capture(BASE, publication(RENUMBERED, second=130)).getvalue())
            result = subprocess.run(cmd + ["--new-peer", RENUMBERED[-1]], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["expect_prefix_change"])
            self.assertNotIn(RENUMBERED[-1], result.stdout + result.stderr)
            changed = (*EDIT[:-1], RENUMBERED[-1])
            path.write_bytes(capture(BASE, publication(changed, second=130)).getvalue())
            for port, code in ((str(PORT), 0), ("12348", 2)):
                result = subprocess.run(cmd + ["--new-peer", changed[-1], "--updated-txt", changed[4],
                                               "--updated-port", port], text=True, capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 0:
                    row = json.loads(result.stdout)
                    self.assertEqual(row["first_complete_updated_ns"], 20 * SECOND)
                    self.assertIsNone(row["first_mixed_replacement_ns"])
                for marker in ("private-marker", *ARGS, *changed, port):
                    self.assertNotIn(marker, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
