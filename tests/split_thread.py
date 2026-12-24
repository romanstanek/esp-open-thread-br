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


def singleton(server, label, details):
    browse, desk, lamp, _ = transcript(server).split("Done")
    resolution = desk if label == "desk" else lamp
    browse = browse.split("lamp")[0] + label + "\n"
    if details:
        browse += "Port:" + resolution.split("Port:")[1]
    return browse + "Done" + resolution + "Done\n"


class Transcript(unittest.TestCase):
    def test_subtypes(self):
        def browse(server, subtype, labels):
            name = f"_{subtype}._sub._demo._udp.default.service.arpa."
            return f"ot dns browse {name} {server} 53\nDNS browse response for {name}\n{labels}\nDone\n"

        base = "".join(map(transcript, SERVERS))
        shared = "".join(browse(s, "both", "desk\nlamp") for s in SERVERS)
        details = transcript(SERVERS[0]).split("Done")[1].split("Port:")[1].strip()
        local = browse(SERVERS[0], "desk", "desk\nPort:" + details)
        remote = browse(SERVERS[1], "desk", "desk")
        trial = shared + local + remote + base
        self.assertEqual(len(verify(trial, SERVERS, PEERS, "subtypes")), 4)
        for bad in (base, shared + local + base, trial + remote, trial.replace("desk\nlamp", "desk", 1),
                    trial.replace("desk\nlamp", "lamp\nlamp", 1),
                    trial.replace(remote, browse(SERVERS[1], "desk", "lamp")),
                    trial.replace("servicehost desk _demo", "servicehost desk _both._sub._demo", 1),
                    trial.replace("response for _both", "response for _desk", 1)):
            with self.assertRaises(ValueError):
                verify(bad, SERVERS, PEERS, "subtypes")
        with self.assertRaises(ValueError):
            verify(trial, SERVERS, PEERS)

    def test_control_phases(self):
        first = singleton(SERVERS[0], "desk", True)
        local = first + singleton(SERVERS[1], "lamp", True)
        withdrawn = first + singleton(SERVERS[1], "desk", False)
        for phase, data, wrong in (("local", local, withdrawn), ("withdrawn", withdrawn, local)):
            self.assertEqual(len(verify(data, SERVERS, PEERS, phase)), 2)
            for bad in (wrong, data.replace("TTL:8", "TTL:0", 1), data[:-5]):
                with self.assertRaises(ValueError):
                    verify(bad, SERVERS, PEERS, phase)
            missing = data.replace(first, singleton(SERVERS[0], "desk", False))
            with self.assertRaises(ValueError):
                verify(missing, SERVERS, PEERS, phase)
        # P4 must use the LAN proxy to resolve MP10's remaining service.
        remote = singleton(SERVERS[1], "desk", True)
        local_long = first.replace("TTL:10", "TTL:180")
        self.assertEqual(len(verify(local_long + remote, SERVERS, PEERS, "withdrawn")), 2)
        for field in ("TTL:10", "TTL:8", "TTL:9"):
            for part in (0, 1):  # browse additions, explicit servicehost
                parts = remote.split("Done")
                parts[part] = parts[part].replace(field, "TTL:11")
                with self.subTest(field=field, part=part), self.assertRaises(ValueError):
                    verify(first + "Done".join(parts), SERVERS, PEERS, "withdrawn")

    def test_incomplete_remote_browse(self):
        first, remote = (singleton(server, "desk", True) for server in SERVERS)
        browse, explicit = remote.split("Done", 1)
        address = "HostAddress:fd10::1 TTL:8"
        missing = "HostAddress:0:0:0:0:0:0:0:0 TTL:0"
        txt = "TXT:[v=31] TTL:9"
        partial = browse.replace(address, missing)
        for addition in (partial, partial.replace(txt, "TXT:[] TTL:0")):
            with self.subTest(addition=addition):
                result = verify(first + addition + "Done" + explicit, SERVERS, PEERS, "withdrawn")
                self.assertEqual(result, verify(first + remote, SERVERS, PEERS, "withdrawn"))
        for bad in (browse.replace(txt, "TXT:[] TTL:0"), partial.replace(txt, "TXT:[] TTL:1"),
                    partial.replace(txt, "TXT:[v=31] TTL:0"), partial.replace(txt, "TXT:[v=32] TTL:9"),
                    partial.replace(txt, "TXT:[v=31] TTL:11"), partial.replace("TTL:10", "TTL:11"),
                    partial.replace("left.", "right."), partial.replace("TTL:0", "TTL:8"),
                    partial.replace(missing, "HostAddress::: TTL:0"), partial.replace(missing, ""),
                    partial.replace(missing, "HostAddress:fd10::1 TTL:0")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify(first + bad + "Done" + explicit, SERVERS, PEERS, "withdrawn")
        for bad in (first.replace(address, missing, 1) + remote, first + partial + "Done",
                    first + explicit + partial + "Done", first + partial + "Done" + explicit.replace(address, missing),
                    first + partial + "Done" + explicit.replace(txt, "TXT:[] TTL:0")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify(bad, SERVERS, PEERS, "withdrawn")

    def test_complete(self):
        report = verify("".join(map(transcript, SERVERS)), SERVERS, PEERS)
        self.assertEqual(len(report), 4)
        self.assertIn("fd00::2 lamp TTLs SRV=10 TXT=9 AAAA=8", report)

    def test_split_ttl_by_owner(self):
        for index in range(2):
            for label, owner in (("desk", 0), ("lamp", 1)):
                for ttl in (11, 4294967296):
                    pair = list(map(transcript, SERVERS))
                    prefix, records = pair[index].split(f"servicehost {label} ")
                    pair[index] = prefix + f"servicehost {label} " + records.replace("TTL:8", f"TTL:{ttl}", 1)
                    with self.subTest(index=index, label=label, ttl=ttl):
                        if index == owner and ttl == 11:
                            self.assertEqual(len(verify("".join(pair), SERVERS, PEERS)), 4)
                        else:
                            with self.assertRaises(ValueError):
                                verify("".join(pair), SERVERS, PEERS)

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
