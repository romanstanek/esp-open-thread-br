"""Synthetic, single-timeline Ethernet evidence for a two-peer Matter handoff."""
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import ARP, frame, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from matter_handoff import verify

HOST, FIRST, SECOND = map(IPv6Address, ("fd00:1::2", "fd00:2::3", "fd00:2::4"))
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:AB")
LOCAL, A, B = (bytes.fromhex(value.replace(":", "")) for value in MACS)
PORT = 5550
S = 1_000_000_000
BASE = 1_700_000_000 * S
CUT, RESTORE = BASE + 10*S, BASE + 40*S
LEFT, RIGHT = b"private-marker-left", b"private-marker-right"


def packet(peer, inbound=False, gateway=A, payload=b"request", port=PORT, **opts):
    src, dst, ports = (peer, HOST, (5540, port)) if inbound else (HOST, peer, (port, 5540))
    raw = frame(payload, src, dst, ports, **opts)
    return (LOCAL + gateway if inbound else gateway + LOCAL) + raw[12:]


def timeline():
    rows = []
    for start, gateway, times in ((0, B, (3, 4)), (10, A, (13, 14)), (40, B, (45, 47))):
        rows.extend([(start + 1, packet(FIRST)), (start + 2, packet(SECOND)),
                     (times[0], packet(FIRST, True, gateway, LEFT)),
                     (times[1], packet(SECOND, True, gateway, RIGHT))])
    return [(BASE + seconds*S, data) for seconds, data in rows]


def pcap(rows):
    return header(nano=True) + b"".join(record(data, stamp % S, stamp // S) for stamp, data in rows)


MS = 1_000_000


def observations():
    binding = sha256(HOST.packed + FIRST.packed + SECOND.packed + PORT.to_bytes(2, "big")).hexdigest()
    common = dict(transport="node-udp6", role="both", fabric="abcdef0123456789", port=PORT, binding=binding,
                  started_ms=BASE // MS, ready_ms=CUT // MS - 1)
    states = [dict(role=name, before=bool(i), interruptions=0) for i, name in enumerate(("always_on", "sleepy"))]
    end = [dict(state, on=not state["before"], changed_ms=CUT // MS + delay)
           for state, delay in zip(states, (3001, 4001))]
    return (dict(common, waitingForChange=True, states=states),
            dict(common, action="watch", subscribed=True, states=end, completed_ms=RESTORE // MS - 1))


def serialize(*records):
    return "".join(json.dumps(record) + "\n" for record in records)


def check(rows, *, watch=None, strict=False, cut=CUT, restore=RESTORE, macs=MACS, second=SECOND):
    return verify(BytesIO(pcap(rows)), HOST, FIRST, second, macs, cut, restore, require_retries=strict, watch_log=watch)


class MatterHandoff(unittest.TestCase):
    def test_paths_and_measurements(self):
        rows = timeline()
        rows.insert(4, (CUT - 1, ARP))
        rows.insert(5, (CUT + 1, packet(IPv6Address("fd00:2::5"), True, B, LEFT, PORT + 1)))
        result = check(rows, strict=True)
        self.assertEqual((result["controller_port"], result["peer_port"]), (PORT, 5540))
        self.assertEqual(result["phases"], {
            phase: {role: dict(inbound=1, outbound=1) for role in ("always_on", "sleepy")}
            for phase in ("before", "survivor", "restored")})
        self.assertEqual(result["retries"], dict(always_on=1, sleepy=1))
        self.assertEqual(result["first_inbound_ns"], {
            "cut": dict(always_on=3*S, sleepy=4*S), "restore": dict(always_on=5*S, sleepy=7*S)})
        self.assertEqual(result["inbound_gap_ns"], {
            "cut": dict(always_on=10*S, sleepy=10*S), "restore": dict(always_on=32*S, sleepy=33*S)})

    def test_each_direction_and_peer_required_in_each_phase(self):
        rows = timeline()
        for i, (stamp, data) in enumerate(rows):
            with self.subTest(index=i), self.assertRaises(ValueError):
                check(rows[:i] + rows[i+1:])
            # Even a single stray path or port alongside a complete run invalidates it.
            inbound = i % 4 >= 2
            peer = (FIRST, SECOND)[i % 2]
            other = B if A in (data[:6], data[6:12]) else A
            for bad in (packet(peer, inbound, other),
                        packet(peer, inbound, B if other == A else A, port=PORT+1)):
                with self.subTest(index=i, frame=bad[:12]), self.assertRaises(ValueError):
                    check(rows[:i] + [(stamp - 1, bad)] + rows[i:])

    def test_port_must_match_across_phases(self):
        rows = timeline()
        for i in range(4, 8):
            rows[i] = (rows[i][0], packet((FIRST, SECOND)[i % 2], i >= 6, port=PORT + 1))
        with self.assertRaises(ValueError):
            check(rows)

    def test_retry_identity_and_phase(self):
        # Same-length different bytes, a match from the wrong peer, a matching
        # outbound request and the restored return must not satisfy the cut.
        for i, peer, role, payload in ((6, FIRST, "always_on", RIGHT), (7, SECOND, "sleepy", LEFT)):
            for body in (payload, b"request", (LEFT if i == 6 else RIGHT)[:-1] + b"!"):
                rows = timeline()
                rows[i] = (rows[i][0], packet(peer, True, A, body))
                counts = check(rows)["retries"]
                self.assertEqual(counts[role], 0)
                self.assertEqual(sum(counts.values()), 1)
                with self.assertRaises(ValueError):
                    check(rows, strict=True)

    def test_retry_window_and_one_to_one_matching(self):
        rows = timeline()
        rows.insert(8, (BASE + 33*S, packet(FIRST, True, A, LEFT)))
        rows.insert(9, (BASE + 36*S, packet(FIRST, True, A, LEFT)))
        del rows[6]  # first matching return now exactly 30 seconds after original
        self.assertEqual(check(rows, strict=True)["retries"]["always_on"], 1)
        rows.insert(4, (BASE + 8*S, packet(FIRST, True, B, LEFT)))
        self.assertEqual(check(rows, strict=True)["retries"]["always_on"], 2)
        self.assertEqual(check(rows)["inbound_gap_ns"]["restore"]["always_on"], 9*S)
        del rows[4]
        rows[7] = (BASE + 33*S + 1, rows[7][1])
        self.assertEqual(check(rows)["retries"]["always_on"], 0)
        with self.assertRaises(ValueError):
            check(rows, strict=True)

    def test_marker_validation(self):
        rows = timeline()
        for cut, restore in ((CUT, CUT), (RESTORE, CUT), (-1, RESTORE), (CUT, RESTORE / 1.0),
                             (rows[3][0], RESTORE), (CUT, rows[8][0]), (CUT, rows[-1][0]+1)):
            with self.subTest(cut=cut, restore=restore), self.assertRaises(ValueError):
                check(rows, cut=cut, restore=restore)

    def test_invalid_evidence(self):
        rows = timeline()
        for macs in (MACS[:2], (*MACS[:2], MACS[0]), (*MACS[:2], "33:33:00:00:00:01")):
            with self.assertRaises(ValueError):
                check(rows, macs=macs)
        for addr in (FIRST, IPv6Address("fd00:3::4"), IPv6Address("fd00:2::4%en0")):
            with self.assertRaises(ValueError):
                check(rows, second=addr)
        data = rows[6][1]
        for bad in (packet(FIRST, True, A, b""), packet(FIRST, True, A, LEFT, tags=(0x8100,)),
                    data[6:12] + data[:6] + data[12:], bytes(6) + data[6:], data[:-1],
                    data[:-1] + b"!", data[:20] + b"\x2c" + data[21:]):
            with self.assertRaises(ValueError):
                check(rows[:6] + [(CUT + 1, bad)] + rows[6:])
        for malformed in (pcap(rows)[:-1], pcap(rows) + b"x", pcap(rows + [(BASE, ARP)])):
            with self.assertRaises(ValueError):
                verify(BytesIO(malformed), HOST, FIRST, SECOND, MACS, CUT, RESTORE)

    def test_subscription_timing(self):
        ready, done = observations()
        result = check(timeline(), strict=True, watch=serialize(ready, done))
        self.assertEqual(result["watch"], {"always_on": {"change_after_cut_ns": 3001 * MS},
                                           "sleepy": {"change_after_cut_ns": 4001 * MS}})
        self.assertNotIn("watch", check(timeline()))
        for i in range(2):
            for key, value in (("changed_ms", CUT // MS - 1), ("changed_ms", CUT // MS + (3+i)*1000),
                               ("changed_ms", RESTORE // MS), ("changed_ms", 1.0), ("on", bool(i)),
                               ("on", 1-i), ("before", not i), ("interruptions", 1), ("interruptions", False)):
                a, b = observations()
                b["states"][i][key] = value
                with self.subTest(peer=i, key=key, value=value), self.assertRaises(ValueError):
                    check(timeline(), watch=serialize(a, b))
        for delta in (0, -100_000):
            a, b = observations()
            a["ready_ms"] = b["ready_ms"] = CUT // MS + delta
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(a, b))

    def test_watch_setup_window(self):
        ready, done = observations()
        for start in (0, True, float(ready["started_ms"]), ready["ready_ms"],
                      ready["ready_ms"] - 180_000, (BASE + S) // MS):
            with self.subTest(start=start), self.assertRaises(ValueError):
                check(timeline(), watch=serialize(dict(ready, started_ms=start), dict(done, started_ms=start)))
        for key in ("ready_ms", "started_ms"):
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, dict(done, **{key: done[key] - 1})))
            with self.assertRaises(ValueError):
                check(timeline(), watch=serialize(ready, {k: v for k, v in done.items() if k != key}))
        for end in (BASE // MS + 1, (BASE + 4*S) // MS - 1, (BASE + 4*S) // MS):
            with self.subTest(end=end), self.assertRaises(ValueError):
                check(timeline(), watch=serialize(dict(ready, ready_ms=end), dict(done, ready_ms=end)))

    def test_watch_setup_order_for_each_peer(self):
        ready, done = observations()
        watch = serialize(ready, done)
        for i in range(2):
            for stamp in (BASE + MS - 1, timeline()[i+2][0], BASE + 5*S):
                rows = timeline()
                rows[i] = (stamp, rows[i][1])
                rows.sort(key=lambda row: row[0])
                check(rows)  # Path-only replay imposes no watch ordering.
                with self.subTest(peer=i, stamp=stamp), self.assertRaises(ValueError):
                    check(rows, watch=watch)
            rows = timeline()
            rows[i] = (BASE + MS, rows[i][1])
            rows[i+2] = (ready["ready_ms"] * MS - 1, rows[i+2][1])
            rows.extend([(BASE - 1, timeline()[i][1]), (BASE, timeline()[i+2][1]),
                         (BASE + MS - 1, timeline()[i+2][1]), (CUT - 1, timeline()[i+2][1])])
            check(sorted(rows), watch=watch)

    def test_watch_transport(self):
        ready, done = observations()
        ipc = serialize(dict(ready, transport="ipc"), dict(done, transport="ipc"))
        actual = serialize(ready, done)
        self.assertEqual(check(timeline(), watch=actual)["transport"], "node-udp6")
        self.assertNotIn("transport", check(timeline()))
        for log in (ipc, serialize(dict(ready, transport="ipc"), done),
                    serialize(ready, dict(done, transport="ipc")),
                    actual.replace('"transport": "node-udp6", ', ""),
                    actual.replace("node-udp6", "unknown")):
            with self.subTest(log=log), self.assertRaises(ValueError):
                check(timeline(), watch=log)
        for log, expected in ((ipc, "ipc"), (actual, "ipc"), (actual, "unknown")):
            stream = BytesIO(pcap(timeline()))
            if log == ipc:
                result = verify(stream, HOST, FIRST, SECOND, MACS, CUT, RESTORE, watch_log=log,
                                expected_transport=expected)
                self.assertEqual(result["transport"], "ipc")
            else:
                with self.assertRaises(ValueError):
                    verify(stream, HOST, FIRST, SECOND, MACS, CUT, RESTORE, watch_log=log,
                           expected_transport=expected)

    def test_subscription_identity_and_completeness(self):
        a, b = observations()
        valid = serialize(a, b)
        for log in ("", serialize(a), serialize(b, a), valid + valid, valid + "\n",
                    valid.replace('"role": "both"', '"role":"both","role":"both"', 1),
                    valid.replace(a["binding"], "0"*64), valid.replace(str(PORT), str(PORT+1)),
                    serialize(dict(a, waitingForChange=1), b), serialize(a, dict(b, subscribed=False)),
                    serialize(a, dict(b, completed_ms=RESTORE // MS)), serialize(a, dict(b, completed_ms=CUT // MS)),
                    serialize(a, dict(b, fabric="1"*16)), serialize(a, dict(b, states=b["states"][::-1])),
                    serialize(a, dict(b, states=b["states"][:1])), serialize(a, dict(b, extra=1))):
            with self.subTest(log=log), self.assertRaises(ValueError):
                check(timeline(), watch=log)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.pcap"
            path.write_bytes(pcap(timeline()))
            cmd = [sys.executable, str(TOOLS / "matter_handoff.py"), str(path),
                   str(HOST), str(FIRST), str(SECOND), "--macs", *MACS,
                   "--cut-ns", str(CUT), "--restore-ns", str(RESTORE)]
            rows = timeline()
            rows[7] = (rows[7][0], packet(SECOND, True, A, b"private-marker-new"))
            partial = Path(tmp) / "private-marker-partial.pcap"
            partial.write_bytes(pcap(rows))
            watch = Path(tmp) / "private-marker.jsonl"
            watch.write_text(serialize(*observations()))
            ipc = Path(tmp) / "simulated.jsonl"
            ipc.write_text(watch.read_text().replace("node-udp6", "ipc"))
            for args, passed in ((cmd, True), (cmd + ["--watch-log", str(watch)], True),
                                 (cmd + ["--watch-log", str(ipc)], False),
                                 (cmd + ["--watch-log", str(ipc), "--expected-transport", "ipc"], False),
                                 (cmd + ["--watch-log", str(partial)], False), (cmd + ["--require-retries"], True),
                                 (cmd[:2] + [str(partial)] + cmd[3:] + ["--require-retries"], False),
                                 (cmd + ["private-marker"], False), (cmd[:-1] + ["private-marker"], False),
                                 (cmd[:4] + ["private-marker"] + cmd[5:], False),
                                 (cmd[:9] + ["private-marker"] + cmd[10:], False),
                                 (cmd[:2] + [str(path) + ".missing"] + cmd[3:], False),
                                 (cmd[:-1] + [str(CUT)], False)):
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, passed)
                if passed:
                    self.assertEqual(json.loads(result.stdout)["retries"], dict(always_on=1, sleepy=1))
                for secret in (observations()[0]["fabric"], observations()[0]["binding"], "private-marker", "Traceback", str(HOST), str(FIRST), str(SECOND), *MACS):
                    self.assertNotIn(secret.lower(), (result.stdout + result.stderr).lower())


if __name__ == "__main__":
    unittest.main()
