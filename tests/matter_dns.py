"""Synthetic CLI evidence for a scoped Mac controller and independent Thread peer."""
from ipaddress import IPv6Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from matter_dns import verify


INSTANCE = "A1234567890BCDEF-0000000000000001"
SERVICE = "_matter._tcp.default.service.arpa."
HOST = "02ABCDEF1234.default.service.arpa."
EXPECTED = dict(instance=INSTANCE, server="fd00:1::2", mac="02:ab:cd:ef:12:34", ipv6="fd00:2::3", port=5550)
LOG = "\r\n".join((
    f"ot dns servicehost {INSTANCE} {SERVICE} fd00:1::2 53",
    f"DNS service resolution response for {INSTANCE} for service {SERVICE}",
    "Port:5550, Priority:0, Weight:0, TTL:10",
    f"Host:{HOST}",
    "HostAddress:fd00:2:0:0:0:0:0:3 TTL:8",
    "TXT:[] TTL:1", "", "Done", "",
))


class MatterDns(unittest.TestCase):
    def test_resolution(self):
        self.assertEqual(verify(LOG, **EXPECTED), dict(srv=10, aaaa=8, txt=1))
        for port in (1024, 65535):
            config = dict(EXPECTED, port=port, server=IPv6Address(EXPECTED["server"]),
                          ipv6=IPv6Address(EXPECTED["ipv6"]))
            verify(LOG.replace("5550", str(port)).replace(HOST, HOST.lower()).replace("\r", ""), **config)

    def test_expected_fields(self):
        for key, values in {
            "instance": (INSTANCE.lower(), INSTANCE[:-1], INSTANCE[:-1]+"2", None),
            "mac": ("00:00:00:00:00:00", "03:ab:cd:ef:12:34", "02:ab:cd:ef:12:35", "02ABCDEF1234", None),
            "server": ("fd00:1::4", "fd00:1::2%en0", "fe80::2", EXPECTED["ipv6"], None),
            "ipv6": ("fd00:2::4", "fd00:2::", "fd00:2::3%en0", "fe80::3", EXPECTED["server"], []),
            "port": (5551, "5550", 5550.0, True),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    verify(LOG, **dict(EXPECTED, **{key: value}))
        for port in (0, 1023, 5353, 5540, 65536):
            with self.assertRaises(ValueError):
                verify(LOG.replace("5550", str(port)), **dict(EXPECTED, port=port))

    def test_transcript_integrity(self):
        for before, after in (
            ("ot dns", "open-br> ot dns"), ("servicehost", "service"), (INSTANCE, INSTANCE.lower()),
            (" 53", " 5353"), (" 53", ""), ("fd00:1::2", "fd00:1::7"), (SERVICE, "_matter._udp.local."),
            ("for " + INSTANCE, "for wrong"), ("for service " + SERVICE, "for service _matter._tcp.local."),
            (HOST, "02ABCDEF1235.default.service.arpa."), ("5550", "5540"), ("Priority:0", "Priority:1"),
            ("Weight:0", "Weight:1"), ("fd00:2:0:0:0:0:0:3", "fd00:2::4"),
            ("TXT:[]", "TXT:[00]"), ("TXT:[]", "TXT:[...]"), ("TXT:[]", "TXT:[T=31]"),
            ("TTL:10", "TTL:11"), ("TTL:8", "TTL:0"), ("TTL:1\r", "TTL:11\r"),
            ("Done", "Error 28: ResponseTimeout"), ("Done", "Done\nDone"),
        ):
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                verify(LOG.replace(before, after, 1), **EXPECTED)
        for text in ("", LOG + LOG, LOG + "extra", None):
            with self.assertRaises(ValueError):
                verify(text, **EXPECTED)
        for line in LOG.splitlines():
            if line:
                with self.assertRaises(ValueError):
                    verify(LOG.replace(line, "", 1), **EXPECTED)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "private-marker.log"
            expected = Path(tmp) / "private-marker.json"
            cmd = [sys.executable, "-B", str(TOOLS / "matter_dns.py"), str(transcript), str(expected)]
            good = json.dumps(EXPECTED)
            for data, log, args, status in (
                (good, LOG, cmd, 0), (good, LOG + "private-marker", cmd, 2),
                (good, LOG, cmd + ["private-marker"], 2), (good, LOG, cmd[:-1], 2),
                ("{", LOG, cmd, 2), ("null", LOG, cmd, 2), ("[]", LOG, cmd, 2),
                ('{"port":5550,' + good[1:], LOG, cmd, 2),
                ('{"extra":"private-marker",' + good[1:], LOG, cmd, 2),
                (good.replace('"port"', '"private-marker"'), LOG, cmd, 2),
                (good, LOG, cmd[:-1] + [str(expected) + ".missing"], 2),
            ):
                transcript.write_text(log)
                expected.write_text(data)
                proc = subprocess.run(args, text=True, capture_output=True)
                self.assertEqual(proc.returncode, status)
                for value in ("private-marker", "Traceback", HOST, *EXPECTED.values()):
                    self.assertNotIn(str(value).lower(), (proc.stdout + proc.stderr).lower())


if __name__ == "__main__":
    unittest.main()
