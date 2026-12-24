"""Synthetic Ethernet and route observations after power returns to A."""
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import tempfile
import unittest

cut = run_path(str(Path(__file__).with_name("renumber_cut.py")))
from renumber_return import analyze

A, B, RA, RB, MACS, OLD, NEW, BASE, S = (cut[k] for k in
    ("A", "B", "RA", "RB", "MACS", "OLD", "NEW", "BASE", "S"))
advertisement = cut["advertisement"]
echo = cut["wire"]["echo"]
HOST = cut["wire"]["LOCAL"].hex(":")


def marks(begin=10, end=11, final=32):
    return "".join(f"{BASE+t} {label}\n" for t, label in (
        (1, "baseline"), (begin, "power-begin"), (end, "power-end"), (final, "final-check")))


def frames():
    return {
        "before": (-S, echo(0, gateway=B)),
        "baseline": (3*S, advertisement(B, (NEW, 1800))),
        "a": (18*S + S//2, advertisement(A, (NEW, 1800))),
        "b": (21*S + S//2, advertisement(B, (NEW, 1800))),
        "after": (36*S, echo(36, True, gateway=B)),
    }


def capture(records):
    return cut["build_pcap"]([(BASE + t//S, t % S, raw)
                              for t, raw in sorted(records.values())], nano=True)


def tables():
    old, new = [cut["samples"](prefix, 35) for prefix in (OLD, NEW)]
    for left, right in zip(old, new):
        left["gateways"] = []
        right["gateways"] = [str(RB)]
    return old, new


def check(records=None, *, rows=None, events=marks(), **kwargs):
    return analyze(BytesIO(capture(frames() if records is None else records)),
                   *(tables() if rows is None else rows), events, MACS, (RA, RB), HOST, **kwargs)


class Return(unittest.TestCase):
    def test_peer_override(self):
        peers, specific = cut["PEERS"], cut["specific"]
        for peer in peers.values():
            for mac in (A, B):
                bad = specific(peer, mac=mac, dst="fe80::4", dst_mac=bytes.fromhex(HOST.replace(":", "")))
                with self.assertRaisesRegex(ValueError, "more-specific"):
                    check(dict(frames(), override=(22*S, bad)), **peers)
        self.assertTrue(check(dict(frames(), other=(22*S, specific(NEW[43]))), **peers)["peer_routes_checked"])

    def test_survivor_or_fresh_returning_gateway(self):
        self.assertIs(check()["stale"], False)
        old, new = tables()
        for row in new[19:]:
            row["gateways"] = [str(RA)]
        self.assertIs(check(rows=(old, new), events=marks(end=10))["stale"], False)

    def test_transient_route_failures_are_retained(self):
        for side, index, hops in ((0, 5, [str(RB)]), (0, 22, [str(RA)]),
                                  (1, 13, []), (1, 29, []), (1, 18, [str(RA)]),
                                  (1, 18, [str(RB), str(RA)])):
            with self.subTest(side=side, index=index, hops=hops):
                rows = tables()
                rows[side][index]["gateways"] = hops
                self.assertIs(check(rows=rows)["stale"], True)

    def test_ambiguous_first_selection(self):
        rows = tables()
        rows[1][19]["gateways"] = [str(RA)]
        with self.assertRaises(ValueError):
            check(dict(frames(), a=(19*S, advertisement(A, (NEW, 1800)))), rows=rows)

    def test_missing_evidence(self):
        for key in ("before", "baseline", "a", "b", "after"):
            records = frames()
            del records[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                check(records)
        for key in ("a", "b"):
            records = frames()
            records[key] = 37*S, records[key][1]
            with self.subTest(late=key), self.assertRaises(ValueError):
                check(records)
            # The power-end mark is truncated to seconds. A RIO in
            # the same second cannot establish post-return readiness.
            records[key] = 12*S - 1, records[key][1]
            with self.subTest(ambiguous=key), self.assertRaises(ValueError):
                check(records)
        records = frames()
        records["baseline"] = 10*S, records["baseline"][1]
        with self.assertRaises(ValueError):
            check(records)

    def test_markers_and_observation_window(self):
        for events in (marks(final=31), marks(final=40), marks(begin=12), marks().split("\n", 1)[1],
                       marks().replace("power-end", "cut-end"), marks()+marks(),
                       marks().replace(str(BASE+10), f"{BASE+10}.1")):
            with self.subTest(events=events), self.assertRaises(ValueError):
                check(events=events)
        # B advertised first after power returned. The later A RIO controls the wait.
        records = frames()
        records["a"] = 22*S + 1, records["a"][1]
        with self.assertRaises(ValueError):
            check(records)
        records["a"] = 22*S, records["a"][1]
        self.assertIs(check(records)["stale"], False)

    def test_reject_old_even_zero_and_pre_power_traffic(self):
        for mac in (A, B):
            for lifetime in (0, 1800):
                with self.subTest(mac=mac, lifetime=lifetime), self.assertRaises(ValueError):
                    check(dict(frames(), old=(25*S, advertisement(mac, (NEW, 1800), (OLD, lifetime)))))
        for frame in (echo(8, True, gateway=A), advertisement(A, (NEW, 1800))):
            with self.assertRaises(ValueError):
                check(dict(frames(), early=(8*S, frame)))

    def test_live_rio_and_identity(self):
        for key, mac in (("baseline", B), ("a", A), ("b", B)):
            for lifetime in (0, 300):
                records = frames()
                records[key] = records[key][0], advertisement(mac, (NEW, lifetime))
                with self.subTest(key=key, lifetime=lifetime), self.assertRaises(ValueError):
                    check(records)
        for frame in (advertisement(A, (NEW, 1800), source=RB),
                      advertisement(A, (NEW, 1800), bad_checksum=True),
                      advertisement(A, (NEW, 1800), (NEW, 1800)),
                      advertisement(A, (NEW, 1800), vlans=((0x8100, 21),)),
                      advertisement(A, (NEW, 1800), dst_mac=B)):
            with self.assertRaises(ValueError):
                check(dict(frames(), a=(18*S, frame)))

    def test_independent_refresh_and_lapse(self):
        records = frames()
        records["after"] = 351*S, echo(351, True, gateway=B)
        # A shortens its own lifetime while B continues advertising.
        records["short"] = 25*S, advertisement(A, (NEW, 301))
        records["resume"] = 327*S, advertisement(A, (NEW, 1800))
        old, new = [cut["samples"](prefix, 350) for prefix in (OLD, NEW)]
        for left, right in zip(old, new):
            left["gateways"] = []
            right["gateways"] = [str(RB)]
        self.assertFalse(check(records, rows=(old, new))["stale"])
        new[326]["gateways"] = [str(RA), str(RB)]
        failures = check(records, rows=(old, new))["first_failure_ns"]
        self.assertEqual(failures, {"expired_A": 316*S})
        new[326]["gateways"] = [str(RB)]
        # Both advertisements now lapse between consecutive route snapshots.
        records["short"] = 25*S + S//2, records["short"][1]
        records["other"] = 25*S + S//2, advertisement(B, (NEW, 301))
        records["both"] = 327*S, advertisement(B, (NEW, 1800))
        failures = check(records, rows=(old, new))["first_failure_ns"]
        self.assertEqual(failures, {"new_lapsed": 316*S + S//2})

    def test_unmatched_tables(self):
        rows = tables()
        for table in rows:
            for row in table:
                del row["interface_index"]
        with self.assertRaises(ValueError):
            check(rows=rows)
        for key, value in (("at", BASE+14.5), ("interface_index", 8), ("gateways", ["fe80::c"])):
            rows = tables()
            rows[1][14][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                check(rows=rows)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tap, old, new, events = [root / name for name in ("lan.pcap", "old", "new", "events")]
            tap.write_bytes(capture(frames()))
            events.write_text(marks())
            cmd = [sys.executable, str(cut["wire"]["TOOLS"] / "renumber_return.py"),
                   tap, old, new, events, "--macs", *MACS, "--routers", str(RA), str(RB),
                   "--host-mac", HOST]
            left, right = tables()
            new.write_text("".join(json.dumps(row) + "\n" for row in right))
            cmd.extend(["--old-peer", str(OLD[23]), "--new-peer", str(NEW[42])])
            for code in (0, 1, 2):
                if code == 1:
                    left[20]["gateways"] = [str(RB)]
                elif code == 2:
                    del left[20]
                old.write_text("".join(json.dumps(row) + "\n" for row in left))
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                self.assertEqual(run.returncode, code, run.stderr)
                for private in (*MACS, HOST, str(RA), str(RB), str(root), "Traceback"):
                    self.assertNotIn(private, run.stdout + run.stderr)
                if code == 2:
                    self.assertFalse(run.stdout)
                else:
                    self.assertTrue(json.loads(run.stdout)["peer_routes_checked"])
                    self.assertIs(json.loads(run.stdout)["stale"], bool(code))


if __name__ == "__main__":
    unittest.main()
