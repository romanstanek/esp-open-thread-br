"""Synthetic Ethernet captures of two-probe ping6 commands during a soak."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from runpy import run_path
from struct import pack
import unittest

from test_mdns_pcap import ARP, header, record

fixture = run_path(str(Path(__file__).with_name("leader_trial.py")))
HOST, PEER, MACS, MP10, P4, BASE, MS, S, IDENT, echo = (
    fixture[k] for k in ("HOST", "PEER", "MACS", "B", "A", "BASE", "MS", "S", "IDENT", "echo"))
from soak_wire import pairs

PEERS = (PEER, IPv6Address("fd01:abcd::4321"))


def command(peer=PEER, size=8, start=BASE, ident=IDENT, *, overrides=None):
    rows = []
    for seq in (0, 1):
        data = pack("!II", start // S + seq, 0) + bytes(size - 8)
        for reply in (False, True):
            opts = dict(data=data, peer=peer, ident=ident, gateway=P4 if reply else MP10)
            opts.update((overrides or {}).get((seq, reply), {}))
            rows.append((start + seq * S + reply * 25 * MS, echo(seq, reply, **opts)))
    return rows


def capture(rows):
    # Preserve capture ordering independently of timestamps.
    return header(nano=True) + b"".join(record(raw, stamp % S, stamp // S) for stamp, raw in rows)


def vlan(rows, tag):
    return [(stamp, raw[:12] + pack("!HH", 0x8100, tag) + raw[12:]) for stamp, raw in rows]


def replay(rows):
    return list(pairs(BytesIO(capture(rows)), HOST, PEERS, MACS))


class SoakWire(unittest.TestCase):
    def test_pairs(self):
        first = command(overrides={(1, False): dict(gateway=P4),
                                   (1, True): dict(gateway=MP10, hops=61)})
        second = command(PEERS[1], 1232, BASE + 2*S, IDENT + 1)
        rows = first + [(BASE + 2*S - 1, ARP)] + second
        for frames in (rows, vlan(rows, 37)):
            a, b = replay(frames)
            self.assertEqual(a, (PEER, 8, (
                dict(sent_ns=BASE, received_ns=BASE + 25*MS, ingress="mp10", egress="p4", hlim=62),
                dict(sent_ns=BASE + S, received_ns=BASE + S + 25*MS,
                     ingress="p4", egress="mp10", hlim=61))))
            self.assertEqual(b[:2], (PEERS[1], 1232))
            self.assertEqual(b[2][1]["received_ns"], BASE + 3*S + 25*MS)
        self.assertEqual(len(replay(first + command(start=BASE + 2*S))), 2)

    def test_ambiguous_configuration(self):
        for peers, macs in (((PEER,), MACS), ((PEER, PEER), MACS),
                            ((PEER, IPv6Address("fd02:abcd::4321")), MACS),
                            (PEERS, MACS[:2]), (PEERS, MACS[:2] + (MACS[1],))):
            with self.subTest(peers=peers, macs=macs), self.assertRaises(ValueError):
                list(pairs(BytesIO(capture(command())), HOST, peers, macs))

    def test_late_first_reply(self):
        req0, rep0, req1, rep1 = command()
        # Pair extraction leaves send-spacing policy to the log comparator.
        for gap in (50*MS, S, 2*S):
            rows = [req0, (BASE + gap, req1[1]), (BASE + gap + MS, rep1[1]),
                    (BASE + gap + 2*MS, rep0[1])]
            (pair,) = replay(rows)
            self.assertEqual([p["received_ns"] for p in pair[2]],
                             [BASE + gap + 2*MS, BASE + gap + MS])

    def test_incomplete_extra_overlapping(self):
        rows = command()
        more = command(PEERS[1], 1232, BASE + 2*S, IDENT + 1)
        cases = [[], [(BASE, ARP)], rows + more[:2],
                 rows[:3] + more + [(BASE + 4*S, rows[3][1])],
                 [(stamp, rows[i][1]) for (stamp, _), i in zip(rows, (2, 3, 0, 1))]]
        for i, (stamp, raw) in enumerate(rows):
            cases.append(rows[:i] + rows[i+1:])
            cases.append(rows[:i+1] + [(stamp + 1, raw)] + rows[i+1:])
        for i, frames in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(ValueError):
                replay(frames)

    def test_inconsistent_identity_and_echo(self):
        for field in (dict(ident=IDENT + 1), dict(peer=PEERS[1]), dict(data=bytes(1232))):
            with self.subTest(change=list(field)), self.assertRaises(ValueError):
                replay(command(overrides={(1, False): field, (1, True): field}))
        for field in (dict(ident=IDENT + 1), dict(peer=PEERS[1]), dict(data=bytes(8)),
                      dict(seq=2), dict(code=1), dict(gateway=b"\x02" + bytes(5))):
            for reply in (False, True):
                with self.subTest(change=list(field), reply=reply), self.assertRaises(ValueError):
                    replay(command(overrides={(1, reply): field}))
        with self.assertRaises(ValueError):
            replay(command(size=56))

    def test_clock_vlan_and_integrity(self):
        rows = command()
        more = command(PEERS[1], 1232, BASE + 2*S)
        for frames in (rows, rows + more):
            for offset in (-1, 0):
                i = len(frames) - 4 if len(frames) > 4 else 1
                changed = frames.copy()
                changed[i] = frames[i-1][0] + offset, frames[i][1]
                with self.subTest(i=i, offset=offset), self.assertRaises(ValueError):
                    replay(changed)
        for frames in (rows[:2] + vlan(rows[2:], 37), vlan(rows, 37) + vlan(more, 38)):
            with self.assertRaises(ValueError):
                replay(frames)
        raw = capture(rows)
        for broken in (raw[:-1], raw[:-1] + bytes([raw[-1] ^ 1]), raw + b"\0"):
            with self.assertRaises(ValueError):
                list(pairs(BytesIO(broken), HOST, PEERS, MACS))


if __name__ == "__main__":
    unittest.main()
