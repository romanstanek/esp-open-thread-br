"""Synthetic paired Darwin tables and Ethernet frames for silent publisher loss."""
from io import BytesIO
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from runpy import run_path
import unittest
import json
import tempfile
import subprocess
import sys

from route_expiry_packets import PREFIX, OTHER_PREFIX, build_pcap, ra_frame, rio_option, sllao_option

wire = run_path(str(Path(__file__).with_name("leader_trial.py")))
from renumber_cut import analyze

OLD, NEW = PREFIX, OTHER_PREFIX
PEERS = dict(old_peer=OLD[23], new_peer=NEW[42])
A, B = wire["A"], wire["B"]
MACS = [m.hex(":") for m in (A, B)]
RA, RB = map(IPv6Address, ("fe80::a", "fe80::b"))
S = 10**9
BASE = 1_700_000_000
EVENTS = "".join(f"{BASE + offset} {label}\n" for offset, label in (
    (1, "baseline"), (10, "cut-begin"), (11, "cut-end"), (320, "new-preferred"), (1809, "final-check")))


def advertisement(mac, *routes, source=None, **kwargs):
    source = source or (RA if mac == A else RB)
    options = [sllao_option(mac)] + [rio_option(prefix, lifetime) for prefix, lifetime in routes]
    return ra_frame(source, options, src_mac=mac, **kwargs)


def specific(peer, length=128, life=60, mac=B, **kwargs):
    route = IPv6Network((peer, length), strict=False)
    return ra_frame(RA if mac == A else RB, [rio_option(route, life, length=3)], src_mac=mac, **kwargs)


def trial():
    # One half second or quarter second offset keeps events strictly
    # between table polls. The second zero must not extend B's deadline.
    return {
        "before": (-S, wire["echo"](0, gateway=A)),
        "a": (2*S + S//4, advertisement(A, (OLD, 1800))),
        "b": (3*S + S//2, advertisement(B, (OLD, 1800))),
        "new": (314*S + S//2, advertisement(B, (NEW, 1800), (OLD, 301))),
        "zero": (615*S + S//2, advertisement(B, (NEW, 1800), (OLD, 0))),
        "repeat": (620*S, advertisement(B, (OLD, 0), (NEW, 1800))),
        "refresh": (1828*S, advertisement(B, (NEW, 1800))),
        "after": (1831*S, wire["echo"](1831, True, gateway=B)),
    }


def samples(prefix, end=1830):
    def gateways(i):
        if prefix == OLD:
            return [str(RA)] if i <= 1802 else []
        return [str(RB)] if i >= 315 else []

    return [dict(at=BASE + i, sample=i, interface="en0", interface_index=7,
                 prefix=str(prefix), gateways=gateways(i)) for i in range(end + 1)]


def check(frames=None, *, old=None, new=None, events=EVENTS, macs=MACS, routers=(RA, RB), **kwargs):
    records = [(BASE + t//S, t % S, raw) for t, raw in sorted((trial() if frames is None else frames).values())]
    return analyze(BytesIO(build_pcap(records, nano=True)), samples(OLD) if old is None else old,
                   samples(NEW) if new is None else new, events, macs, routers, **kwargs)


class Cut(unittest.TestCase):
    def test_peer_override(self):
        self.assertFalse(check()["peer_routes_checked"])
        for peer in PEERS.values():
            for length in (65, 111, 128):
                records = dict(trial(), override=(1804*S, specific(peer, length)))
                with self.subTest(length=length, peer=peer), self.assertRaisesRegex(ValueError, "more-specific"):
                    check(records, **PEERS)
        for frame in (specific(OLD[24]), specific(NEW[41]), specific(OLD[23], life=0)):
            self.assertTrue(check(dict(trial(), other=(1804*S, frame)), **PEERS)["peer_routes_checked"])
        for peer in (None, NEW[23], IPv6Address("ff02::1"), IPv6Address(str(OLD[23]) + "%en0")):
            with self.assertRaises(ValueError):
                check(old_peer=peer, new_peer=NEW[42])

    def test_directed_peer_override(self):
        host = bytes.fromhex("020000000099")
        packet = specific(OLD[23], dst="fe80::99", dst_mac=host)
        frames = dict(trial(), directed=(1804*S, packet))
        with self.assertRaisesRegex(ValueError, "more-specific"):
            check(frames, host_mac=host.hex(":"), **PEERS)
        with self.assertRaisesRegex(ValueError, "ambiguous peer RIO"):
            check(frames, **PEERS)
        check(frames, host_mac="02:00:00:00:00:98", **PEERS)
        # A misdirected zero must not clear a live pre-baseline RIO.
        frames = dict(trial(), pre=(-3*S, specific(OLD[23], life=4)),
                      zero=(-2*S, specific(OLD[23], life=0, dst_mac=host)))
        with self.assertRaisesRegex(ValueError, "ambiguous peer RIO"):
            check(frames, host_mac=host.hex(":"), **PEERS)
        for life in (0, 1):
            packet = specific(OLD[23], life=life, dst="fe80::1", dst_mac=host)
            with self.assertRaisesRegex(ValueError, "more-specific"):
                check(dict(frames, zero=(-2*S, packet)), host_mac=host.hex(":"), **PEERS)

    def test_preexisting_override(self):
        records = dict(trial(), pre=(-3*S, specific(OLD[23], life=4)))
        with self.assertRaisesRegex(ValueError, "more-specific"):
            check(records, **PEERS)
        for other in (specific(OLD[23], life=0, mac=A), specific(OLD[23], 112, life=0)):
            with self.assertRaisesRegex(ValueError, "more-specific"):
                check(dict(records, zero_pre=(-2*S, other)), **PEERS)
        check(dict(records, zero_pre=(-2*S, specific(OLD[23], life=0))), **PEERS)
        check(dict(records, pre=(-3*S, specific(OLD[23], life=3))), **PEERS)

    def test_cli_and_delayed_zero(self):
        # B's preceding positive expires at 604.5 s. A subsequent zero
        # must not extend it to 615.5 s.
        frames = trial()
        frames["new"] = frames["new"][0], advertisement(B, (OLD, 290), (NEW, 1800))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tap, old, new, events = [root / name for name in ("lan.pcap", "old", "new", "events")]
            tap.write_bytes(build_pcap([(BASE + t//S, t % S, raw)
                                       for t, raw in sorted(frames.values())], nano=True))
            events.write_text(EVENTS)
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / "tools/renumber_cut.py"),
                       tap, old, new, events, "--macs", *MACS, "--routers", str(RA), str(RB),
                       "--host-mac", wire["LOCAL"].hex(":")]
            new.write_text("".join(json.dumps(row) + "\n" for row in samples(NEW)))
            rows = samples(OLD)
            old.write_text("".join(json.dumps(row) + "\n" for row in rows))
            original = tap.read_bytes()
            tap.write_bytes(original + build_pcap([(BASE+1832, 0, specific(OLD[23]))], nano=True)[24:])
            for options, expected in (([], 0), (["--old-peer", str(OLD[23])], 2),
                                      (["--old-peer", str(OLD[23]), "--new-peer", str(NEW[42])], 2)):
                run = subprocess.run(command + options, capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, expected)
                self.assertNotIn(str(OLD[23]), run.stdout + run.stderr)
                if not expected:
                    self.assertFalse(json.loads(run.stdout)["peer_routes_checked"])
            tap.write_bytes(original)
            for code in (0, 1, 2):
                if code == 1:
                    rows[608]["gateways"] = [str(RB)]
                elif code == 2:
                    del rows[608]
                old.write_text("".join(json.dumps(row) + "\n" for row in rows))
                run = subprocess.run(command, capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, code)
                self.assertNotIn(str(RA), run.stdout + run.stderr)
                if code == 2:
                    self.assertFalse(run.stdout)
                else:
                    result = json.loads(run.stdout)
                    self.assertEqual(result["b_deadline_ns"], 594*S + S//2)
                    self.assertEqual(result["stale"], bool(code))

    def test_ra_identity(self):
        for bad in (ra_frame(RA, [sllao_option(B), rio_option(OLD, 1800)], src_mac=A),
                    advertisement(A, (OLD, 1800), dst_mac=B),
                    advertisement(A, (OLD, 1800), dst="fe80::c", dst_mac=B)):
            with self.assertRaises(ValueError):
                check(dict(trial(), a=(2*S, bad)))

    def test_independent_deadlines(self):
        for repeated in (False, True):
            frames = trial()
            if not repeated:
                del frames["repeat"]
            result = check(frames)
            self.assertIs(result["stale"], False)
            self.assertEqual(result["a_deadline_ns"], 1792*S + S//4)
            self.assertEqual(result["b_withdrawal_ns"], 605*S + S//2)
            self.assertEqual(result["a_remaining_at_b_zero_ns"], 1186*S + 3*S//4)
            self.assertEqual(result["new_appearance_ns"], [304*S, 305*S])
            self.assertEqual(result["old_disappearance_ns"], [1792*S, 1793*S])
        frames = trial()
        frames["a_refresh"] = 7*S, advertisement(A, (OLD, 1800))
        self.assertEqual(check(frames)["a_deadline_ns"], 1797*S)

    def test_b_withdrawal_controls_end_of_observation(self):
        # A's timer expires early. B's later first zero now determines
        # how long both recorders must stay active.
        frames = trial()
        frames["a"] = 2*S + S//4, advertisement(A, (OLD, 300))
        frames["refresh"] = 625*S + 3*S//4, advertisement(B, (NEW, 1800))
        frames["after"] = 628*S, wire["echo"](628, True, gateway=B)
        events = EVENTS.replace(str(BASE+1809), str(BASE+623))
        old = samples(OLD, 626)
        for i in range(300, len(old)):
            old[i]["gateways"] = [str(RB)] if i <= 615 else []
        result = check(frames, old=old, new=samples(NEW, 626), events=events)
        self.assertIs(result["stale"], False)
        with self.assertRaises(ValueError):
            check(frames, old=old[:-1], new=samples(NEW, 625), events=events)
        del frames["after"], frames["refresh"]
        with self.assertRaises(ValueError):
            check(frames, old=old, new=samples(NEW, 626), events=events)

    def test_stale_selection(self):
        for gateway, at in ((RA, 1805), (RB, 618)):
            for extra in (0, 1):
                old = samples(OLD)
                if gateway == RA:
                    for i in range(1803, at + extra + 1):
                        old[i]["gateways"] = [str(RA)]
                else:
                    old[at + extra]["gateways"] = [str(RB)]
                with self.subTest(gateway=gateway, extra=extra):
                    self.assertIs(check(old=old)["stale"], bool(extra))

    def test_required_observations(self):
        for key in ("a", "b", "new", "zero", "after"):
            frames = trial()
            del frames[key]
            if key == "zero":
                del frames["repeat"]
            if key == "after":
                del frames["refresh"]
            with self.subTest(key=key), self.assertRaises(ValueError):
                check(frames)
        for label in ("baseline", "cut-begin", "cut-end", "new-preferred", "final-check"):
            lines = [s for s in EVENTS.splitlines(True) if label not in s]
            with self.subTest(label=label), self.assertRaises(ValueError):
                check(events="".join(lines))
        for events in (EVENTS + EVENTS, EVENTS.replace(str(BASE+11), str(BASE+9)),
                       EVENTS.replace(str(BASE+1809), str(BASE+1700))):
            with self.assertRaises(ValueError):
                check(events=events)

    def test_timing(self):
        for key, stamp in (("a", 0), ("a", 10*S), ("b", 9*S + S//2),
                           ("new", 11*S + S//2), ("new", 315*S), ("zero", 300*S)):
            frames = trial()
            frames[key] = stamp, frames[key][1]
            with self.subTest(key=key, stamp=stamp), self.assertRaises(ValueError):
                check(frames)
        for key, mac in (("a", A), ("b", B)):
            for lifetime in (0, 8, 0xffffffff):
                frames = trial()
                frames[key] = frames[key][0], advertisement(mac, (OLD, lifetime))
                with self.subTest(key=key, lifetime=lifetime), self.assertRaises(ValueError):
                    check(frames)

    def test_cut_silence_and_identity(self):
        for raw in (advertisement(A), advertisement(A, (NEW, 1800)),
                    advertisement(A, (OLD, 0)), wire["echo"](50, True, gateway=A)):
            with self.subTest(frame=raw), self.assertRaises(ValueError):
                check(dict(trial(), extra=(50*S, raw)))
        for stamp, raw in (
            (10*S + S//2, advertisement(A, (OLD, 0))),
            (12*S, advertisement(A, (OLD, 1800))),
            (1832*S, wire["echo"](1832, True, gateway=A)),
            (1832*S, advertisement(B, (OLD, 1800))),
            (1832*S, advertisement(B, (NEW, 0))),
            (630*S, advertisement(B, (OLD, 1800))),
            (315*S, advertisement(B, (NEW, 0))),
            (310*S, advertisement(B, (NEW, 5), (NEW, 1800))),
        ):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                check(dict(trial(), extra=(stamp, raw)))
        for key, raw in (
            ("a", advertisement(A, (OLD, 1800), source=RB)),
            ("b", advertisement(A, (OLD, 1800), source=RB)),
            ("new", advertisement(B, (NEW, 1800), bad_checksum=True)),
            ("zero", advertisement(B, (OLD, 0), vlans=((0x8100, 21),))),
        ):
            frames = trial()
            frames[key] = frames[key][0], raw
            with self.subTest(key=key), self.assertRaises(ValueError):
                check(frames)
        for kwargs in (dict(macs=MACS[::-1]), dict(macs=MACS[:1]*2), dict(routers=(RB, RA)),
                       dict(routers=(RA, RA)), dict(routers=(RA, IPv6Address("fe80::b%en0")))):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                check(**kwargs)

    def test_incomplete_window_or_interrupted_transition(self):
        with self.assertRaises(ValueError):
            check(old=samples(OLD, 1812), new=samples(NEW, 1812))
        for prefix, i, hops in ((NEW, 450, []), (NEW, 315, [str(RA)]),
                                (OLD, 100, []), (OLD, 1820, [str(RA)])):
            old, new = samples(OLD), samples(NEW)
            (old if prefix == OLD else new)[i]["gateways"] = hops
            with self.subTest(prefix=prefix, i=i), self.assertRaises(ValueError):
                check(old=old, new=new)
        old, new = samples(OLD), samples(NEW)
        del old[500], new[500]
        with self.assertRaises(ValueError):
            check(old=old, new=new)


if __name__ == "__main__":
    unittest.main()
