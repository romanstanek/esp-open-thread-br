"""Synthetic fixed-ingress leader cut trials on one offline Ethernet timeline."""
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
from struct import pack
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import ARP, header, record

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from leader_trial import verify

HOST, PEER = map(IPv6Address, ("fd02:1234::5678", "fd01:abcd::1234"))
MACS = ("02:00:00:00:00:01", "02:00:00:00:00:0b", "02:00:00:00:00:0a")
LOCAL, B, A = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)
MS = 1_000_000
S = 1000 * MS
BASE = 1_700_000_000 * S
STEER, CUT, CLEAR = (BASE + n * S + S // 2 for n in (2, 4, 9))
IDENT = 49183


def echo(i, reply=False, *, gateway=None, ident=IDENT, seq=None, data=None, hops=None, code=0, host=HOST, peer=PEER):
    # ping6-style timestamp followed by a stable fill pattern, one probe per second.
    if data is None:
        data = pack("!II", BASE // S + i, 0) + b"private-marker".ljust(48, b".")
    if gateway is None:
        gateway = A if reply and i in (3, 4) else B
    if hops is None:
        hops = 62 if reply else 64
    src, dst = (peer, host) if reply else (host, peer)
    eth = (LOCAL + gateway if reply else gateway + LOCAL) + b"\x86\xdd"
    body = pack("!BBHHH", 129 if reply else 128, code, 0, ident, i if seq is None else seq) + data
    pseudo = src.packed + dst.packed + pack("!I3xB", len(body), 58) + body + bytes(len(body) % 2)
    total = sum(int.from_bytes(pseudo[p:p+2], "big") for p in range(0, len(pseudo), 2))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    ip = pack("!IHBB", 6 << 28, len(body), 58, hops) + src.packed + dst.packed
    return eth + ip + body[:2] + pack("!H", 0xffff - total) + body[4:]


def timeline(*, count=18, start_seq=0, overrides=None):
    # Three B returns, then two A returns, five probes before clear.
    # Replies 9 and 8 arrive out of order after clear. Probes 10 and 11
    # are unanswered. The final six get immediate B replies.
    rows = {}
    for i in range(count):
        for reply in (False, True):
            if reply and i in (5, 6, 7, 10, 11):
                continue
            when = i * S
            if reply:
                when = {8: 10150 * MS, 9: 10050 * MS}.get(i, when + 25 * MS)
            opts = dict(seq=(start_seq + i) % 65536)
            opts.update((overrides or {}).get((i, reply), {}))
            rows[i, reply] = BASE + when, echo(i, reply, **opts)
    return rows


def pcap(rows):
    return header(nano=True) + b"".join(record(data, stamp % S, stamp // S)
                                       for stamp, data in sorted(rows.values()))


def check(rows, *, host=HOST, peer=PEER, macs=MACS, steer=STEER, cut=CUT, clear=CLEAR):
    return verify(BytesIO(pcap(rows)), host, peer, macs, steer, cut, clear)


class LeaderTrial(unittest.TestCase):
    def test_path_and_timing(self):
        expected = dict(requests=18, replies=13, missing=5, first_a_before_cut_ns=1475 * MS,
                        first_b_after_cut_ns=5550 * MS, sustained_after_cut_ns=7525 * MS,
                        late_pre_clear_replies=2, post_cut_before_clear=5, payload_bytes=56,
                        missing_before_clear=3, missing_after_clear=2)
        for start in (0, 65533):
            rows = timeline(start_seq=start)
            rows["background"] = BASE + 100 * MS, ARP
            self.assertEqual(check(rows), expected)

    def test_sustained_run_and_final_six_are_independent(self):
        rows = timeline(count=25)
        del rows[18, True]
        self.assertEqual(check(rows)["sustained_after_cut_ns"], 7525 * MS)
        # Probe 13 arrives first, but 12 still starts the successful run.
        rows[12, True] = BASE + 13100 * MS, echo(12, True)
        self.assertEqual(check(rows)["sustained_after_cut_ns"], 8600 * MS)
        del rows[19, True]
        with self.assertRaises(ValueError):
            check(rows)

    def test_echo_sizes_on_one_vlan(self):
        for size in (0, 55, 1232):
            rows = timeline(overrides={key: dict(data=bytes(size)) for key in timeline()})
            tagged = {key: (stamp, raw[:12] + b"\x81\x00\x00\x2a" + raw[12:])
                      for key, (stamp, raw) in rows.items()}
            self.assertEqual(check(tagged)["payload_bytes"], size)

    def test_markers_and_minimum_evidence(self):
        rows = timeline()
        for opts in (dict(steer=BASE + S + S // 2), dict(steer=CUT), dict(cut=CLEAR + S),
                     dict(clear=CUT), dict(clear=CLEAR - S), dict(clear=BASE + 13 * S + 1),
                     dict(steer=BASE + 2 * S + 25 * MS), dict(cut=BASE + 4 * S + 25 * MS),
                     dict(clear=BASE + 10 * S), dict(clear=float(CLEAR)), dict(steer=-1)):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                check(rows, **opts)
        for i in (0, 3, 4, 12, 17):
            rows = timeline()
            del rows[i, True]
            with self.subTest(missing=i), self.assertRaises(ValueError):
                check(rows)

    def test_gateway_selection(self):
        for overrides in ({(0, True): dict(gateway=A)}, {(4, True): dict(gateway=B)},
                          {(3, True): dict(gateway=B), (4, True): dict(gateway=B)},
                          {(8, True): dict(gateway=A)}, {(17, True): dict(gateway=A)},
                          *({(i, False): dict(gateway=A)} for i in (0, 3, 6, 13))):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                check(timeline(overrides=overrides))
        # A single complete steered return suffices.
        self.assertEqual(check(timeline(overrides={(3, True): dict(gateway=B)}))["first_a_before_cut_ns"],
                         475 * MS)

    def test_cadence_sequence_and_identity(self):
        for offset in (-250 * MS, 250 * MS, -250 * MS - 1, 250 * MS + 1):
            rows = timeline()
            stamp, raw = rows[6, False]
            rows[6, False] = stamp + offset, raw
            with self.subTest(offset=offset):
                if abs(offset) == 250 * MS:
                    check(rows)
                else:
                    with self.assertRaises(ValueError):
                        check(rows)
        for change in (dict(ident=IDENT + 1), dict(seq=5), dict(seq=55), dict(data=bytes(54))):
            # An unanswered request must still satisfy the stream constraints.
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(timeline(overrides={(6, False): change}))

    def test_replay_and_payload_binding(self):
        for i, reply in ((0, False), (3, True), (9, True), (12, True)):
            rows = timeline()
            stamp, raw = rows[i, reply]
            rows["replay"] = stamp + MS, raw
            with self.subTest(i=i, reply=reply), self.assertRaises(ValueError):
                check(rows)
        for change in (dict(data=bytes(56)), dict(seq=7), dict(ident=IDENT - 1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(timeline(overrides={(9, True): change}))
        for when in (BASE + 8 * S - 1, BASE + 8 * S):
            rows = timeline()
            rows[8, True] = when, echo(8, True)
            with self.assertRaises(ValueError):
                check(rows)

    def test_invalid_packets_and_capture(self):
        raw = echo(6)
        for bad in (raw[:-1], raw[:-1] + b"!", raw[:20] + b"\x2c" + raw[21:],
                    raw[:12] + b"\x81\x00\x00\x2a" + raw[12:], bytes(6) + raw[6:],
                    echo(6, hops=1), echo(6, code=1), echo(6, data=bytes(1234))):
            rows = timeline()
            rows[6, False] = BASE + 6 * S, bad
            with self.assertRaises(ValueError):
                check(rows)
        valid = pcap(timeline())
        for malformed in (valid[:-1], valid + b"x", valid + record(ARP, 0, BASE // S)):
            with self.assertRaises(ValueError):
                verify(BytesIO(malformed), HOST, PEER, MACS, STEER, CUT, CLEAR)

    def test_bad_endpoints_and_macs(self):
        for opts in (dict(host=PEER), dict(peer=IPv6Address("fd02:1234::2")),
                     dict(host=IPv6Address(str(HOST) + "%en0")), dict(macs=MACS[:2]),
                     dict(macs=(MACS[0], MACS[1], MACS[1])), dict(macs=MACS[::-1])):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                check(timeline(), **opts)

    def test_cli_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-marker.pcap"
            rows = timeline()
            path.write_bytes(pcap(rows))
            cmd = [sys.executable, str(TOOLS / "leader_trial.py"), str(path), str(HOST), str(PEER),
                   "--macs", *MACS, "--steer-ns", str(STEER), "--cut-ns", str(CUT), "--clear-ns", str(CLEAR)]
            for args, status in ((cmd, 0), (cmd + ["private-marker"], 2),
                                 (cmd[:-1] + ["private-marker"], 2),
                                 (cmd[:2] + [str(path) + ".missing"] + cmd[3:], 2),
                                 (cmd[:3] + ["private-marker"] + cmd[4:], 2),
                                 (cmd[:-1] + [str(CUT)], 2)):
                result = subprocess.run(args, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, status)
                if not status:
                    self.assertEqual(json.loads(result.stdout), check(rows))
                for secret in ("Traceback", "private-marker", str(HOST), str(PEER), *MACS):
                    self.assertNotIn(secret.lower(), (result.stdout + result.stderr).lower())


if __name__ == "__main__":
    unittest.main()
