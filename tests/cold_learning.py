"""Synthetic passive netstat samples and Darwin routing socket event rows."""
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from cold_learning import analyze

S = 10**9
NOON = 1_700_000_000*S
PEER, ROUTER = map(IPv6Address, ("fd22::ab", "fe80::a"))


def fixture(noon, router, state="relearned", peer="fd22::ab", index=7):
    network = IPv6Network((peer, 64), strict=False)
    prefix, gateway = str(network), str(router)
    origin = noon / S
    samples = [dict(at=origin+t, sample=i, interface="en0", interface_index=index, prefix=prefix,
                    gateways=[] if state != "retained" and -61 <= t <= -48 else [gateway])
               for i, t in enumerate(range(-66, 4))]
    events = []

    def event(t, kind, **fields):
        events.append(dict(seq=len(events), kind=kind, at=origin+t, elapsed=t+65, **fields))

    route = dict(destination=str(network.network_address), target="prefix", gateway=gateway, interface_match=True,
                 flags=3, error=0)
    event(-65, "start", prefix=prefix, interface="en0", index=index)
    if state != "retained":
        event(-61.5, "delete", **dict(route, flags=2))
    event(-55, "heartbeat")
    if state == "relearned":
        event(-47.25, "add", **route)
    for t in range(-45, 0, 10):
        event(t, "heartbeat")
    event(2.5, "end")
    return samples, events


def check(samples, events, **kwargs):
    args = dict(cut_ns=NOON - 64*S, return_ns=NOON - 61*S, rio_lower_ns=NOON - 47_505_000_000,
                rio_upper_ns=NOON - 47_495_000_000, ping_start_ns=NOON - S//4, ping_end_ns=NOON + 2*S)
    return analyze(samples, events, PEER, ROUTER, **(args | kwargs))


def extra(events, at, **fields):
    row = dict(next(row for row in events if row["kind"] == "add"), at=NOON/S+at, elapsed=65+at, **fields)
    events = sorted(events + [row], key=lambda r: r["at"])
    return [dict(row, seq=i) for i, row in enumerate(events)]


class ColdLearning(unittest.TestCase):
    def test_states_and_bounds(self):
        for state in ("relearned", "retained", "inconclusive"):
            result = check(*fixture(NOON, ROUTER, state))
            self.assertEqual(result["state"], state)
            self.assertNotIn(":", "".join(str(v) for v in result.values()))
            if state != "relearned":
                self.assertIsNone(result["add_to_ping_ns"])
                continue
            self.assertEqual(result["empty_samples"], 14)
            self.assertLess(result["add_after_rio_lower_ns"], 245_000_000)
            self.assertGreater(result["add_after_rio_upper_ns"], 255_000_000)
            self.assertTrue(47*S-1000 < result["add_to_ping_ns"] < 47*S)

    def test_add_details(self):
        for change in (dict(error=5), dict(kind="change"), dict(kind="redirect"), dict(interface_match=False),
                       dict(gateway=None), dict(gateway="fe80::b"), dict(flags=1), dict(flags=2),
                       *(dict(flags=3 | flag) for flag in (8, 16, 32, 0x400, 0x800, 0x1000, 0x20000, 0x20000000))):
            samples, events = fixture(NOON, ROUTER)
            events[3].update(change)
            with self.subTest(change=change):
                self.assertEqual(check(samples, events)["state"], "inconclusive")

    def test_mutations_and_host_overrides(self):
        samples, events = fixture(NOON, ROUTER)
        for change in (dict(kind="delete"), dict(kind="add"), dict(kind="redirect"), dict(kind="miss"),
                       dict(kind="get", flags=0x803), dict(kind="get", error=5),
                       dict(kind="get", flags=7, target="host", destination=str(PEER)),
                       dict(kind="add", flags=7, target="host", destination=str(PEER)),
                       dict(kind="add", target="lookup", destination=str(PEER))):
            with self.subTest(change=change):
                self.assertEqual(check(samples, extra(events, 0, **change))["state"], "inconclusive")
        self.assertEqual(check(samples, extra(events, -50, kind="get"))["state"], "inconclusive")
        self.assertEqual(check(samples, extra(events, 0, kind="get"))["state"], "relearned")
        self.assertEqual(check(samples, extra(events, 0, target="host", flags=7,
                                               destination="fd22::1"))["state"], "relearned")
        steady = fixture(NOON, ROUTER, "retained")[0]
        self.assertEqual(check(steady, events)["state"], "inconclusive")

    def test_tied_and_reversed_times(self):
        samples, events = fixture(NOON, ROUTER)
        for at in (-49, -48, -47.5, -47, -46.5):
            events[3].update(at=NOON/S+at, elapsed=65+at)
            self.assertEqual(check(samples, events)["state"], "inconclusive")
        samples, events = fixture(NOON, ROUTER)
        for kwargs in (dict(rio_upper_ns=NOON-47_250_000_001),
                       dict(ping_start_ns=NOON-47*S+1), dict(rio_lower_ns=NOON-61*S+1)):
            with self.subTest(bounds=kwargs):
                self.assertEqual(check(samples, events, **kwargs)["state"], "inconclusive")

    def test_sample_confounds(self):
        for i, gateways in ((60, []), (66, []), (68, ["fe80::b"]), (14, [str(ROUTER)]),
                            (64, ["on-link"]), (20, [str(ROUTER), "fe80::b"])):
            samples, events = fixture(NOON, ROUTER)
            samples[i]["gateways"] = gateways
            self.assertEqual(check(samples, events)["state"], "inconclusive")

    def test_incomplete(self):
        samples, events = fixture(NOON, ROUTER)
        for table, rows in ((samples, events[:-1]), (samples[:-1], events),
                            (samples, events[:2] + events[3:]), (samples, [None, None]),
                            (samples[:20] + samples[21:], events), ([], []),
                            ([dict(s, interface="en1") for s in samples], [dict(events[0], interface="en1"), *events[1:]]),
                            ([{k: v for k, v in s.items() if k != "interface_index"} for s in samples], events)):
            with self.assertRaises(ValueError):
                check(table, rows)
        for i, change in ((1, dict(gateways=[])), (5, dict(interface_index=6)), (5, dict(sample=False))):
            samples, events = fixture(NOON, ROUTER)
            samples[i].update(change)
            with self.assertRaises(ValueError):
                check(samples, events)
        for i, change in ((0, dict(index=8)), (2, dict(elapsed=10.2)), (-1, dict(at=NOON/S+2, elapsed=67))):
            samples, events = fixture(NOON, ROUTER)
            events[i].update(change)
            with self.assertRaises(ValueError):
                check(samples, events)
        for bounds in (dict(cut_ns=NOON-65*S), dict(cut_ns=NOON-65*S+1), dict(rio_upper_ns=NOON),
                       dict(return_ns=False), dict(ping_end_ns=NOON+3*S)):
            with self.assertRaises(ValueError):
                check(*fixture(NOON, ROUTER), **bounds)


if __name__ == "__main__":
    unittest.main()
