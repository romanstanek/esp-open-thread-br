"""Synthetic route table and Darwin event timing around a slow wired probe."""
from datetime import datetime, timedelta, timezone
from io import StringIO
from ipaddress import IPv6Address
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from soak_routes import HostPair, PingClock, analyze, classify, mesh_window, observer_preflight
from soak_probes import wired_pair

PEER = IPv6Address("fd22::42")
HOP = "fe80::1"
START = 1_800_000_000.0
SENT = START + 0.25
END = SENT + 1.75


def lookup(at=SENT, **changes):
    row = dict(kind="get", at=at, target="host", destination=str(PEER),
               gateway=HOP, interface_match=True, error=0, flags=7)
    row.update(changes)
    return row


def replay(*events, table=None, table_bounds=(-2, 4), event_bounds=(-2, 4)):
    # Offsets -1 and 3 are the strictly adjacent snapshots. The samples
    # at 0 and 2 tie the start and last arrival, respectively.
    samples = [dict(at=START + i, gateways=(table or {}).get(i, [HOP]), sample=n,
                    prefix="fd22::/64", interface="en0", interface_index=7)
               for n, i in enumerate(range(table_bounds[0], table_bounds[1] + 1))]
    rows = [dict(kind="start", at=START + event_bounds[0], prefix="fd22::/64", interface="en0", index=7),
            *events, dict(kind="end", at=START + event_bounds[1])]
    for i, row in enumerate(rows):
        row.update(seq=i, elapsed=row["at"] - rows[0]["at"])
    return classify(samples, rows, PEER, START, SENT, END)


class SoakRoutes(unittest.TestCase):
    def test_observer_preflight(self):
        link = dict(prefix="fd22::/64", interface="en0")
        samples = [dict(link, sample=i, at=START+i, gateways=[HOP], interface_index=7)
                   for i in range(13)]
        rows = [dict(link, kind="start", seq=0, elapsed=0, at=START+1, index=7),
                dict(kind="heartbeat", seq=1, elapsed=10, at=START+11),
                dict(lookup(START+12), seq=2, elapsed=11)]
        with tempfile.TemporaryDirectory() as tmp:
            table, events = Path(tmp) / "table", Path(tmp) / "events"

            def check(data=samples, stream=rows, now=13, **updates):
                table.write_text("".join(json.dumps(row) + "\n" for row in data))
                events.write_text("".join(json.dumps(row) + "\n" for row in stream))
                args = dict(link, started=START, gateway=HOP, index=7, clock=lambda: START+now)
                return observer_preflight(table, events, **dict(args, **updates))

            self.assertEqual(check(), dict(samples=13, heartbeats=1))
            for fault in (dict(started=START+1), dict(interface="en1"), dict(index=8),
                          dict(prefix="fd33::/64"), dict(gateway="fe80::2"), dict(now=11), dict(now=16),
                          dict(data=[dict(row, gateways=[]) if i == 5 else row
                                     for i, row in enumerate(samples)]),
                          dict(stream=[rows[0], dict(rows[2], seq=1)]),
                          dict(stream=rows[:2] + [dict(rows[2], kind="delete")]),
                          dict(stream=rows[:2] + [dict(rows[2], interface_match=False)]),
                          dict(stream=rows[:2] + [dict(kind="end", seq=2, elapsed=11, at=START+12)])):
                with self.subTest(fault=fault), self.assertRaises(ValueError):
                    check(**fault)
            # Fresh lookups must not replace a missing heartbeat.
            extended = samples + [dict(samples[-1], sample=i, at=START+i) for i in range(13, 28)]
            with self.assertRaisesRegex(ValueError, "stale"):
                check(extended, rows + [dict(lookup(START+26), seq=3, elapsed=25)], now=27)

    def test_mesh_coverage_by_observer(self):
        # Only the validated ping input is mocked. Replay indexed route
        # samples and routing socket heartbeats through the normal checks.
        total = 216
        origin = datetime.fromtimestamp(START, timezone.utc)
        rounds, pairs = [], []
        for i in range(total):
            base = origin + timedelta(seconds=30*i)
            rounds.append(base + timedelta(seconds=6))
            for j, board in enumerate(("s3", "waveshare")):
                first = base + timedelta(seconds=2*j)
                sent = [first + timedelta(milliseconds=990 + 1000*k) for k in range(2)]
                received = {k: t + timedelta(milliseconds=10) for k, t in enumerate(sent)}
                pairs.append(HostPair(i, board, (1232, 8)[(i+j) % 2], IPv6Address(int(PEER)+j),
                                      False, (10, 10), first, sent, received, {0: 254, 1: 254}))
        result = dict(probes=dict(rounds=total, wired_at_least_1s=0,
                                  mesh_losses=[dict(round=i, direction="m") for i in (212, 213)]))
        full = (0, 30*total)
        # Exact ties at the start of round 212 and end of round 215
        # exclude both. Only rounds 213 and 214 are strictly bracketed.
        late = (30*212 + 4, full[1])
        partial = (late[0], 30*215 + 6)
        empty = (4, 6)
        expected = {full: dict(covered=total, uncovered=0, first_round=0, last_round=215),
                    late: dict(covered=3, uncovered=213, first_round=213, last_round=215),
                    partial: dict(covered=2, uncovered=214, first_round=213, last_round=214),
                    empty: dict(covered=0, uncovered=total, first_round=None, last_round=None)}
        with tempfile.TemporaryDirectory() as tmp, patch("soak_routes.diagnostic_pairs",
                                                         return_value=(result, pairs, rounds)):
            root = Path(tmp)
            table, events = root / "table", root / "events"
            link = dict(prefix="fd22::/64", interface="en0")
            for a, b in ((late, full), (full, late), (partial, full), (full, partial),
                         (empty, full), (full, empty)):
                with self.subTest(table=a, events=b):
                    with table.open("w") as out:
                        for i, t in enumerate(range(a[0], a[1]+1, 2)):
                            row = dict(link, at=START+t, sample=i, gateways=[HOP], interface_index=7)
                            print(json.dumps(row), file=out)
                    with events.open("w") as out:
                        for i, t in enumerate(range(b[0], b[1]+1, 2)):
                            row = dict(at=START+t, seq=i, elapsed=t-b[0], kind="heartbeat")
                            if t == b[0]:
                                row.update(link, kind="start", index=7)
                            elif t == b[1]:
                                row.update(kind="end")
                            print(json.dumps(row), file=out)
                    output = analyze(root, root, "soak", table, events, progress=True, diagnose_loss=True)
                    self.assertEqual(output["mesh_coverage"], dict(table=expected[a], events=expected[b]))
                    covered = min(expected[a]["covered"], expected[b]["covered"])
                    self.assertEqual(output["mesh_windows"]["stable"], covered)
                    self.assertEqual(output["mesh_windows"]["uncovered"], total - covered)
                    self.assertEqual([e["mesh_window"] for e in output["mesh_losses"]],
                                     ["uncovered", "stable" if covered else "uncovered"])

    def test_out_of_order_timeout(self):
        start = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)
        finish = start + timedelta(seconds=20)
        ping = """PING6(1280=40+8+1232 bytes) fd11::1 --> fd22::42
12:00:01.005000 Request timeout for seq 0
12:00:01.037000 1240 bytes from fd22::42, icmp_seq=1 hlim=254 time=32.000 ms
12:00:01.064000 1240 bytes from fd22::42, icmp_seq=0 hlim=254 time=1064.000 ms

--- fd22::42 ping6 statistics ---
2 packets transmitted, 2 packets received, 0.0% packet loss
round-trip min/avg/max/std-dev = 32.000/548.000/1064.000/516.000 ms
"""
        clock = PingClock(StringIO(ping), finish)
        _, _, notice, rtts, _ = wired_pair(clock, 1232, set(), finish, start)
        self.assertTrue(notice)
        self.assertEqual(clock.sends(rtts), [start, start + timedelta(milliseconds=1005)])
        clock.received[1] = start + timedelta(milliseconds=17505)
        with self.assertRaisesRegex(ValueError, "deadline"):
            clock.sends((1064, 16500))

    def test_mesh_window(self):
        table = [dict(at=t, gateways=[HOP]) for t in (START-1, START, END, END+1)]
        def window(*events):
            return mesh_window(table, [dict(at=START-1), *events, dict(at=END+1)], START, END)

        self.assertEqual(window(), "stable")
        self.assertEqual(window(lookup(), dict(at=END, kind="heartbeat")), "stable")
        self.assertEqual(window(lookup(gateway="fe80::2")), "conflict")
        self.assertEqual(window(lookup(interface_match=False)), "conflict")
        for t in (START, END):
            self.assertEqual(window(lookup(t, kind="delete")), "unstable")
        self.assertEqual(window(lookup(START-0.1, kind="delete")), "stable")
        self.assertEqual(window(lookup(error=65), lookup(END, kind="delete")), "unstable")
        self.assertEqual(mesh_window(table, [dict(at=START), dict(at=END+1)], START, END), "uncovered")
        table[2]["gateways"] = []
        self.assertEqual(window(), "unstable")
        table.pop()
        self.assertEqual(window(), "uncovered")

    def test_host_and_prefix(self):
        self.assertEqual(replay(lookup()), "host")
        self.assertEqual(replay(lookup(target="prefix", destination="fd22::", flags=3)), "prefix")
        # A cached clone may carry unrelated flags in addition to UP, GATEWAY and HOST.
        self.assertEqual(replay(lookup(flags=7 | 0x20000)), "host")

    def test_observation_needs_strict_brackets(self):
        for source in ("table_bounds", "event_bounds"):
            for bounds in ((0, 4), (-2, 2), (-2, 1)):
                with self.subTest(source=source, bounds=bounds):
                    self.assertEqual(replay(lookup(), **{source: bounds}), "uncovered")

    def test_single_gateway_through_last_arrival(self):
        self.assertEqual(replay(lookup(), lookup(END, kind="delete")), "unstable")
        for when in (-1, 0, 1, 2, 3):
            for hops in ([], ["fe80::2"], [HOP, "fe80::2"]):
                with self.subTest(when=when, hops=hops):
                    self.assertEqual(replay(lookup(), table={when: hops}), "unstable")
        self.assertEqual(replay(lookup(), table={i: ["on-link"] for i in range(-2, 5)}), "unstable")
        self.assertEqual(replay(lookup(), table={-2: [], 4: ["fe80::2"]}), "host")

    def test_query_window_and_metadata(self):
        self.assertEqual(replay(), "missing")
        for stamp in (START, SENT, SENT + 0.005):
            with self.subTest(stamp=stamp):
                self.assertEqual(replay(lookup(stamp)), "host")
        # A lookup while waiting for a slow reply cannot identify its outbound route.
        self.assertEqual(replay(lookup(START - 0.000001), dict(kind="heartbeat", at=SENT),
                                lookup(SENT + 0.005001), lookup(END)), "missing")
        self.assertEqual(replay(dict(kind="heartbeat", at=START), lookup(), lookup(END)), "host")

    def test_ambiguous_lookups(self):
        for second in (lookup(), lookup(destination="fd22::43"), lookup(kind="change")):
            with self.subTest(second=second):
                self.assertEqual(replay(lookup(), second), "ambiguous")

    def test_conflicts(self):
        for fields in (dict(destination="fd22::43"), dict(flags=6), dict(flags=5),
                       dict(flags=7 | 8), dict(flags=7 | 0x1000),
                       dict(error=65), dict(kind="delete"), dict(kind="miss"),
                       dict(interface_match=False), dict(gateway=None), dict(gateway="fe80::2"),
                       dict(target="lookup", flags=3),
                       dict(target="prefix", destination="fd22::", flags=3, error=3)):
            with self.subTest(fields=fields):
                self.assertEqual(replay(lookup(**fields)), "conflict")


if __name__ == "__main__":
    unittest.main()
