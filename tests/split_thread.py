"""Saved CLI transcript checks using synthetic OpenThread output."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from split_thread import address, verify

SERVERS = [address("fd00::1"), address("fd00::2")]
PEERS = [address("fd10::1"), address("fd10::2")]


def transcript(server):
    service = "_demo._udp.default.service.arpa."
    lines = [f"ot dns browse {service} {server} 53", f"DNS browse response for {service}",
             "lamp", "", "desk", "", "Done"]
    for n, (label, host) in enumerate((("desk", "left"), ("lamp", "right")), 1):
        lines += [f"ot dns servicehost {label} {service} {server} 53",
                  f"DNS service resolution response for {label} for service {service}",
                  f"Port:{12344+n}, Priority:0, Weight:0, TTL:10",
                  f"Host:{host}.default.service.arpa.",
                  f"HostAddress:fd10::{n} TTL:8", f"TXT:[v=3{n}] TTL:9", "", "Done"]
    return "\r\n".join(lines) + "\r\n"


class Transcript(unittest.TestCase):
    def test_control_phases(self):
        def singleton(server, label, details):
            browse, desk, lamp, _ = transcript(server).split("Done")
            resolution = desk if label == "desk" else lamp
            browse = browse.split("lamp")[0] + label + "\n"
            if details:
                browse += "Port:" + resolution.split("Port:")[1]
            return browse + "Done" + resolution + "Done\n"

        first = singleton(SERVERS[0], "desk", True)
        local = first + singleton(SERVERS[1], "lamp", True)
        withdrawn = first + singleton(SERVERS[1], "desk", False)
        for phase, data, wrong in (("local", local, withdrawn), ("withdrawn", withdrawn, local)):
            self.assertEqual(len(verify(data, SERVERS, PEERS, phase)), 2)
            for bad in (wrong, data.replace("TTL:8", "TTL:0", 1), data[:-5]):
                with self.assertRaises(ValueError):
                    verify(bad, SERVERS, PEERS, phase)

    def test_complete(self):
        report = verify("".join(map(transcript, SERVERS)), SERVERS, PEERS)
        self.assertEqual(len(report), 4)
        self.assertIn("fd00::2 lamp TTLs SRV=10 TXT=9 AAAA=8", report)

    def test_reject_mismatches(self):
        example = "".join(map(transcript, SERVERS))
        for old, new in (("lamp", "desk"), ("lamp", "lamp\ndesk"), ("desk", ""),
                         ("fd00::1", "fd00::2"), ("fd10::1", "fd10::2"),
                         (" 53", " 54"), ("TTL:8", "TTL:0"), ("v=31", "v=32"),
                         ("12345", "12346"), ("left.", "right."), ("Done", "Error 28"),
                         ("servicehost", "service"), (transcript(SERVERS[0]), "")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                verify(example.replace(old, new, 1), SERVERS, PEERS)

    def test_invalid_addresses(self):
        for ip in ("::", "fe80::1", "ff02::1", "fd00::1%en0"):
            with self.assertRaises(ValueError):
                address(ip)
        with self.assertRaises(ValueError):
            verify("".join(map(transcript, SERVERS)), SERVERS, SERVERS)


if __name__ == "__main__":
    unittest.main()
