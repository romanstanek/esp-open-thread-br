"""Synthetic LAN mDNS timing evidence. No private capture or network needed."""
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

fixtures = run_path(str(Path(__file__).with_name("discovered_wire.py")))
capture, publication, tagged = (fixtures[key] for key in ("capture", "publication", "tagged"))
from discovery_gap import SECOND, report

OLD = ("fe80::1", "desk", "lab-node", "5540", "v=1", "fd00:2::3")
NEW = ("fe80::2", *OLD[1:])
UPDATE = (*NEW[:4], "v=2", NEW[-1])
RENUMBERED = (*NEW[:-1], "fd00:3::4")
ARGS = (OLD[0], NEW[0], OLD[1], OLD[2], OLD[4], OLD[5])
FAULT = 110 * SECOND
BASE = publication(OLD)
RETURN = publication(NEW, second=130)


def check(*items, fault=FAULT, **kwargs):
    return report(capture(*items), fault, *ARGS, **kwargs)


class Gap(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
