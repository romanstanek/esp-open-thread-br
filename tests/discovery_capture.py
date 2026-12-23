"""Replay actual OT mDNS payloads in synthetic, checksummed Ethernet frames."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import socket

from test_mdns_pcap import frame, header, record
from discovery_trial import GROUP, PHASES, SECOND, QUERY, browse, markers, verify
from mdns_pcap import packets

ROUTER = IPv6Address("fe80::1")
BROWSER = IPv6Address("fe80::2")


def load(path):
    frames = []
    timeline = []
    address = None
    complete = False
    for line in path.read_text().splitlines():
        if line.startswith("MARK "):
            _, ms, phase = line.split()
            timeline.append(f"{phase} {int(ms)*1000000}")
        if line.startswith("FRAME "):
            _, ms, sender, dns = line.split()
            frames.append((int(ms)*1000000, ROUTER if sender == "router" else BROWSER, GROUP, bytes.fromhex(dns)))
        if line.startswith("OMR "):
            address = IPv6Address(bytes.fromhex(line.split()[1]))
        if line == "PASS  native SRP trial":
            complete = True
    if not complete or not address:
        raise ValueError("incomplete simulation")
    return markers(timeline), frames, address


def capture(frames):
    data = bytearray(header(nano=True))
    for stamp, src, dst, payload in frames:
        sec, frac = divmod(stamp, SECOND)
        data.extend(record(frame(payload, src, dst), frac, sec))
    return data


class Trial(unittest.TestCase):
    def test_browser(self):
        with patch("socket.if_nametoindex", return_value=7), patch("socket.socket") as constructor:
            sock = constructor.return_value.__enter__.return_value
            sock.sendto.return_value = len(QUERY)
            with self.assertRaises(ValueError):
                browse("lab", peer)
            constructor.assert_not_called()
            browse("lab", BROWSER)
            sock.bind.assert_called_once_with((str(BROWSER), 5353, 0, 7))
            sock.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, 7)
            sock.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
            sock.sendto.assert_called_once_with(QUERY, (str(GROUP), 5353, 0, 7))
            self.assertEqual(QUERY, next(f[3] for f in frames if f[1] == BROWSER))

    def test_full(self):
        result = verify(packets(BytesIO(capture(frames))), times, ROUTER, BROWSER, peer)
        self.assertEqual(result["answers"]["rename"]["complete_browses"], 2)
        self.assertGreater(result["post_ttl_browse_ms"], 0)

    def test_gaps(self):
        for i, phase in enumerate(PHASES):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                subset = [f for f in frames if f[0] < times[i] or
                          (i+1 < len(times) and f[0] >= times[i+1])]
                verify(subset, times, ROUTER, BROWSER, peer)

    def test_stale(self):
        answer = next(f for f in frames if f[1] == ROUTER and b"v=1" in f[3] and f[3][2] & 128)
        for i in (0, 2, 3, 4, 5, 6, 7):
            with self.subTest(phase=PHASES[i]), self.assertRaisesRegex(ValueError, "stale|before|still advertised"):
                verify(sorted(frames + [(times[i]+1, *answer[1:])]), times, ROUTER, BROWSER, peer)
        with self.assertRaisesRegex(ValueError, "conflicting source"):
            verify(sorted(frames + [(answer[0], BROWSER, *answer[2:])]), times, ROUTER, BROWSER, peer)
        with self.assertRaisesRegex(ValueError, "stale"):
            verify(frames, times, ROUTER, BROWSER, IPv6Address("fd00::1"))

    def test_bad_capture(self):
        with self.assertRaisesRegex(ValueError, "partial"):
            verify(packets(BytesIO(capture(frames) + b"x")), times, ROUTER, BROWSER, peer)
        with self.assertRaises(ValueError):
            markers(["off 10", "update 20"])
        with self.assertRaises(ValueError):
            markers(["off 10", "on 10"])

    def test_expired_service_cannot_return(self):
        answer = next(f for f in frames if f[1] == ROUTER and b"v=3" in f[3] and f[3][2] & 128)
        with self.assertRaisesRegex(ValueError, "still advertised"):
            verify(sorted(frames + [(times[6]-SECOND, *answer[1:])]), times, ROUTER, BROWSER, peer)

    def test_announcement_alone_cannot_pass(self):
        only_announcements = [f for f in frames if not (times[2] <= f[0] < times[3] and f[1] == BROWSER)]
        with self.assertRaisesRegex(ValueError, "update: incomplete"):
            verify(only_announcements, times, ROUTER, BROWSER, peer)

    def test_early_probe(self):
        changed = [(times[5]+165*SECOND if src == BROWSER and times[5] < t < times[6] else t,
                    src, dst, data) for t, src, dst, data in frames]
        with self.assertRaisesRegex(ValueError, "post-TTL"):
            verify(sorted(changed), times, ROUTER, BROWSER, peer)


if __name__ == "__main__":
    times, frames, peer = load(Path(sys.argv.pop(1)))
    unittest.main()
