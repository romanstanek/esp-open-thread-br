"""Synthetic disabled-proxy control and silent LAN publisher loss."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
from struct import pack
import unittest

fixture = run_path(str(Path(__file__).with_name("reverse_thread.py")))
from reverse_thread import SECOND, verify_lifecycle
from mdns_wire import PTR, SRV

packet, question, rr = (fixture[key] for key in ("packet", "question", "rr"))
SRC, PROXY, TOKEN, PUBLISHER = (fixture[key] for key in ("SRC", "PROXY", "TOKEN", "PUBLISHER"))
INITIAL, LAMP_RRS, DESK_BYE, LAMP_BYE = (fixture[key] for key in ("INITIAL", "LAMP_RRS", "DESK_BYE", "LAMP_BYE"))
MARKERS = {name: sec * SECOND for name, sec in zip(
    "disabled disabled_done desk update updated rename lamp isolate empty done".split(),
    (2, 12, 13, 16, 18, 20, 140, 148, 246, 253))}
OTHER = b"\x05_demo\x04_udp\x05local\0"


def capture(**changes):
    # The desk update expires at 137 and the last lamp refresh at 245.
    # The capture continues beyond the final browse without any goodbye
    # from the isolated publisher.
    parts = dict(start=fixture["START"], disabled=b"", enabled=question(14),
                 change=packet(17 * SECOND, fixture["CHANGE"]),
                 rename=packet(21 * SECOND, *DESK_BYE), lamp=packet(22 * SECOND, *LAMP_RRS),
                 refresh=packet(125 * SECOND, *LAMP_RRS), before=b"", after=b"",
                 final=question(), end=fixture["record"](fixture["ARP"], sec=254))
    parts.update(changes)
    return BytesIO(b"".join(parts.values()))


class SilentLoss(unittest.TestCase):
    def test_silent_cli(self):
        row = run_path(str(Path(__file__).with_name("reverse_proxy.py")))["row"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cap, marks, status, disabled, transcript = (root / name for name in
                                                       ("lan", "markers", "status", "off", "thread"))
            cap.write_bytes(capture().getvalue())
            marks.write_text("".join(f"{key} {value}\n" for key, value in MARKERS.items()))
            state = dict(open=0, socket=0, released=1, opened=1, tx=5, rx=4)
            disabled.write_text(row(SECOND, **state) + row(MARKERS["disabled_done"] + 1, **state))
            command = [sys.executable, fixture["TOOLS"] / "reverse_thread.py", "--update",
                       "--lifecycle", cap, str(SRC), str(PROXY), marks, status, "--silent", disabled,
                       transcript, TOKEN, str(fixture["SERVER"]), str(PUBLISHER)]
            for error, changes in (("Error 23: NotFound", {}), ("Done", {}),
                                   ("Error 28: ResponseTimeout", {}), ("Error 23: NotFound", {"opened": 3}),
                                   ("Error 23: NotFound", {"rx": 4}), ("Error 23: NotFound", {"stops": 2})):
                transcript.write_text(fixture["BROWSE"] + error + "\n" + fixture["UPDATE_RUN"])
                status.write_text(row(147 * SECOND, **changes) + row(245 * SECOND, **changes) +
                                  row(254 * SECOND, tx=14, **changes))
                result = subprocess.run(command, capture_output=True, text=True)
                good = error == "Error 23: NotFound" and not changes
                with self.subTest(error=error, changes=changes):
                    self.assertEqual(result.returncode, 0 if good else 2, result.stderr)
                    self.assertEqual("silent expiry" in result.stdout, good)

    def check(self, markers=MARKERS, **changes):
        verify_lifecycle(capture(**changes), SRC, PROXY, TOKEN, PUBLISHER, markers, silent=True)

    def test_silent_expiry(self):
        self.check()
        self.check(dict(MARKERS, empty=245 * SECOND + 1), enabled=question(14, cls=0x8001))
        self.check(after=question(150, name=OTHER))

    def test_disabled_control_needs_live_publication_at_both_markers(self):
        # Repair every missing or expired record before the first enabled
        # browse so the disabled control alone distinguishes these trials.
        header = fixture["header"](nano=True)
        repair = packet(12 * SECOND + 1, *INITIAL)
        for i, (kind, value) in enumerate(fixture["VALUES"].items()):
            missing = INITIAL[:i] + INITIAL[i+1:]
            expired = (*missing, rr(kind, value, ttl=11))
            for phase, start, restored in (("disabled", missing, packet(3 * SECOND, *INITIAL)),
                                            ("disabled_done", expired, repair)):
                with self.subTest(phase=phase, kind=kind), self.assertRaises(ValueError):
                    self.check(start=header + packet(SECOND, *start), disabled=restored)

    def test_disabled_proxy_must_send_no_mdns(self):
        # A unicast reply unrelated to this service also proves the
        # proxy was transmitting while it was supposed to be disabled.
        instance = b"\x04test" + OTHER
        response = (pack("!6H", 0, 0x8400, 0, 1, 0, 0) + OTHER
                    + pack("!HHIH", PTR, 1, 120, len(instance)) + instance)
        frame = fixture["frame"](response, PROXY, SRC)
        unicast = fixture["record"](bytes.fromhex("020000000001020000000002") + frame[12:], sec=8)
        for q in (question(5), question(6, kind=SRV), question(7, name=OTHER), unicast):
            with self.subTest(query=q), self.assertRaises(ValueError):
                self.check(disabled=q)

    def test_fresh_queries_in_both_windows(self):
        for field, sec, cached in (("enabled", 14, INITIAL[0]), ("final", 247, LAMP_RRS[0])):
            for invalid in (b"", question(sec, known=cached), question(sec, kind=SRV),
                            question(sec, name=OTHER), question(sec, src=SRC, shared_mac=True)):
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    self.check(**{field: invalid})
        with self.assertRaises(ValueError):
            self.check(enabled=question(16))
        with self.assertRaises(ValueError):
            self.check(final=question(246))

    def test_silent_windows_follow_sender_mac_across_addresses(self):
        alias = IPv6Address("fe80::abcd")
        publisher, proxy, unrelated = (bytes.fromhex(f"02000000000{i}") for i in (1, 2, 3))

        def probe(sec, mac, dst=fixture["GROUP"]):
            dns = pack("!6H", 0, 0, 1, 0, 0, 0) + OTHER + pack("!HH", PTR, 1)
            data = fixture["frame"](dns, alias, dst)
            dest = data[:6] if dst == fixture["GROUP"] else unrelated
            return fixture["record"](dest + mac + data[12:], sec=sec)

        for dst in (fixture["GROUP"], IPv6Address("fe80::cd")):
            with self.subTest(dst=dst):
                for sec in (2, 7, 12):
                    with self.assertRaisesRegex(ValueError, "proxy traffic"):
                        self.check(disabled=probe(sec, proxy, dst))
                for sec in (148, 150, 253):
                    with self.assertRaisesRegex(ValueError, "publisher still visible"):
                        self.check(final=question() + probe(sec, publisher, dst) if sec == 253
                                   else probe(sec, publisher, dst) + question())
                self.check(disabled=probe(7, unrelated, dst), after=probe(150, unrelated, dst))
                # Other link-local addresses on these interfaces outside the
                # respective quiet windows are legitimate.
                self.check(disabled=probe(7, publisher, dst), after=probe(150, proxy, dst))

    def test_isolation_cannot_be_replaced_by_withdrawal(self):
        with self.assertRaises(ValueError):
            self.check(after=question(150, src=SRC, name=OTHER, shared_mac=True))
        for i, bye in enumerate(LAMP_BYE):
            for field, sec in (("before", 147), ("after", 149)):
                with self.subTest(index=i, field=field), self.assertRaises(ValueError):
                    self.check(**{field: packet(sec * SECOND, bye)})
        # Short TTLs ensure that a post-isolation refresh would have
        # expired before the final browse even if it had been delivered.
        for kind, value in fixture["LAMP_VALUES"].items():
            live = rr(kind, value, ttl=1, instance=fixture["LAMP_NAME"])
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.check(after=packet(149 * SECOND, live))
        with self.assertRaises(ValueError):
            self.check(after=packet(149 * SECOND, *DESK_BYE))

    def test_rename_and_expiry_still_required(self):
        for i in range(len(DESK_BYE)):
            partial = DESK_BYE[:i] + DESK_BYE[i+1:]
            with self.subTest(index=i), self.assertRaises(ValueError):
                self.check(rename=packet(21 * SECOND, *partial))
        for phase, sec in (("lamp", 137), ("empty", 245)):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                self.check({**MARKERS, phase: sec * SECOND})
        for key in ("disabled", "disabled_done", "isolate"):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.check({k: t for k, t in MARKERS.items() if k != key})
        with self.assertRaises(ValueError):
            self.check(change=b"")
        with self.assertRaises(ValueError):
            self.check(end=b"")


if __name__ == "__main__":
    unittest.main()
