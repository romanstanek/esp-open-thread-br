"""Synthetic Darwin routing socket messages. No sockets or external commands."""
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
from struct import pack
import sys
import unittest
from unittest.mock import mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from route_events import decode, observe, overlap, summarize

PREFIX = IPv6Network("fd22:3:4:5::/64")
PEER = "fd22:3:4:5::8"
INDEX = 7
GATEWAY = "fe80::a:b"
# Darwin SDK net/route.h: 36 bytes through rtm_inits and 14 32-bit
# rt_metrics fields. The 16-bit rtm_index is followed by two padding bytes.
HEADER = 92
HOST = 0x4


def ipv6(address, scope=0):
    # netinet6/in6.h sockaddr_in6 and Darwin AF_INET6 (30).
    return pack("<BB6x16sI", 28, 30, IPv6Address(address).packed, scope)


DST = ipv6(PREFIX.network_address)
GW = ipv6(GATEWAY, INDEX)
MASK = ipv6(PREFIX.netmask)
SHORT_MASK = pack("<BB6x8s", 16, 0, b"\xff" * 8)


def message(kind=4, *, dst=DST, gateway=GW, mask=MASK, index=INDEX, flags=3, error=0):
    # Darwin uses 4-byte sockaddr alignment even on a 64-bit host.
    addresses = [(1, dst), (2, gateway), (4, mask)]
    bits = sum(bit for bit, value in addresses if value is not None)
    body = b"".join(value + bytes(-len(value) % 4) for _, value in addresses if value is not None)
    return pack("<HBBH2xIIiiiiI56x", HEADER + len(body), 5, kind, index, flags, bits,
                123, 456, error, 0, 0) + body


class RouteEvents(unittest.TestCase):
    def assert_event(self, event, expected):
        self.assertIsInstance(event, dict)
        self.assertEqual({key: event[key] for key in expected}, expected)

    def test_prefix_events(self):
        for kind, name in ((1, "add"), (2, "delete"), (3, "change"), (4, "get")):
            for mask in (MASK, SHORT_MASK):
                with self.subTest(kind=name, mask_length=len(mask)):
                    self.assert_event(decode(message(kind, mask=mask), PREFIX, INDEX), {
                        "kind": name, "target": "prefix", "gateway": GATEWAY,
                        "interface_match": True, "error": 0,
                    })

    def test_cached_host_embedded_scope(self):
        packet = message(dst=ipv6(PEER), gateway=ipv6("fe80:7::a:b"), flags=3 | HOST, mask=None)
        self.assert_event(decode(packet, PREFIX, INDEX), {
            "kind": "get", "target": "host", "gateway": GATEWAY, "interface_match": True, "error": 0,
        })

    def test_changed_interface(self):
        packet = message(3, index=8, gateway=ipv6(GATEWAY, 8))
        self.assert_event(decode(packet, PREFIX, INDEX), {
            "kind": "change", "target": "prefix", "gateway": GATEWAY, "interface_match": False, "error": 0,
        })

    def test_miss_preserves_error_without_gateway(self):
        packet = message(7, dst=ipv6(PEER), gateway=None, mask=None, flags=HOST, index=0, error=65)
        self.assert_event(decode(packet, PREFIX, INDEX), {
            "kind": "miss", "target": "host", "gateway": None, "interface_match": False, "error": 65,
        })

    def test_failed_lookup_without_host_flag_or_mask(self):
        for kind, name in ((4, "get"), (7, "miss")):
            packet = message(kind, dst=ipv6(PEER), gateway=None, mask=None, flags=0, index=0, error=3)
            self.assert_event(decode(packet, PREFIX, INDEX), {
                "kind": name, "target": "lookup", "gateway": None, "interface_match": False, "error": 3,
            })

    def test_unrelated(self):
        for packet in (
            pack("<HBB12x", 16, 5, 0x0e),  # RTM_IFINFO has its own message layout.
            message(dst=pack("<BB14x", 16, 2), gateway=None, mask=None, flags=HOST),
            message(dst=ipv6("fd22:3:4:6::")),
            message(dst=ipv6("fd22:3:4:6::8"), flags=3 | HOST, mask=None),
            message(mask=ipv6("ffff:ffff:ffff:ffff:ffff::")),
            message(dst=ipv6("::"), mask=ipv6("::")),
        ):
            with self.subTest(packet=packet):
                self.assertIsNone(decode(packet, PREFIX, INDEX))

    def test_truncated_or_inconsistent_records(self):
        packet = message()
        for broken in (
            packet[:-1], packet + b"\0",
            pack("<H", HEADER - 1) + packet[2:HEADER - 1],
            pack("<H", len(packet) - 4) + packet[2:-4],  # Truncated final sockaddr.
            packet[:HEADER] + b"\xff" + packet[HEADER + 1:],
        ):
            with self.subTest(length=len(broken)), self.assertRaises(ValueError):
                decode(broken, PREFIX, INDEX)

    def test_replaced_interface_before_open(self):
        sample = dict(prefix=str(PREFIX), interface="en0", interface_index=INDEX)
        with patch("route_events.sys.platform", "darwin"), \
                patch.object(Path, "open", mock_open(read_data=json.dumps(sample))), \
                patch("route_events.socket.if_nametoindex", return_value=INDEX + 1), \
                patch("route_events.socket.socket") as socket:
            with self.assertRaises(ValueError):
                observe(Path("table"), Path("events"), 1)
            socket.assert_not_called()

    def test_interface_index_and_tied_snapshot(self):
        samples = [dict(at=t, prefix=str(PREFIX), interface="en0", interface_index=INDEX,
                        gateways=[GATEWAY]) for t in (100, 101, 102)]
        events = [
            dict(kind="start", prefix=str(PREFIX), interface="en0", index=INDEX, seq=0, at=100, elapsed=0),
            dict(decode(message(), PREFIX, INDEX), seq=1, at=101, elapsed=1),
            dict(kind="end", seq=2, at=102, elapsed=2)]
        report = summarize(events, samples)
        self.assertIs(report["interface_index_verified"], True)
        self.assertEqual(report["gets_matching_both_samples"], 1)
        with self.assertRaises(ValueError):
            summarize([dict(events[0], index=INDEX + 1), *events[1:]], samples)
        for index in (INDEX + 1, float(INDEX), None):
            with self.subTest(index=index), self.assertRaises(ValueError):
                summarize(events, [samples[0], dict(samples[1], interface_index=index), samples[2]])
        legacy = dict(samples[1])
        del legacy["interface_index"]
        with self.assertRaises(ValueError):
            summarize(events, [samples[0], legacy, samples[2]])
        samples[1]["gateways"] = []
        report = summarize(events, samples)
        self.assertEqual(report["gets_matching_both_samples"], 0)
        self.assertEqual(report["gets_not_matching_both_samples"], 1)

    def test_interrupted_observer_overlap(self):
        samples = [dict(at=t, prefix=str(PREFIX), interface="en0", gateways=[GATEWAY])
                   for t in range(100, 114)]
        indexed = [dict(row, interface_index=INDEX) for row in samples]
        get = decode(message(), PREFIX, INDEX)
        events = [dict(kind="start", prefix=str(PREFIX), interface="en0", index=INDEX),
                  get.copy(), get.copy(), dict(kind="heartbeat"), dict(kind="end")]
        for i, (row, elapsed) in enumerate(zip(events, (0, 1, 5, 10, 11))):
            row.update(seq=i, at=101 + elapsed, elapsed=elapsed)
        partial = [dict(row) for row in events[:-1]]
        partial[2]["at"] += 0.0003
        result = overlap((samples, events), (indexed, partial))
        self.assertEqual(result, dict(diagnostic_only=True, overlap_s=10, ended=[True, False],
                                      interface_index_verified=[False, True], notifications=[2, 2],
                                      same_ordered_payloads=True, max_receipt_delta_us=300))
        # The last heartbeat must strictly follow the entire requested window.
        with self.assertRaises(ValueError):
            summarize(partial, indexed, "1970-01-01T00:01:49+00:00")
        for pair in ((samples, []), (indexed, events.copy()), (samples.copy(), partial)):
            for order in (((samples, events), pair), (pair, (samples, events))):
                with self.assertRaises(ValueError):
                    overlap(*order)
        partial[1]["error"] = 3
        result = overlap((samples, events), (indexed, partial))
        self.assertFalse(result["same_ordered_payloads"])
        self.assertIsNone(result["max_receipt_delta_us"])
        partial[1].update(at=101, elapsed=0)  # Tied with start, excluded.
        self.assertEqual(overlap((samples, events), (indexed, partial))["notifications"], [2, 1])
        with self.assertRaises(ValueError):
            overlap((samples, events), (indexed, partial[:2]))
        with self.assertRaises(ValueError):
            overlap((indexed, events), (samples, [dict(events[0], index=INDEX+1), *events[1:]]))

    def test_change_between_samples_and_failed_lookup(self):
        samples = [dict(at=t, prefix=str(PREFIX), interface="en0", gateways=[GATEWAY])
                   for t in range(100, 114)]
        events = [
            dict(kind="start", prefix=str(PREFIX), interface="en0", index=INDEX),
            decode(message(mask=pack("<BB6x8s", 16, 255, b"\xff" * 8)), PREFIX, INDEX),
            decode(message(2), PREFIX, INDEX),
            decode(message(7, dst=ipv6(PEER), gateway=None, mask=None, error=3), PREFIX, INDEX),
            decode(message(1), PREFIX, INDEX),
            decode(message(dst=ipv6(PEER), gateway=ipv6("fe80::9"), flags=7, mask=None), PREFIX, INDEX),
            dict(kind="heartbeat"), dict(kind="end")]
        for i, (event, elapsed) in enumerate(zip(events, (0, 1, 4.1, 4.3, 4.4, 5, 10, 11))):
            event.update(seq=i, at=101 + elapsed, elapsed=elapsed)
        at = "1970-01-01T00:01:45.300000+00:00"
        report = summarize(events, samples, at)
        self.assertIs(report["interface_index_verified"], False)
        self.assertTrue(report["ended"])
        self.assertEqual(report["gets_matching_both_samples"], 1)
        self.assertEqual(report["gets_not_matching_both_samples"], 1)
        near = report["within_two_seconds"]
        self.assertEqual([r["kind"] for r in near], ["delete", "miss", "add", "get"])
        self.assertEqual([r["gateway"] for r in near], [1, None, 1, 2])
        self.assertEqual(near[1]["error"], 3)
        self.assertEqual(near[-1]["flags"], 7)
        self.assertIs(near[-1]["matching_both_samples"], False)
        for flags, error, wanted in ((7, 0, True), (7 | 8, 0, False), (7 | 0x1000, 0, False),
                                     (7, 3, None)):
            updated = events.copy()
            updated[5] = dict(events[5], gateway=GATEWAY, flags=flags, error=error)
            get = summarize(updated, samples, at)["within_two_seconds"][-1]
            self.assertEqual(get["flags"], flags)
            self.assertIs(get["matching_both_samples"], wanted)
        for private in (GATEWAY, PEER, "en0", "fe80::9", str(PREFIX)):
            self.assertNotIn(private, str(report))
        for index, change in [(0, {"interface": "en1"}), (0, {"prefix": "fd10::/64"}),
                              (1, {"seq": True}), (1, {"elapsed": 5}), (2, {"at": 100}),
                              (3, {"destination": "fd55::1"}), (4, {"error": False}),
                              (5, {"gateway": "fe80::1%en0"}), (6, {"kind": "end"}),
                              (7, {"elapsed": 26, "at": 127})]:
            rows = events.copy()
            rows[index] = dict(rows[index], **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize(rows, samples, at)
        with self.assertRaises(ValueError):
            summarize(events, samples, "1970-01-01T00:01:43Z")


if __name__ == "__main__":
    unittest.main()
