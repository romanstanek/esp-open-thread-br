"""Offline OpenThread DNS CLI evidence for a LAN rename and withdrawal."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from reverse_thread import verify, verify_lifecycle, verify_update
from mdns_wire import AAAA, PTR, SRV, TXT
from test_mdns_pcap import ARP, SRC, GROUP, frame, header, record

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


SECOND = 10**9
LOCAL = b"\x09_obrbench\x04_udp\x05local\0"
INSTANCE = b"\x0ddesk-" + TOKEN.encode() + LOCAL
TARGET = b"\x0cobr-" + TOKEN.encode() + b"\x05local\0"


def rr(kind, value, ttl=120, flush=True, *, instance=INSTANCE):
    name = {PTR: LOCAL, SRV: instance, AAAA: TARGET, TXT: instance}[kind]
    cls = 0x8001 if flush and kind != PTR else 1
    return name + pack("!HHIH", kind, cls, ttl, len(value)) + value


VALUES = {PTR: INSTANCE, SRV: pack("!3H", 0, 0, 12345) + TARGET,
          AAAA: PUBLISHER.packed, TXT: b"\x03v=1"}
INITIAL = tuple(rr(kind, value) for kind, value in VALUES.items())
CHANGE = rr(TXT, b"\x03v=3")


def packet(ns, *answers, src=SRC, dst=GROUP, flags=0x8400):
    dns = pack("!6H", 0, flags, 0, len(answers), 0, 0) + b"".join(answers)
    sec, frac = divmod(ns, SECOND)
    return record(frame(dns, src, dst), frac, sec)


START = header(nano=True) + packet(SECOND, *INITIAL)
UPDATE = packet(3 * SECOND, CHANGE)


class UpdateWire(unittest.TestCase):
    def check(self, data):
        verify_update(BytesIO(data), SRC, TOKEN, PUBLISHER)

    def test_txt_only_replacement(self):
        self.check(START + UPDATE)
        self.check(START + packet(121 * SECOND - 1, CHANGE))
        self.check(START + packet(100 * SECOND, *INITIAL) + packet(121 * SECOND, CHANGE))

    def test_expiry_precedes_refresh_even_in_same_packet(self):
        # Each RR must still be live immediately before the replacement.
        for expiring in VALUES:
            initial = [rr(kind, value, 2 if kind == expiring else 120)
                       for kind, value in VALUES.items()]
            with self.subTest(expiring=expiring), self.assertRaises(ValueError):
                self.check(header(nano=True) + packet(SECOND, *initial)
                           + packet(3 * SECOND, *INITIAL[:3], CHANGE))

    def test_missing_or_invalid_publication(self):
        for label, data in {
            "missing AAAA": header(nano=True) + packet(SECOND, *INITIAL[:2], INITIAL[3]) + UPDATE,
            "same instant": START + packet(SECOND, CHANGE),
            "conflicting TXT": START + packet(3 * SECOND, INITIAL[3], CHANGE),
            "known answer": START + packet(3 * SECOND, CHANGE, flags=0),
            "unicast only": START + packet(3 * SECOND, CHANGE, dst=IPv6Address("fe80::45")),
            "no cache flush": START + packet(3 * SECOND, rr(TXT, b"\x03v=3", flush=False)),
            "wrong publisher": START + packet(3 * SECOND, CHANGE, src=IPv6Address("fe80::45")),
            "withdrawal": START + packet(2 * SECOND, rr(PTR, INSTANCE, 0)) + UPDATE,
            "port": START + packet(3 * SECOND, CHANGE, rr(SRV, pack("!3H", 0, 0, 12346) + TARGET)),
            "address": START + packet(3 * SECOND, CHANGE, rr(AAAA, SERVER.packed)),
            "stale": START + UPDATE + packet(4 * SECOND, INITIAL[3]),
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.check(data)

    def test_cli_requires_both_sources_of_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "private-marker.log"
            capture = log.with_suffix(".pcap")
            cmd = [sys.executable, str(TOOLS / "reverse_thread.py"), str(log),
                   TOKEN, str(SERVER), str(PUBLISHER), "--update-wire", str(capture), str(SRC)]
            for text, data, options, status in (
                    (UPDATE_RUN, START + UPDATE, ["--update"], 0),
                    (UPDATE_RUN, START, ["--update"], 2),
                    (RUN, START + UPDATE, ["--update"], 2),
                    (RUN, START + UPDATE, [], 2)):
                log.write_text(text)
                capture.write_bytes(data)
                proc = subprocess.run(cmd + options, capture_output=True, text=True)
                self.assertEqual(proc.returncode, status, proc.stderr)
                for marker in ("private-marker", "Traceback", TOKEN, str(SRC), str(PUBLISHER)):
                    self.assertNotIn(marker.lower(), (proc.stdout + proc.stderr).lower())


PROXY = IPv6Address("fe80::456")
LAMP_NAME = b"\x0dlamp-" + TOKEN.encode() + LOCAL
LAMP_VALUES = {PTR: LAMP_NAME, SRV: pack("!3H", 0, 0, 12346) + TARGET,
               TXT: b"\x03v=2", AAAA: PUBLISHER.packed}
LAMP_RRS = tuple(rr(k, v, instance=LAMP_NAME) for k, v in LAMP_VALUES.items())
DESK_BYE = tuple(rr(k, v, 0) for k, v in ((PTR, INSTANCE), (SRV, VALUES[SRV]), (TXT, b"\x03v=3")))
LAMP_BYE = tuple(rr(k, v, 0, instance=LAMP_NAME) for k, v in LAMP_VALUES.items())
MARKERS = {name: sec * SECOND for name, sec in
           zip("desk update updated rename lamp remove empty done".split(), (2, 4, 6, 8, 130, 138, 246, 253))}


def question(sec=247, *, src=PROXY, name=LOCAL, kind=PTR, shared_mac=False, known=b"", cls=1):
    dns = pack("!6H", 0, 0, 1, bool(known), 0, 0) + name + pack("!HH", kind, cls) + known
    data = frame(dns, src)
    if not shared_mac:
        data = data[:6] + bytes.fromhex("020000000002") + data[12:]
    return record(data, sec=sec)


def lifecycle(**changes):
    # Refresh lamp while it is still live, then browse after all desk
    # records have expired. The last lamp refresh expires at second 245.
    parts = dict(start=START, change=packet(5 * SECOND, CHANGE), rename=packet(9 * SECOND, *DESK_BYE),
                 lamp=packet(10 * SECOND, *LAMP_RRS), refresh=packet(125 * SECOND, *LAMP_RRS),
                 remove=packet(139 * SECOND, *LAMP_BYE), probe=question(), end=record(ARP, sec=254))
    parts.update(changes)
    return b"".join(parts.values())


class LifecycleWire(unittest.TestCase):
    def test_lifecycle_cli(self):
        from runpy import run_path
        row = run_path(str(Path(__file__).with_name("reverse_proxy.py")))["row"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cap, marks, status, transcript = (root / p for p in ("lan", "markers", "status", "thread"))
            cap.write_bytes(lifecycle())
            marks.write_text("".join(f"{k} {v}\n" for k, v in MARKERS.items()))
            transcript.write_text(UPDATE_RUN)
            command = [sys.executable, TOOLS / "reverse_thread.py", "--update", "--lifecycle",
                       cap, str(SRC), str(PROXY), marks, status, transcript, TOKEN, str(SERVER), str(PUBLISHER)]
            for socket in (1, 0):
                status.write_text(row(MARKERS["empty"] - SECOND) +
                                  row(MARKERS["done"] + SECOND, tx=12, socket=socket))
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0 if socket else 2, result.stderr)
                self.assertEqual("post-TTL proxy query" in result.stdout, bool(socket))

    def check(self, data, markers=MARKERS):
        verify_lifecycle(BytesIO(data), SRC, PROXY, TOKEN, PUBLISHER, markers)

    def test_full_replay(self):
        self.check(lifecycle())
        self.check(lifecycle(), dict(MARKERS, empty=245 * SECOND + 1))
        self.check(lifecycle(probe=question(cls=0x8001)))

    def test_no_same_instant_repair_of_expired_desk(self):
        start = header(nano=True) + packet(SECOND, rr(PTR, INSTANCE, 4), *INITIAL[1:])
        self.check(lifecycle(start=start, change=packet(5 * SECOND - 1, INITIAL[0]) + packet(5 * SECOND, CHANGE)))
        for change in (packet(5 * SECOND, INITIAL[0], CHANGE),
                       packet(5 * SECOND, INITIAL[0]) + packet(5 * SECOND, CHANGE)):
            with self.assertRaises(ValueError):
                self.check(lifecycle(start=start, change=change))

    def test_each_goodbye_required(self):
        for phase, sec, records in (("rename", 9, DESK_BYE), ("remove", 139, LAMP_BYE)):
            for index in range(len(records)):
                partial = records[:index] + records[index+1:]
                with self.subTest(phase=phase, index=index), self.assertRaises(ValueError):
                    self.check(lifecycle(**{phase: packet(sec * SECOND, *partial)}))
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                self.check(lifecycle(**{phase: packet(sec * SECOND, *records, dst=PROXY)}))

    def test_markers_bound_publications_and_expiry(self):
        for key, sec in (("desk", 1), ("update", 5), ("updated", 5), ("rename", 9),
                         ("lamp", 9), ("lamp", 124), ("remove", 139), ("empty", 245), ("done", 247)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(lifecycle(), {**MARKERS, key: sec * SECOND})
        for markers in ({k: v for k, v in MARKERS.items() if k != "updated"},
                        dict(MARKERS, updated=MARKERS["update"]), dict(MARKERS, remove=127 * SECOND)):
            with self.subTest(markers=markers), self.assertRaises(ValueError):
                self.check(lifecycle(), markers)

    def test_conflict_or_stale_records(self):
        for label, change in {
            "expired lamp at browse": dict(refresh=b""),
            "missing update": dict(change=b""),
            "stale desk": dict(refresh=packet(125 * SECOND, *LAMP_RRS, *INITIAL)),
            "wrong lamp port": dict(lamp=packet(10 * SECOND, *LAMP_RRS,
                                                rr(SRV, VALUES[SRV], instance=LAMP_NAME))),
            "competing source": dict(refresh=packet(125 * SECOND, *LAMP_RRS, src=IPv6Address("fe80::789"))),
            "long TTL before refresh": dict(lamp=packet(10 * SECOND, *LAMP_RRS[:3],
                                                       rr(AAAA, PUBLISHER.packed, 300))),
            "positive after removal": dict(end=packet(254 * SECOND, *LAMP_RRS)),
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.check(lifecycle(**change))

    def test_empty_answer_needs_a_live_proxy(self):
        for label, probe in {
            "silent": b"", "too early": question(245), "too late": question(254),
            "other browser": question(src=IPv6Address("fe80::789")),
            "cached answer": question(known=LAMP_RRS[0]),
            "shared MAC": question(shared_mac=True), "different type": question(kind=SRV),
            "different name": question(name=b"\x05_demo\x04_udp\x05local\0"),
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.check(lifecycle(probe=probe))
        with self.assertRaises(ValueError):
            self.check(lifecycle(end=b""))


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

    def test_browse_without_additional_aaaa(self):
        live = f"HostAddress:{PUBLISHER} TTL:21"
        missing = "HostAddress:0:0:0:0:0:0:0:0 TTL:0"
        inline = positive("desk", 1, True) + LAMP + EMPTY
        partial = inline.replace(live, missing, 1)
        self.assertEqual(self.check(partial), self.check(RUN))
        for invalid in ("HostAddress::: TTL:0", missing.replace("TTL:0", "TTL:1"), live.replace("TTL:21", "TTL:0"),
                        "HostAddress:fd11::3 TTL:21", ""):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.check(partial.replace(missing, invalid))
        # The following explicit resolution and all SRV/TXT checks remain mandatory.
        for old, new in ((live, missing), ("TTL:11", "TTL:0"), ("v=31", "v=33"),
                         ("TXT:[v=31] TTL:31", "TXT:[] TTL:0")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.check(partial.replace(old, new, 1))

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
