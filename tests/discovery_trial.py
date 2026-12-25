"""Offline physical discovery trial using a synthetic Ethernet capture."""
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
import runpy
from struct import pack
import subprocess
import sys
import tempfile
import unittest

from test_mdns_pcap import frame, header, record
import discovery_trial as trial
from mdns_wire import AAAA, PTR, SRV, TXT

ROUTER = IPv6Address("fe80::1")
BROWSER = IPv6Address("fe80::2")
PEER = IPv6Address("fd00:1::42")
TIMES = [s * trial.SECOND for s in (1, 13, 18, 23, 27, 220, 230, 236)]


def name(labels):
    return b"".join(bytes([len(label)]) + label for label in labels) + b"\0"


def response(version, goodbye=False, *, kinds=(PTR, SRV, TXT, AAAA), ttl=None, flush=True):
    instance = (trial.INSTANCES[version - 1],) + trial.SERVICE
    host = trial.CHECK if version == 4 else trial.HOST
    records = [(trial.SERVICE, PTR, name(instance))]
    if not goodbye:
        records.extend([(instance, SRV, pack("!3H", 0, 0, 12344 + version) + name(host)),
                        (instance, TXT, b"\x03v=" + str(version).encode()),
                        (host, AAAA, PEER.packed)])
    records = [r for r in records if r[1] in kinds]
    if ttl is None:
        ttl = 0 if goodbye else (6 if version == 1 else 3)
    return pack("!6H", 0, 0x8400, 0, len(records), 0, 0) + b"".join(
        name(owner) + pack("!HHIH", kind, 0x8001 if flush and kind != PTR else 1, ttl, len(data)) + data
        for owner, kind, data in records)


def capture(change, extra=()):
    data = bytearray(header())
    events = [(2, trial.QUERY), (24, response(2, True)), (221, response(3, True)),
              (224, trial.QUERY), (237, response(4, True))]
    for t, version in ((14, 1), (19, 2), (28, 3), (214, 3), (231, 4)):
        events.extend([(t, trial.QUERY), (t + 1, response(version))])
    events.extend(extra)
    for t, packet in sorted(events, key=lambda event: event[0]):
        source = BROWSER if packet == trial.QUERY else ROUTER
        raw = bytearray(frame(packet, source, trial.GROUP, tags=(0x8100,)))
        raw[11] = source.packed[-1]
        change(raw, t, source)
        data.extend(record(raw, sec=t))
    return BytesIO(data)


class Disabled(unittest.TestCase):
    def setUp(self):
        status = """srp state=running owned=1 port=53531 mode=unicast hosts=1 services=1
dnssd_success=4 dnssd_srp=4 dnssd_name_error=0 dnssd_failure=0
mdns enabled=0 owned=0 bound=0 listening=0 tx_multicast=0 tx_unicast=0 tx_dropped=0 rx=0 rx_dropped=0 open_failed=0
mdns_lwip bound=0 open=0 socket=0 opened=0 open_failed=0 tx=0 tx_dropped=0 rx=0 rx_dropped=0 stale=0 stops=0 released=1
mdns_required=0"""
        reply = runpy.run_path(str(Path(__file__).with_name("studio_service.py")))["reply"]

        def bench(ms):
            return reply(ms, PEER).replace("studio.", "bench.").replace("12347", "12345").replace("v=33", "v=31")

        self.rows = []
        for ms, answer in ((1100, status), (1500, bench(170000)), (12000, bench(159500)),
                           (12500, status.replace("=4", "=7"))):
            start = ms * 10**6
            end = start + 100_000_000
            self.rows.append(dict(command="lab srp status" if answer.startswith("srp ") else "ot srp server service",
                                  reply=answer, start_ns=start, end_ns=end, start_mono_ns=start, end_mono_ns=end))

    def replay(self, rows):
        return trial.verify_capture(capture(lambda *_: None), TIMES, ROUTER, BROWSER, PEER,
                                    off_lines=map(json.dumps, rows))

    def test_off_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            markers, pcap, log = (Path(tmp) / name for name in ("times", "trial.pcap", "off.jsonl"))
            markers.write_text("".join(f"{p} {t}\n" for p, t in zip(trial.PHASES, TIMES)))
            pcap.write_bytes(capture(lambda *_: None).getvalue())
            log.write_text("".join(json.dumps(row) + "\n" for row in self.rows))
            command = [sys.executable, trial.__file__, "check", markers, pcap, str(ROUTER), str(BROWSER), str(PEER)]
            self.assertNotIn("off", json.loads(subprocess.check_output(command)))
            result = subprocess.check_output(command + ["--off-log", log], text=True)
            self.assertNotIn(str(PEER), result)
            self.assertEqual(json.loads(result)["off"], dict(verified_server_exchanges=2,
                             verified_status_exchanges=2, quiet_ms=10000))

    def test_disabled_lease_deadlines(self):
        def closing(lease, key):
            rows = self.rows.copy()
            rows[2] = dict(rows[2], reply=rows[2]["reply"].replace("159.500", lease).replace("879.500", key))
            return self.replay(rows)

        for lease, key in (("1.500", "721.500"), ("168.000", "888.000")):
            with self.subTest(lease=lease), self.assertRaisesRegex(ValueError, "lease deadline"):
                closing(lease, key)
        closing("179.000", "899.000")

    def test_wrong_session_or_service(self):
        for i, old, new in ((0, "services=1", "services=0"), (3, "opened=0", "opened=1"),
                            (3, "released=1", "released=0"), (3, "53531", "53532"),
                            (3, "tx=0", "tx=1"), (3, "tx_unicast=0", "tx_unicast=1"),
                            (1, "v=31", "v=32"), (2, "12345", "12346"),
                            (2, str(PEER), "fd00:1::43"), (1, "false", "true")):
            rows = self.rows.copy()
            rows[i] = dict(rows[i], reply=rows[i]["reply"].replace(old, new))
            with self.subTest(field=old), self.assertRaises(ValueError):
                self.replay(rows)
        row = self.rows[1]
        row["reply"] = row["reply"].replace("170.000", "10.600").replace("890.000", "730.600")
        with self.assertRaisesRegex(ValueError, "does not cover"):
            self.replay(self.rows)

    def test_missing_or_late_observations(self):
        for rows in (self.rows[:-1], self.rows + self.rows[-1:], self.rows[::-1]):
            with self.assertRaises(ValueError):
                self.replay(rows)
        for i, offset in ((0, -100_000_000), (1, 400_000_000), (2, -1), (3, 400_000_000)):
            rows = self.rows.copy()
            rows[i] = {k: v + offset if k.endswith("_ns") else v for k, v in rows[i].items()}
            with self.subTest(index=i), self.assertRaisesRegex(ValueError, "bracket"):
                self.replay(rows)


class Trial(unittest.TestCase):
    def check(self, change, extra=()):
        return trial.verify_capture(capture(change, extra), TIMES, ROUTER, BROWSER, PEER)

    def test_update_before_expiry(self):
        # The reply at 20 s refreshes all four records. It cannot repair
        # a gap or an expiry tied with that very same packet.
        for kind in (PTR, SRV, TXT, AAAA):
            for ttl in (3, 4):
                with self.subTest(kind=kind, ttl=ttl), self.assertRaisesRegex(ValueError, "expired bench"):
                    self.check(lambda *_: None, [(16, response(1, kinds=(kind,), ttl=ttl))])
        # Even a late v1 refresh before the update marker cannot mask expiry.
        with self.assertRaisesRegex(ValueError, "expired bench"):
            self.check(lambda *_: None, [(16, response(1, ttl=1)), (17, response(1))])

    def test_endpoint_selection(self):
        for priority, weight in ((99, 0), (0, 77)):
            for when, version, ttl in ((18, 2, 6), (21, 2, 6), (21, 1, 0)):
                port = 12344 + version
                raw = response(version, kinds=(SRV,), ttl=ttl)
                changed = raw.replace(pack("!3H", 0, 0, port), pack("!3H", priority, weight, port))
                with self.subTest(when=when, version=version, priority=priority), self.assertRaisesRegex(
                        ValueError, "SRV priority or weight"):
                    self.check(lambda *_: None, [(when, changed)])
                self.check(lambda *_: None, [(when, changed.replace(b"bench", b"other"))])

    def test_refresh_during_local_edit(self):
        # The physical marker precedes two CLI commands. The old server
        # record can refresh until the new data or the first probe arrives.
        times = TIMES.copy()
        times[2] -= 1_000_000
        def check(extra):
            return trial.verify_capture(capture(lambda *_: None, extra), times, ROUTER, BROWSER, PEER)

        report = check([(18, response(1))])
        self.assertEqual(report["update_wire"]["first_srv_ms"], 2001)
        for mixed in (response(2).replace(b"v=2", b"v=1"), response(1).replace(b"v=1", b"v=2")):
            with self.assertRaisesRegex(ValueError, "stale"):
                check([(18, mixed)])
        for kind in (SRV, TXT):
            old = response(1, kinds=(kind,))
            new = response(2, kinds=(kind,))
            for events in ([(18, old), (18, new)], [(18, new), (18, old)],
                           [(19, old)], [(20, old)], [(21, old)]):
                with self.subTest(kind=kind, events=events), self.assertRaisesRegex(ValueError, "stale"):
                    check(events)
            with self.assertRaisesRegex(ValueError, "expired bench"):
                check([(18, response(1, kinds=(kind,), ttl=2))])

    def test_wire_update_timing(self):
        for srv, txt in ((18, 19), (19, 18), (18, 18)):
            updates = [(srv, response(2, kinds=(SRV,))), (txt, response(2, kinds=(TXT,)))]
            report = self.check(lambda *_: None, updates)["update_wire"]
            self.assertEqual(report, {"first_srv_ms": (srv - 18) * 1000, "first_txt_ms": (txt - 18) * 1000,
                                      "both_before_probe": max(srv, txt) < 19, "paired_packets_before_probe": 0})

    def test_first_replacements(self):
        for kind in (SRV, TXT):
            # Either change can be announced first, before the complete
            # browse response. That response cannot fix a missing flush.
            first = [(18, response(2, kinds=(kind,)))]
            self.check(lambda *_: None, first)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "cache flush"):
                self.check(lambda *_: None, [(18, response(2, kinds=(kind,), flush=False))])
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "withdrawal"):
                self.check(lambda *_: None, [(18, response(1, kinds=(kind,), ttl=0))])
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "expired bench"):
                self.check(lambda *_: None, [(18, response(2, kinds=(kind,), ttl=2))])

    def test_continuity_through_update_browse(self):
        # Both new values arrived at 18 s. They and the unchanged records
        # must remain live until the first fresh answer completes at 20 s.
        for kind in (PTR, SRV, TXT, AAAA):
            others = tuple(k for k in (SRV, TXT) if k != kind)
            for ttl in (1, 2):
                with self.subTest(kind=kind, ttl=ttl), self.assertRaisesRegex(ValueError, "expired bench"):
                    self.check(lambda *_: None, [(18, response(2, kinds=others)),
                                                  (18, response(2, kinds=(kind,), ttl=ttl))])
        self.check(lambda *_: None, [(18, response(2, ttl=2)), (19, response(2, ttl=3))])

    def test_tied_first_replacements(self):
        for kind in (SRV, TXT):
            new = response(2, kinds=(kind,))
            old = response(1, kinds=(kind,), ttl=0)
            unflushed = response(2, kinds=(kind,), flush=False)
            for conflict, reason in ((old, "withdrawal"), (unflushed, "cache flush")):
                for packets in ((new, conflict), (conflict, new)):
                    with self.subTest(kind=kind, reason=reason), self.assertRaisesRegex(ValueError, reason):
                        self.check(lambda *_: None, [(18, packet) for packet in packets])
            # A single response can retire and replace a value atomically.
            for first, second in ((old, new), (new, old)):
                both = pack("!6H", 0, 0x8400, 0, 2, 0, 0) + first[12:] + second[12:]
                self.check(lambda *_: None, [(18, both)])
            self.check(lambda *_: None, [(18, new), (18, new), (19, unflushed)])

    def test_each_live_probe_requires_its_own_answer(self):
        # The update already succeeded once. A second probe still needs
        # a complete answer, even if withdrawal immediately follows.
        for phase, when in (("update", 21), ("rename", 32), ("control", 233)):
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, phase + ": incomplete"):
                self.check(lambda *_: None, [(when, trial.QUERY)])
        # A PTR-only refresh cannot borrow the earlier SRV/TXT/AAAA.
        instance = (b"bench",) + trial.SERVICE
        data = name(instance)
        ptr = (pack("!6H", 0, 0x8400, 0, 1, 0, 0) + name(trial.SERVICE)
               + pack("!HHIH", PTR, 1, 3, len(data)) + data)
        with self.assertRaisesRegex(ValueError, "update: incomplete"):
            self.check(lambda *_: None, [(21, trial.QUERY), (22, ptr)])
        report = self.check(lambda *_: None, [(21, trial.QUERY), (22, response(2))])
        self.assertEqual(report["answers"]["update"]["complete_browses"], 2)

    def test_priority_does_not_change_the_vlan(self):
        def prioritize(raw, t, source):
            if source == BROWSER:
                raw[14] |= 0xe0

        self.assertEqual(self.check(prioritize)["answers"]["rename"]["complete_browses"], 2)

    def test_tied_live_queries_cannot_share_an_answer(self):
        # A second request in the same capture tick must not disappear
        # into the first request's evidence.
        for phase, stamp in (("on", 14), ("update", 19), ("rename", 214), ("control", 231)):
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, phase + ": ambiguous"):
                self.check(lambda *_: None, [(stamp, trial.QUERY)])

    def test_tied_refreshes_must_agree(self):
        # A repeated observation of identical records is harmless. Different
        # TTLs for the same data leave the cache deadline ambiguous.
        reply = response(2)
        self.check(lambda *_: None, [(20, reply)])
        changed = reply.replace(pack("!HHI", PTR, 1, 3), pack("!HHI", PTR, 1, 4), 1)
        with self.assertRaisesRegex(ValueError, "update: conflicting"):
            self.check(lambda *_: None, [(20, changed)])

    def test_original_grant_must_overlap_first_publication(self):
        second = trial.SECOND
        times = [s * second for s in (1, 2, 3, 4, 26, 410, 710, 720)]
        samples = []
        for stamp in range(28, 568, 10):
            grant = max(t for t in (27, 117, 207, 297, 387) if t <= stamp)
            samples.append(f"{stamp * second} {(grant + 180 - stamp) * 1000}")
        samples.append(f"{567 * second} deleted")

        def replay(first):
            return trial.verify_leases(samples, times, 567 * second, first_positive=first)

        replay(40 * second)
        # The original grant expired at 207 s. Later renewals cannot
        # establish publication on Ethernet during that first grant.
        for first in (40 * second + 1, 207 * second, 215 * second):
            with self.subTest(first=first), self.assertRaisesRegex(ValueError, "missing original studio grant"):
                replay(first)

        # Even within the twelve-second sampling window, publication
        # at the first expiry cannot prove the original grant was seen.
        samples = [f"{198 * second} 9000"]
        for stamp in range(208, 568, 10):
            grant = max(t for t in (206, 297, 387) if t <= stamp)
            samples.append(f"{stamp * second} {(grant + 180 - stamp) * 1000}")
        samples.append(f"{567 * second} deleted")
        replay(205 * second)
        with self.assertRaisesRegex(ValueError, "missing original studio grant"):
            replay(207 * second)
        samples.insert(1, f"{199 * second} 7000")
        replay(206 * second - 1)
        with self.assertRaisesRegex(ValueError, "missing original studio grant"):
            replay(206 * second)

    def test_original_countdown_tightens_publication_bound(self):
        second = trial.SECOND
        times = [s * second for s in (1, 2, 3, 4, 26, 410, 710, 720)]

        def replay(delay_ns):
            samples = []
            for stamp in range(29, 567, 10):
                grant = max(t for t in (28, 117, 207, 297, 387) if t <= stamp)
                completed = stamp * second + (delay_ns if stamp == 39 else 0)
                samples.append(f"{completed} {(grant + 180 - stamp) * 1000}")
            samples.append(f"{567 * second} deleted")
            return trial.verify_leases(samples, times, 567 * second, first_positive=27 * second)

        # The first observation projects a grant at 28 s. A later sample
        # can put the same grant beyond the 1.25 s allowance for publication.
        replay(250_000_000)
        with self.assertRaisesRegex(ValueError, "missing original studio grant"):
            replay(250_000_001)

    def test_delayed_sample_cannot_extend_renewal_window(self):
        second = trial.SECOND
        times = [s * second for s in (1, 2, 3, 4, 10, 205, 710, 720)]

        def replay(grant_ms, delay_ms=0):
            samples = [f"{s * second} {(190-s)*1000}" for s in range(11, 181, 10)]
            # Read at 181 s, completed at 182 s. The projected expiry
            # moves from 190 to 191 s without a new grant.
            samples.append(f"{182 * second} 9000")
            expiry = grant_ms + 180000
            for ms in range(grant_ms, expiry, 10000):
                completed = ms + (delay_ms if ms == grant_ms + 10000 else 0)
                samples.append(f"{completed * 10**6} {expiry - ms}")
            samples.append(f"{expiry * 10**6} deleted")
            return trial.verify_leases(samples, times, expiry * 10**6, first_positive=11 * second)

        self.assertEqual(replay(191250)["renewals"], 1)
        # A later countdown can also move the inferred grant outside the allowance.
        for grant_ms, delay in ((191251, 0), (192000, 0), (191250, 1)):
            with self.subTest(grant_ms=grant_ms, delay=delay), self.assertRaisesRegex(
                    ValueError, "renewal after observed expiry"):
                replay(grant_ms, delay)

    def test_late_grants(self):
        times = [s * trial.SECOND for s in (1, 2, 3, 4, 10, 205, 710, 720)]

        def replay(grants):
            expiry = grants[-1] + 180
            samples = []
            for stamp in range(11, expiry, 10):
                grant = max(t for t in grants if t <= stamp)
                samples.append(f"{stamp * trial.SECOND} {(grant + 180 - stamp) * 1000}")
            samples.append(f"{expiry * trial.SECOND} deleted")
            return trial.verify_leases(samples, times, expiry * trial.SECOND)

        # The sample at 211 s first sees a grant made before clear. Do not
        # charge that against the one update still in flight at clear.
        self.assertEqual(replay([10, 100, 204, 215])["renewals_observed_after_clear"], 2)
        self.assertEqual(replay([10, 100, 218])["renewals_observed_after_clear"], 1)
        for late in (219, 265):
            with self.assertRaisesRegex(ValueError, "outside clear observation window"):
                replay([10, 100, late])
        with self.assertRaisesRegex(ValueError, "repeated grants"):
            replay([10, 100, 190, 280, 370, 460])

    def test_later_sample_disambiguates_first_post_clear_grant(self):
        times = [s * trial.SECOND for s in (1, 2, 3, 4, 10, 205, 710, 720)]

        def replay(delay_ms):
            samples = []
            for stamp in range(11, 477, 10):
                grant_ms = max(g for g in (10000, 100000, 206200, 296200) if g <= stamp * 1000)
                remaining = grant_ms + 180000 - stamp * 1000
                completed = stamp * trial.SECOND + (delay_ms * 10**6 if stamp == 221 else 0)
                samples.append(f"{completed} {remaining}")
            expiry = 476200 * 10**6
            samples.append(f"{expiry} deleted")
            return trial.verify_leases(samples, times, expiry)

        # The first observed grant projects to clear + 1.2 s, inside
        # the 1.25 s allowance. A later reply for the very same grant
        # projects to +1.4 s. Even after subtracting all uncertainty,
        # both this grant and the one at 296.2 s occurred after clear.
        # The later grant is outside the allowed window even if the
        # first grant cannot be distinguished from one before clear.
        with self.assertRaisesRegex(ValueError, "outside clear observation window"):
            replay(0)
        with self.assertRaisesRegex(ValueError, "repeated grants"):
            replay(200)

    def test_two_addresses_one_mac(self):
        with self.assertRaisesRegex(ValueError, "shared Ethernet source"):
            self.check(lambda raw, t, src: raw.__setitem__(11, 1))

    def test_queries_and_replies_on_separate_links(self):
        def different_vlan(raw, t, source):
            if source == BROWSER:
                raw[15] += 1

        with self.assertRaisesRegex(ValueError, "mixed IPv6 VLANs"):
            self.check(different_vlan)

    def test_same_link_local_address_from_two_macs(self):
        for t in (19, 20):  # browser, router
            def duplicate(raw, stamp, source):
                if stamp == t:
                    raw[11] = 3

            with self.subTest(t=t), self.assertRaisesRegex(ValueError, "Ethernet source"):
                self.check(duplicate)

    def test_reply_sent_to_wrong_group_mac(self):
        def wrong_destination(raw, t, source):
            if t == 20:
                raw[5] ^= 1

        with self.assertRaisesRegex(ValueError, "multicast destination"):
            self.check(wrong_destination)


if __name__ == "__main__":
    unittest.main()
