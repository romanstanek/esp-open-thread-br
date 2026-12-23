"""Offline OpenThread DNS CLI evidence for a LAN rename and withdrawal."""
from ipaddress import IPv6Address
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from reverse_thread import verify

TOKEN = "09ab12ef"
SERVER = IPv6Address("fd00:1::2")
PUBLISHER = IPv6Address("fd00:2::3")
SERVICE = "_obrbench._udp.default.service.arpa."
HOST = f"obr-{TOKEN}.default.service.arpa."
BROWSE = f"ot dns browse {SERVICE} {SERVER} 53\r\nDNS browse response for {SERVICE}\r\n"
EMPTY = BROWSE + "Done\r\n"


def positive(label, number, inline=False):
    instance = f"{label}-{TOKEN}"
    port = 12345 if label == "desk" else 12346
    records = [f"Port:{port}, Priority:0, Weight:0, TTL:{10+number}",
               f"Host:{HOST}", f"HostAddress:{PUBLISHER} TTL:{20+number}",
               f"TXT:[v=3{number}] TTL:{30+number}"]
    browse = [instance]
    if inline:
        browse.extend("    " + line for line in records)
    return BROWSE + "\r\n".join([*browse, "", "Done",
        f"ot dns servicehost {instance} {SERVICE} {SERVER} 53",
        f"DNS service resolution response for {instance} for service {SERVICE}",
        *records, "", "Done", ""])


DESK = positive("desk", 1)
UPDATED = positive("desk", 3)
LAMP = positive("lamp", 2)
RUN = DESK + LAMP + EMPTY
UPDATE_RUN = DESK + UPDATED + LAMP + EMPTY


class ReverseThread(unittest.TestCase):
    def check(self, text):
        return verify(text, TOKEN, SERVER, PUBLISHER)

    def test_exact_cli(self):
        expected = [dict(srv=11, aaaa=21, txt=31), dict(srv=12, aaaa=22, txt=32)]
        self.assertEqual(self.check(RUN), expected)
        inline = positive("desk", 1, True) + positive("lamp", 2, True) + EMPTY
        self.assertEqual(self.check(inline), expected)
        self.assertEqual(verify(RUN.replace("\r\n", "\n"), TOKEN, str(SERVER), str(PUBLISHER)), expected)
        self.assertEqual(self.check(RUN.replace("TTL:11", "TTL:4294967295"))[0]["srv"], 4294967295)

    def test_update_keeps_desk_identity(self):
        def check(text):
            return verify(text, TOKEN, SERVER, PUBLISHER, update=True)

        expected = [dict(srv=11, aaaa=21, txt=31), dict(srv=13, aaaa=23, txt=33),
                    dict(srv=12, aaaa=22, txt=32)]
        inline = positive("desk", 3, True)
        self.assertEqual(check(UPDATE_RUN), expected)
        self.assertEqual(check(DESK + inline + LAMP + EMPTY), expected)
        with self.assertRaises(ValueError):
            self.check(UPDATE_RUN)
        browse, resolution = UPDATED.split("ot dns servicehost")
        for middle in ("", DESK, LAMP, UPDATED * 2, browse, "ot dns servicehost" + resolution,
                       inline.replace("v=33", "v=31", 1), UPDATED.replace("v=33", "v=31"),
                       UPDATED.replace("12345", "12346"), UPDATED.replace(HOST, "other." + HOST),
                       UPDATED.replace(TOKEN, "01234567"), UPDATED.replace(str(PUBLISHER), "fd11::3"),
                       UPDATED.replace(str(SERVER), "fd11::2"), UPDATED.replace("TTL:33", "TTL:0")):
            with self.subTest(middle=middle), self.assertRaises(ValueError):
                check(DESK + middle + LAMP + EMPTY)
        for text in (UPDATED + DESK + LAMP + EMPTY, DESK + LAMP + UPDATED + EMPTY,
                     DESK + UPDATED + LAMP, DESK + UPDATED + EMPTY):
            with self.subTest(text=text), self.assertRaises(ValueError):
                check(text)

    def test_withdrawal_requires_empty_success(self):
        for final in ("", "Done\r\n", BROWSE, DESK, LAMP, EMPTY + EMPTY, EMPTY + "unexpected",
                      BROWSE + "Error 28: ResponseTimeout\r\n", BROWSE + "Error 23: NotFound\r\n",
                      BROWSE + f"lamp-{TOKEN}\r\nDone\r\n", BROWSE + f"Host:{HOST}\r\nDone\r\n"):
            with self.subTest(final=final), self.assertRaises(ValueError):
                self.check(DESK + LAMP + final)

    def test_queries_in_order_and_no_stale_results(self):
        stale = f"desk-{TOKEN}\r\n"
        for text in (LAMP + EMPTY, DESK + EMPTY, LAMP + DESK + EMPTY, DESK + DESK + EMPTY,
                     DESK + LAMP + LAMP + EMPTY, DESK + EMPTY + LAMP,
                     DESK + LAMP.replace(BROWSE, BROWSE + stale) + EMPTY,
                     DESK + LAMP.replace("lamp-", "desk-", 1) + EMPTY,
                     DESK + LAMP.replace("v=32", "v=31") + EMPTY,
                     DESK + LAMP.replace("12346", "12345") + EMPTY,
                     DESK + LAMP.split("ot dns servicehost")[0] + EMPTY,
                     positive("desk", 1, True).replace("TTL:11", "TTL:0", 1) + LAMP + EMPTY,
                     positive("desk", 1, True).replace("v=31", "v=32", 1) + LAMP + EMPTY):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.check(text)

    def test_record_and_command_validation(self):
        for before, after in ((" 53", " 5353"), (SERVICE, "_demo._udp.default.service.arpa."),
                              ("servicehost", "service"), ("ot dns", "dns"),
                              ("DNS browse response", "DNS service resolution response"),
                              (str(SERVER), "fd11::2"), (str(PUBLISHER), "fd11::3"),
                              (HOST, "stale.default.service.arpa."), ("Priority:0", "Priority:1"),
                              ("Weight:0", "Weight:1"), ("v=31", "v=1"), ("v=31", "v=31, extra=32"),
                              ("TTL:11", "TTL:0"), ("TTL:21", "TTL:4294967296"), ("TTL:31", "TTL:-1"),
                              ("Done", "Error 28: ResponseTimeout"), ("Done", "Done\r\nDone"),
                              ("TXT:[v=31] TTL:31\r\n", ""), ("HostAddress:", "HostAddress:fe80::1%")):
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                self.check(RUN.replace(before, after, 1))

    def test_run_identity(self):
        for token in ("", TOKEN.upper(), TOKEN[:-1], TOKEN + "0", "01234.*?", "09ab12fg"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                verify(RUN.replace(TOKEN, token), token, SERVER, PUBLISHER)
        for address in ("fe80::1", "ff02::1", "fd00:2::3%en0", str(SERVER)):
            with self.subTest(address=address), self.assertRaises(ValueError):
                verify(RUN.replace(str(PUBLISHER), address), TOKEN, SERVER, address)
        with self.assertRaises(ValueError):
            verify(RUN, "01234567", SERVER, PUBLISHER)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-marker.log"
            cmd = [sys.executable, str(TOOLS / "reverse_thread.py"), str(path),
                   TOKEN, str(SERVER), str(PUBLISHER)]
            for data, args, passed in ((RUN, cmd, True), (DESK + LAMP, cmd, False),
                                       (UPDATE_RUN, cmd + ["--update"], True),
                                       (RUN, cmd + ["--update"], False),
                                       (UPDATE_RUN, cmd, False),
                                       (RUN + "private-marker", cmd, False),
                                       (RUN.replace(HOST, "private-marker"), cmd, False),
                                       (RUN, cmd[:-1] + ["private-marker"], False),
                                       (RUN, cmd + ["private-marker"], False),
                                       (RUN, cmd[:2] + [str(path) + ".missing"] + cmd[3:], False)):
                path.write_text(data)
                proc = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(proc.returncode == 0, passed)
                output = proc.stdout + proc.stderr
                self.assertTrue(output.strip())
                for marker in ("private-marker", "Traceback", TOKEN, str(SERVER), str(PUBLISHER)):
                    self.assertNotIn(marker.lower(), output.lower())


if __name__ == "__main__":
    unittest.main()
