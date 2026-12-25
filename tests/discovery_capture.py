"""Replay actual OT mDNS payloads in synthetic, checksummed Ethernet frames."""
from io import BytesIO
from ipaddress import IPv6Address
from pathlib import Path
from struct import pack
import sys
import unittest
from unittest.mock import patch
import socket

from test_mdns_pcap import frame, header, record
from discovery_trial import GROUP, PHASES, SECOND, QUERY, browse, markers, verify, verify_leases
from mdns_pcap import packets
from mdns_wire import AAAA, KEY, PTR, SRV, TXT, records

ROUTER = IPv6Address("fe80::1")
BROWSER = IPv6Address("fe80::2")


def load(path):
    frames = []
    timeline = []
    address = None
    complete = False
    for line in path.read_text().splitlines():
        if line.startswith("MARK "):
            _, ms, phase = line.split()
            timeline.append(f"{phase} {int(ms)*1000000}")
        if line.startswith("FRAME "):
            _, ms, sender, dns = line.split()
            frames.append((int(ms)*1000000, ROUTER if sender == "router" else BROWSER, GROUP, bytes.fromhex(dns)))
        if line.startswith("OMR "):
            address = IPv6Address(bytes.fromhex(line.split()[1]))
        if line == "PASS  native SRP trial":
            complete = True
    if not complete or not address:
        raise ValueError("incomplete simulation")
    return markers(timeline), frames, address


def capture(frames):
    data = bytearray(header(nano=True))
    for stamp, src, dst, payload in frames:
        sec, frac = divmod(stamp, SECOND)
        data.extend(record(frame(payload, src, dst), frac, sec))
    return data


def studio_goodbyes(address):
    service = b"\x05_demo\x04_udp\x05local\0"
    studio = b"\x06studio" + service
    host = b"\x08lab-node\x05local\0"
    for owner, kind, value in ((service, PTR, studio), (studio, TXT, b"\x03v=3"), (host, AAAA, address.packed),
                               (studio, SRV, pack("!3H", 0, 0, 12347) + host)):
        yield kind, (pack("!6H", 0, 0x8400, 0, 1, 0, 0) + owner
                     + pack("!HHIH", kind, 1 if kind == PTR else 0x8001, 0, len(value)) + value)


def loss_delays(times, frames, peer):
    """Replay the same native trial after dropping successive initial updates."""
    check = unittest.TestCase()
    probe = next(t for t, src, _, p in frames if times[2] <= t < times[3] and src == BROWSER and p == QUERY)
    updates = [i for i, (t, src, _, p) in enumerate(frames) if times[2] <= t < probe and src == ROUTER
               and {SRV, TXT} <= {k for _, k, ttl, _ in records(p) if ttl}]
    check.assertEqual(len(updates), 3)
    delays = []
    for lost in range(len(updates) + 1):
        kept = [f for i, f in enumerate(frames) if i not in updates[:lost]]
        result = verify(packets(BytesIO(capture(kept))), times, ROUTER, BROWSER, peer)
        wire = result["update_wire"]
        check.assertEqual(wire["paired_packets_before_probe"], len(updates) - lost)
        check.assertEqual(wire["both_before_probe"], lost < len(updates))
        check.assertEqual(wire["first_srv_ms"], wire["first_txt_ms"])
        if lost < len(updates):
            check.assertEqual(wire["first_srv_ms"], (frames[updates[lost]][0] - times[2]) / 10**6)
        else:
            check.assertGreater(wire["first_srv_ms"], (probe - times[2]) / 10**6)
        delays.append(wire["first_srv_ms"])
    check.assertTrue(all(a < b for a, b in zip(delays, delays[1:])))
    return delays


def local_edit_boundary(times, frames, peer):
    """Replay a captured old announcement on both sides of the first update."""
    check = unittest.TestCase()
    old = next(payload for t, src, _, payload in frames if times[1] <= t < times[2] and src == ROUTER
               and {SRV, TXT} <= {k for _, k, ttl, _ in records(payload) if ttl})
    first = next(t for t, src, _, payload in frames if times[2] < t < times[3] and src == ROUTER
                 and any(ttl and k in (SRV, TXT) for _, k, ttl, _ in records(payload)))

    def replay(stamp):
        changed = sorted(frames + [(stamp, ROUTER, GROUP, old)], key=lambda item: item[0])
        return verify(packets(BytesIO(capture(changed))), times, ROUTER, BROWSER, peer, local_edit=True)

    original = verify(frames, times, ROUTER, BROWSER, peer)
    check.assertEqual(replay(first - 1)["update_wire"], original["update_wire"])
    for stamp in (first, first + 1):
        with check.assertRaisesRegex(ValueError, "stale"):
            replay(stamp)


def publication_boundary(times, frames, peer, leases):
    check = unittest.TestCase()
    # Drop the unsolicited rename traffic and delay the first browse
    # and its replies together, leaving the renewal browse intact.
    queries = [stamp for stamp, src, _, payload in frames
               if times[4] <= stamp < times[5] and src == BROWSER and payload == QUERY]
    first, second = queries
    answer = next(t for t, src, _, payload in frames if first < t < second and src == ROUTER
                  and any(ttl and kind in (PTR, SRV, TXT) for _, kind, ttl, _ in records(payload)))
    limit = int(leases[0].split()[0]) + 12 * SECOND

    def replay(delay):
        shifted = [(t + delay if first <= t < second else t, src, dst, payload)
                   for t, src, dst, payload in frames if not times[4] <= t < first]
        return verify(packets(BytesIO(capture(shifted))), times, ROUTER, BROWSER, peer, leases=leases)

    check.assertGreaterEqual(replay(limit - answer)["studio"]["renewals"], 1)
    with check.assertRaisesRegex(ValueError, "missing original studio grant"):
        replay(limit - answer + 1)


def expiry_boundary(times, frames, peer, leases):
    """Drop successive native goodbyes without moving the renewal evidence."""
    check = unittest.TestCase()
    goodbye = [i for i, (stamp, src, _, payload) in enumerate(frames)
               if times[5] <= stamp < times[6] and src == ROUTER
               and {PTR, SRV, TXT, AAAA} <= {kind for _, kind, ttl, _ in records(payload) if not ttl}]
    check.assertEqual(len(goodbye), 3)
    stamp, remaining = next(line.split() for line in reversed(leases) if not line.endswith(" deleted"))
    expiry = int(stamp) + int(remaining) * 10**6

    def replay(lost, delay_ns=0):
        retained = [(t + (delay_ns if i == goodbye[-1] else 0), src, dst, payload)
                    for i, (t, src, dst, payload) in enumerate(frames) if i not in goodbye[:lost]]
        return verify(packets(BytesIO(capture(retained))), times, ROUTER, BROWSER, peer, leases=leases)["studio"]

    for lost, offset in enumerate((0, 1, 3)):
        check.assertEqual(frames[goodbye[lost]][0], expiry + offset * SECOND)
        studio = replay(lost)
        check.assertEqual(studio["goodbye_minus_estimated_expiry_ms"], offset * 1000)
        check.assertGreaterEqual(studio["renewals"], 1)
    # The last retransmission is exactly on the inclusive evidence deadline.
    # Once the first two are gone, even a 1 ns capture delay changes the result.
    with check.assertRaisesRegex(ValueError, "PTR goodbye outside lease window"):
        replay(2, 1)
    with check.assertRaisesRegex(ValueError, "missing PTR goodbye"):
        replay(3)


def load_leases(path):
    return [f"{int(ms) * 10**6} {value}" for line in path.read_text().splitlines()
              if line.startswith("LEASE ") for _, ms, value in [line.split()]]


def sweep(build):
    import statistics
    import subprocess
    import tempfile

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trial.log"
        for _ in range(100):
            with path.open("wb") as log:
                subprocess.run([build / "openbr-native-mdns", "--trial"], stdout=log, check=True, timeout=30)
            trial = load(path)
            rows.append(loss_delays(*trial))
            local_edit_boundary(*trial)
            samples = load_leases(path)
            publication_boundary(*trial, samples)
            expiry_boundary(*trial, samples)
    for lost, delays in enumerate(zip(*rows)):
        print(f"lost={lost} first update ms min={min(delays)} median={statistics.median(delays)} max={max(delays)}")
    print("PASS  100 simulated edits with an old announcement before, tied with and after replacement")
    print("PASS  100 simulated rename trials at the 12-second publication boundary")
    print("PASS  100 simulated expiries with 0 to 3 missing goodbyes and a 1 ns late last copy")
    print("PASS  100 simulated service updates with 0 to 3 missing announcements")


class Trial(unittest.TestCase):
    def test_expiry_after_lost_goodbyes(self):
        expiry_boundary(times, frames, peer, leases)

    def test_local_edit_boundary(self):
        local_edit_boundary(times, frames, peer)

    def test_first_ethernet_publication_after_lost_announcements(self):
        publication_boundary(times, frames, peer, leases)

    def test_server_lease(self):
        result = verify(packets(BytesIO(capture(frames))), times, ROUTER, BROWSER, peer, leases=leases)
        studio = result["studio"]
        self.assertGreaterEqual(studio["renewals"], 1)
        self.assertEqual(studio["renewals_observed_after_clear"], 0)
        self.assertEqual(studio["deletion_bracket_ms"], 1000)
        print("Native simulated studio lease", studio)

    def test_original_grant(self):
        # Start at the first renewal, retaining another renewal and all goodbyes.
        index = next(i for i in range(1, len(leases)) if int(leases[i].split()[1]) >
                     int(leases[i - 1].split()[1]))
        for missing in (leases[1:], leases[index:]):
            with self.assertRaisesRegex(ValueError, "missing original studio grant"):
                verify(frames, times, ROUTER, BROWSER, peer, leases=missing)

    def test_renewed_address_after_split_goodbye(self):
        goodbye = next(t for t, src, _, packet in frames if times[5] <= t < times[6] and src == ROUTER
                       and any(k == PTR and not ttl for _, k, ttl, _ in records(packet)))
        bye = dict(studio_goodbyes(peer))[AAAA]
        live = bye.replace(pack("!HHI", AAAA, 0x8001, 0), pack("!HHI", AAAA, 0x8001, 3))
        changed = sorted(frames + [(goodbye - 200000000, ROUTER, GROUP, bye),
                                   (goodbye - 100000000, ROUTER, GROUP, live)])
        with self.assertRaisesRegex(ValueError, "still advertised"):
            verify(changed, times, ROUTER, BROWSER, peer, leases=leases)

    def test_early_goodbye(self):
        # A deregistration immediately after clear can otherwise look like expiry.
        with self.assertRaisesRegex(ValueError, "goodbye outside"):
            verify_leases(leases, times, times[5] + 1)

    def test_partial_goodbyes(self):
        # Split the native compound goodbye into independent responses.
        # A timely PTR must not hide a missing, premature or late record.
        kept = []
        goodbye = None
        for stamp, src, dst, packet in frames:
            if times[5] <= stamp < times[6] and any(k == PTR and not ttl for _, k, ttl, _ in records(packet)):
                goodbye = goodbye or stamp
            else:
                kept.append((stamp, src, dst, packet))
        self.assertIsNotNone(goodbye)
        for kind in (TXT, SRV, AAAA):
            for offset in (None, -10, 1, 10):
                extra = [(goodbye + (offset * SECOND if k == kind else 0), ROUTER, GROUP, packet)
                         for k, packet in studio_goodbyes(peer) if k != kind or offset is not None]
                changed = sorted(kept + extra)
                with self.subTest(kind=kind, offset=offset):
                    if offset == 1:
                        verify(changed, times, ROUTER, BROWSER, peer, leases=leases)
                    else:
                        with self.assertRaisesRegex(ValueError, "studio withdrawal"):
                            verify(changed, times, ROUTER, BROWSER, peer, leases=leases)

    def test_lease_evidence(self):
        first_deleted = next(i for i, line in enumerate(leases) if line.endswith("deleted"))
        early = leases[:first_deleted - 5] + [leases[first_deleted - 5].split()[0] + " deleted"]
        returned = leases + [f"{times[6] - SECOND} 10000"]
        for samples, reason in (([], "missing server deletion"), (leases[1:] + leases, "unordered"),
                                (leases[:2] + leases[3:], "gap"), (early, "deletion outside"),
                                (returned, "returned"), (leases[first_deleted:], "missing live")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                verify_leases(samples, times, times[5] + 1)

    def test_frozen_remaining_lease(self):
        # Elapsed time alone moves the estimated deadline for a stuck timer.
        samples = leases.copy()
        samples[1] = samples[1].split()[0] + " " + samples[0].split()[1]
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            verify_leases(samples, times, times[5] + 1)
        samples = leases.copy()
        for index, offset in ((4, 1200), (5, -1200)):
            stamp, ms = samples[index].split()
            samples[index] = f"{stamp} {int(ms) + offset}"
        with self.assertRaisesRegex(ValueError, "inconsistent lease countdown"):
            verify_leases(samples, times, times[5] + 1)

    def test_late_renewal(self):
        # Two grants before clear and an in-flight renewal observed afterwards.
        clear = times[5]
        samples = []
        for t in range(-200, 191, 10):
            if t == 0:
                t = 1
            expiry = -25 if t < -110 else 65 if t < -20 else 155 if t < 10 else 189
            remaining = (expiry - t) * 1000 if t < expiry else "deleted"
            samples.append(f"{clear + t * SECOND} {remaining}")
        with self.assertRaisesRegex(ValueError, "goodbye outside"):
            verify_leases(samples, times, clear + 155 * SECOND)
        result = verify_leases(samples, times, clear + 189 * SECOND)
        self.assertEqual(result["renewals_observed_after_clear"], 1)

    def test_browser(self):
        with patch("socket.if_nametoindex", return_value=7), patch("socket.socket") as constructor:
            sock = constructor.return_value.__enter__.return_value
            sock.sendto.return_value = len(QUERY)
            with self.assertRaises(ValueError):
                browse("lab", peer)
            constructor.assert_not_called()
            browse("lab", BROWSER)
            sock.bind.assert_called_once_with((str(BROWSER), 5353, 0, 7))
            sock.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, 7)
            sock.setsockopt.assert_any_call(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
            sock.sendto.assert_called_once_with(QUERY, (str(GROUP), 5353, 0, 7))
            self.assertEqual(QUERY, next(f[3] for f in frames if f[1] == BROWSER))

    def test_lost_update_announcements(self):
        delays = loss_delays(times, frames, peer)
        print("Native simulated update, first SRV and TXT ms after losing 0 to 3 announcements", delays)

    def test_full(self):
        result = verify(packets(BytesIO(capture(frames))), times, ROUTER, BROWSER, peer, native_startup=True)
        self.assertEqual(result["answers"]["rename"]["complete_browses"], 2)
        self.assertGreater(result["post_ttl_browse_ms"], 0)
        startup = result["native_start_to_advertisement_ms"]
        self.assertGreater(startup, 0)
        print(f"Native simulation, mDNS start to complete unsolicited advertisement {startup:g} ms, "
              f"first browse to complete answer {result['answers']['on']['first_response_ms']:g} ms")

    def test_startup_requires_unsolicited_publication(self):
        start = times[PHASES.index("on")]
        query = next(t for t, src, _, data in frames if t >= start and src == BROWSER and data == QUERY)
        # Preserve probing and every browse response. A response simultaneous
        # with the browse is also insufficient evidence of an announcement.
        for drop in (True, False):
            changed = []
            for stamp, src, dst, data in frames:
                if start <= stamp < query and src == ROUTER and data[2] & 0x80:
                    if drop:
                        continue
                    stamp = query
                changed.append((stamp, src, dst, data))
            with self.subTest(drop=drop):
                result = verify(changed, times, ROUTER, BROWSER, peer)
                self.assertNotIn("native_start_to_advertisement_ms", result)
                with self.assertRaisesRegex(ValueError, "missing complete unsolicited"):
                    verify(changed, times, ROUTER, BROWSER, peer, native_startup=True)

    def test_control_key_withdrawals(self):
        # The platform test sees two host KEY unregister calls. Check what
        # native mDNS actually sent for the separate full-removal trial.
        host = (b"lab-check", b"local")
        service = (b"control", b"_demo", b"_udp", b"local")
        for phase in ("control", "cleanup"):
            start = times[PHASES.index(phase)]
            stamps = {host: [], service: []}
            for stamp, src, dst, payload in packets(BytesIO(capture(frames))):
                if stamp < start or (phase == "control" and stamp >= times[-1]):
                    continue
                for owner, kind, ttl, _ in records(payload):
                    if kind != KEY or owner not in stamps:
                        continue
                    self.assertEqual((src, dst), (ROUTER, GROUP))
                    self.assertEqual(ttl, 180 if phase == "control" else 0)
                    stamps[owner].append(stamp)
            self.assertEqual(stamps[host], stamps[service])
            self.assertEqual(len(stamps[host]), 3)
            self.assertEqual(len(set(stamps[host])), 3)

    def test_gaps(self):
        for i, phase in enumerate(PHASES):
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                subset = [f for f in frames if f[0] < times[i] or
                          (i+1 < len(times) and f[0] >= times[i+1])]
                verify(subset, times, ROUTER, BROWSER, peer)

    def test_stale(self):
        answer = next(f for f in frames if f[1] == ROUTER and b"v=1" in f[3] and f[3][2] & 128)
        for i in (0, 2, 3, 4, 5, 6, 7):
            with self.subTest(phase=PHASES[i]), self.assertRaisesRegex(ValueError, "stale|before|still advertised"):
                verify(sorted(frames + [(times[i]+1, *answer[1:])]), times, ROUTER, BROWSER, peer)
        with self.assertRaisesRegex(ValueError, "conflicting source"):
            verify(sorted(frames + [(answer[0], BROWSER, *answer[2:])]), times, ROUTER, BROWSER, peer)
        with self.assertRaisesRegex(ValueError, "stale"):
            verify(frames, times, ROUTER, BROWSER, IPv6Address("fd00::1"))

    def test_bad_capture(self):
        with self.assertRaisesRegex(ValueError, "partial"):
            verify(packets(BytesIO(capture(frames) + b"x")), times, ROUTER, BROWSER, peer)
        with self.assertRaises(ValueError):
            markers(["off 10", "update 20"])
        with self.assertRaises(ValueError):
            markers(["off 10", "on 10"])

    def test_expired_service_cannot_return(self):
        answer = next(f for f in frames if f[1] == ROUTER and b"v=3" in f[3] and f[3][2] & 128)
        with self.assertRaisesRegex(ValueError, "still advertised"):
            verify(sorted(frames + [(times[6]-SECOND, *answer[1:])]), times, ROUTER, BROWSER, peer)

    def test_announcement_alone_cannot_pass(self):
        only_announcements = [f for f in frames if not (times[2] <= f[0] < times[3] and f[1] == BROWSER)]
        with self.assertRaisesRegex(ValueError, "update: incomplete"):
            verify(only_announcements, times, ROUTER, BROWSER, peer)

    def test_early_probe(self):
        changed = [(times[5]+165*SECOND if src == BROWSER and times[5] < t < times[6] else t,
                    src, dst, data) for t, src, dst, data in frames]
        with self.assertRaisesRegex(ValueError, "post-TTL"):
            verify(sorted(changed), times, ROUTER, BROWSER, peer)

    def test_earlier_records_can_outlive_studio(self):
        bench = b"\x05bench\x05_demo\x04_udp\x05local\0"
        host = b"\x08lab-node\x05local\0"
        for phase, owner, kind, value in (("on", bench, TXT, b"\x03v=1"),
                                          ("update", bench, TXT, b"\x03v=2"),
                                          ("remove", host, AAAA, peer.packed)):
            # This unsolicited refresh remains cacheable through the final
            # quiet probe even if the observer sees a subsequent goodbye.
            response = (pack("!6H", 0, 0x8400, 0, 1, 0, 0) + owner
                        + pack("!HHIH", kind, 0x8001, 3600, len(value)) + value)
            extra = (times[PHASES.index(phase)] + SECOND, ROUTER, GROUP, response)
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, "post-TTL"):
                verify(packets(BytesIO(capture(sorted(frames + [extra])))), times, ROUTER, BROWSER, peer)

    def test_update_response_tied_with_query(self):
        start, end = times[2:4]
        query = next(t for t, src, _, data in frames if start <= t < end and src == BROWSER and data == QUERY)
        changed = [(query if src == ROUTER and query < t < end else t, src, dst, data)
                   for t, src, dst, data in frames]
        with self.assertRaisesRegex(ValueError, "update: incomplete"):
            verify(changed, times, ROUTER, BROWSER, peer)

    def test_quiet_probe_tied_with_goodbye(self):
        start, end = times[5:7]
        query = next(t for t, src, _, data in frames if start <= t < end and src == BROWSER and data == QUERY)
        changed = [(query if src == ROUTER and start <= t < query else t, src, dst, data)
                   for t, src, dst, data in frames]
        with self.assertRaisesRegex(ValueError, "post-TTL"):
            verify(changed, times, ROUTER, BROWSER, peer)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--sweep":
        sweep(Path(sys.argv[2]))
        sys.exit()
    path = Path(sys.argv.pop(1))
    times, frames, peer = load(path)
    leases = load_leases(path)
    unittest.main()
