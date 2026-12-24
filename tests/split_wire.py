"""Synthetic LAN evidence for two independent mDNS responders."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import frame, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from split_wire import verify
from discovery_trial import QUERY
from mdns_wire import AAAA, PTR, SRV, TXT

TYPE = "_demo._udp"
LEFT = ("fe80::1", "desk", "left", "12345", "v=1", "fd31:42:1::1")
RIGHT = ("fe80::2", "lamp", "right", "12346", "v=2", "fd31:42:1::2")
ROUTERS = (LEFT, RIGHT)


def label(text):
    data = text.encode()
    return bytes([len(data)]) + data


def publication(router, indices=(0, 1, 2, 3), ttl=60, flags=0x8400, src=None, dst="ff02::fb", second=100,
                ptr_host=False, subtype=None, priority=0, weight=0):
    source, instance, host, port, txt, address = router
    service = b"\x05_DEMO\x04_udp\x05local\0"
    name = label(instance) + service
    target = label(host) + b"\x05local\0"
    owner = label(subtype) + label("_sub") + service if subtype else service
    answers = [(owner, PTR, target if ptr_host else name), (name, SRV, pack("!3H", priority, weight, int(port)) + target),
               (name, TXT, label(txt)), (target, AAAA, IPv6Address(address).packed)]
    dns = pack("!6H", 0, flags, 0, 1, 0, len(indices) - 1)
    for i in indices:
        owner, kind, value = answers[i]
        dns += owner + pack("!HHIH", kind, 1, ttl, len(value)) + value
    data = bytearray(frame(dns, IPv6Address(src or source), IPv6Address(dst)))
    data[11] = IPv6Address(src or source).packed[-1]
    return record(data, sec=second)


def capture(*items):
    return BytesIO(header() + b"".join(items))


class Split(unittest.TestCase):
    def test_initial(self):
        browser = "fe80::3"
        data = bytearray(frame(QUERY, IPv6Address(browser)))
        data[11] = 3
        probe = record(data, sec=99)
        left, right = publication(LEFT), publication(RIGHT, second=101)
        early = publication(RIGHT, second=98)
        self.assertEqual(verify(capture(early, probe, left, right), TYPE, ROUTERS, initial=browser), 2)
        self.assertEqual(verify(capture(left, right), TYPE, ROUTERS), 2)
        for items in ((left, right), (early, probe, left), (probe, probe, left, right),
                      (probe, publication(LEFT, second=99), right),
                      (probe, left, publication(RIGHT, second=102)),
                      (probe, left, publication(RIGHT, second=101, dst=browser)),
                      (probe, publication(LEFT, ttl=1), right)):
            with self.assertRaises(ValueError):
                verify(capture(*items), TYPE, ROUTERS, initial=browser)
        with self.assertRaisesRegex(ValueError, "TTL budget"):
            verify(capture(publication(RIGHT, second=98, ttl=181), probe, left, right),
                   TYPE, ROUTERS, initial=browser, max_departing_ttl=180)

    def test_late_ttl_change_before_repeat_probe(self):
        browser = "fe80::3"
        data = bytearray(frame(QUERY, IPv6Address(browser)))
        data[11] = 3

        def probe(second):
            return record(data, sec=second)

        prefix = (probe(99), publication(LEFT), publication(RIGHT), probe(101),
                  publication(RIGHT, (0,), ttl=0, second=102))
        for phase, frames in (
                ("restored", (probe(280), publication(LEFT, second=281), publication(RIGHT, second=281))),
                ("withdrawn", (*prefix, probe(280), publication(LEFT, second=281)))):
            options = {phase: browser, "max_departing_ttl": 180}
            for first, second in ((1, 2), (2, 1), (2, 2)):
                updates = [publication(LEFT, (2,), second=283, ttl=t) for t in (first, second)]
                stream = capture(*frames, *updates, probe(284))
                if first == second:
                    verify(stream, TYPE, ROUTERS, **options)
                else:
                    with self.subTest(phase=phase, first=first), self.assertRaisesRegex(ValueError, "conflicting lifetimes"):
                        verify(stream, TYPE, ROUTERS, **options)
            for dst in ("ff02::fb", browser):
                for ttl in (1, 2):
                    # An update beyond the answer window can shorten the
                    # lifetime of an already observed answer.
                    change = publication(LEFT, (2,), second=283, ttl=ttl, dst=dst)
                    with self.subTest(phase=phase, dst=dst, ttl=ttl):
                        stream = capture(*frames, change, probe(284))
                        if ttl == 1:
                            with self.assertRaisesRegex(ValueError, "missing .*answer"):
                                verify(stream, TYPE, ROUTERS, **options)
                        else:
                            verify(stream, TYPE, ROUTERS, **options)

    def test_subtypes(self):
        base = [publication(router) for router in ROUTERS]
        shared = [publication(router, (0,), subtype="_both") for router in ROUTERS]
        desk = publication(LEFT, (0,), subtype="_desk")
        all_records = base + shared + [desk]
        self.assertEqual(verify(capture(*all_records), TYPE, ROUTERS, subtypes=True), 2)
        for i in range(len(all_records)):
            with self.subTest(missing=i), self.assertRaises(ValueError):
                verify(capture(*all_records[:i], *all_records[i+1:]), TYPE, ROUTERS, subtypes=True)
        for invalid in (publication(RIGHT, (0,), subtype="_desk"),
                        publication(LEFT, (0,), subtype="_both", src=RIGHT[0]),
                        publication(LEFT, (0,), subtype="_desk", ttl=0),
                        publication(LEFT, (0,), subtype="_both", ptr_host=True),
                        publication(RIGHT, second=160)):
            with self.assertRaises(ValueError):
                verify(capture(*all_records, invalid), TYPE, ROUTERS, subtypes=True)
        with self.assertRaises(ValueError):
            verify(capture(*all_records), TYPE, ROUTERS, subtypes=True, withdrawn="fe80::3")

    def test_srv_selection_matches_registration(self):
        for field in ("priority", "weight"):
            changed = publication(RIGHT, **{field: 1})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "conflicting LAN publication"):
                verify(capture(publication(LEFT), changed), TYPE, ROUTERS)

    def test_link(self):
        def tagged(router, vlan, mac):
            raw = bytearray(publication(router)[16:])
            raw[11] = mac
            raw[12:12] = pack("!HH", 0x8100, vlan)
            return record(raw)

        left, right = tagged(LEFT, 7, 1), tagged(RIGHT, 0xe007, 2)
        self.assertEqual(verify(capture(left, right), TYPE, ROUTERS), 2)
        for pair in [(left, tagged(RIGHT, 8, 2)), (left, tagged(RIGHT, 7, 1)),
                     (left, right, tagged(LEFT, 7, 3)), (publication(LEFT), right)]:
            with self.assertRaises(ValueError):
                verify(capture(*pair), TYPE, ROUTERS)

    def test_withdrawn(self):
        browser = "fe80::3"

        def query(second, *, mac=3, vlan=None):
            raw = bytearray(frame(QUERY, IPv6Address(browser)))
            raw[11] = mac
            if vlan is not None:
                raw[12:12] = pack("!HH", 0x8100, vlan)
            return record(raw, sec=second)

        left, right = publication(LEFT), publication(RIGHT)
        goodbye = publication(RIGHT, (0,), ttl=0, second=102)
        fresh, answer, end = query(161), publication(LEFT, second=162), query(163)
        good = (left, right, goodbye, fresh, answer, end)
        self.assertEqual(verify(capture(*good), TYPE, ROUTERS, withdrawn=browser), 1)
        # The combined trial sends one pair after expiry. A late repeat or
        # an extra attempt cannot rescue an unanswered first query.
        prefix = (query(99), left, right, query(101), goodbye)
        # Keep the negative controls beyond the unobserved refresh
        # deadline (99 + 180), so timing or missing answers reject them.
        after = (query(280), publication(LEFT, second=281), query(282))
        self.assertEqual(verify(capture(*prefix, *after), TYPE, ROUTERS, withdrawn=browser,
                                max_departing_ttl=180), 1)
        other = bytearray(frame(QUERY, IPv6Address("fe80::4")))
        other[11] = 4
        for foreign in ((*prefix[:1], record(other, sec=99), *prefix[1:], *after),
                        (*prefix, after[0], record(other, sec=280), *after[1:])):
            with self.assertRaisesRegex(ValueError, "competing browser"):
                verify(capture(*foreign), TYPE, ROUTERS, withdrawn=browser, max_departing_ttl=180)
        for case, tail in (
                ("late repeat", (*after[:2], query(299))),
                ("simultaneous", (query(280), publication(LEFT, second=282), query(282))),
                ("expired", (query(280), publication(LEFT, second=281, ttl=1), query(282))),
                ("first unanswered", (query(280), query(284), publication(LEFT, second=285), query(287)))):
            with self.subTest(case=case), self.assertRaises(ValueError):
                verify(capture(*prefix, *tail), TYPE, ROUTERS, withdrawn=browser, max_departing_ttl=180)
        # Native OT prepares host entries before service entries. The AAAA
        # goodbye can precede the PTR/SRV/TXT in the same multicast response.
        native = publication(RIGHT, (3, 0, 1, 2), ttl=0, second=102)
        self.assertEqual(verify(capture(left, right, native, goodbye, fresh, answer, end),
                                TYPE, ROUTERS, withdrawn=browser), 1)
        split = (publication(RIGHT, (3,), ttl=0, second=101), goodbye)
        self.assertEqual(verify(capture(left, right, *split, fresh, answer, query(164)),
                                TYPE, ROUTERS, withdrawn=browser), 1)
        # Neither traffic on another VLAN nor an unrelated mDNS frame
        # establishes the end of this browser's observation interval.
        other_link = record(bytes.fromhex("ffffffffffff020000000003810000080806") + bytes(46), sec=164)
        for bad in (good[1:], good[:-1], (left, right, fresh, answer, end),
                    (*good[:-1], other_link), (*good[:-1], publication(LEFT, second=164)),
                    (*good[:-1], query(162), other_link), (*good[:-1], query(164, vlan=8)),
                    (*good[:-1], query(164, mac=4)), (*good[:-1], query(164, mac=1)),
                    (publication(LEFT, ttl=2), right, goodbye, fresh, answer, end),
                    (left, publication(RIGHT, ttl=1), goodbye, fresh, answer, end),
                    (right, split[0], publication(LEFT, second=101), goodbye, fresh, answer, end),
                    (left, right, publication(RIGHT, (1,), ttl=1, second=101), goodbye, fresh, answer, end),
                    (left, right, goodbye, fresh, publication(LEFT, (0,), ttl=1, second=162),
                     publication(LEFT, (1, 2, 3), second=163), query(164)),
                    (left, right, goodbye, fresh, publication(LEFT, (0, 1), second=162),
                     query(162), publication(LEFT, (2, 3), second=163), query(164)),
                    (left, right, goodbye, fresh, publication(LEFT, second=162, dst=browser), end),
                    (left, right, goodbye, fresh, publication(LEFT, second=164), query(165)),
                    (left, right, publication(RIGHT, (2,), ttl=80, second=101, dst=browser),
                     goodbye, fresh, answer, end),
                    (*good, publication(LEFT, (0,), ptr_host=True, second=165)),
                    (left, right, goodbye, query(160), answer, end),
                    (left, right, goodbye, fresh, publication(LEFT, (0, 1, 2), second=162), end),
                    (left, right, goodbye, fresh, publication(LEFT, second=161), end),
                    (left, right, goodbye, publication(RIGHT, second=110), fresh, answer, end),
                    (*good, publication(RIGHT, second=165)),
                    (*good, publication(RIGHT, second=165, dst=browser)),
                    (*good, publication((*RIGHT[:1], "other", *RIGHT[2:]), (0,), second=165)),
                    (left, right, publication(RIGHT, (3,), ttl=95, second=101), goodbye, fresh, answer, end)):
            with self.assertRaises(ValueError):
                verify(capture(*bad), TYPE, ROUTERS, withdrawn=browser)

    def test_complete(self):
        raw = capture(publication(LEFT, (0, 1)), publication(RIGHT), publication(LEFT, (2, 3)), publication(RIGHT))
        self.assertEqual(verify(raw, TYPE, ROUTERS), 2)

    def test_missing_or_borrowed(self):
        for i in range(4):
            partial = publication(RIGHT, tuple(j for j in range(4) if j != i))
            for extra in (b"", publication(RIGHT, (i,), src=LEFT[0]), publication(RIGHT, (i,), flags=0),
                          publication(RIGHT, (i,), dst="fe80::3"), publication(RIGHT, (i,), ttl=0)):
                with self.subTest(field=i), self.assertRaises(ValueError):
                    verify(capture(publication(LEFT), partial, extra), TYPE, ROUTERS)

    def test_identity_and_values(self):
        for i, value in enumerate((LEFT[0], "DESK", "LEFT", "5555", "V=2", "fd00::44")):
            changed = RIGHT[:i] + (value,) + RIGHT[i+1:]
            with self.subTest(field=i), self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT)), TYPE, (LEFT, changed))
        for routers in ((LEFT,), (*ROUTERS, LEFT)):
            with self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT)), TYPE, routers)

    def test_conflict_withdrawal_and_expiry(self):
        for extra in (publication(RIGHT, src="fe80::3"), publication(LEFT, (0,), ttl=0),
                      publication((*RIGHT[:3], "2222", *RIGHT[4:])), publication(RIGHT, second=160), b"x"):
            with self.assertRaises(ValueError):
                verify(capture(publication(LEFT), publication(RIGHT), extra), TYPE, ROUTERS)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lan.pcap"
            path.write_bytes(capture(publication(LEFT), publication(RIGHT)).getvalue())
            cmd = [sys.executable, str(TOOLS / "split_wire.py"), str(path), TYPE, "--router", *LEFT, "--router", *RIGHT]
            self.assertIn("PASS", subprocess.check_output(cmd, text=True))
            cmd[-2] = "private-marker"
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("private-marker", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
