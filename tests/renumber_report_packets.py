"""Synthetic sleepy-child report on the wire between two OLD probes."""
from ipaddress import IPv6Address
import unittest

from renumber_second_packets import START, bounded
from renumber_wired_packets import A, B, HOST, LAN, MS, NEXT, PRIOR, packet
from test_mdns_pcap import frame
from renumber_report import verify_report


def datagram(src=PRIOR, dst=HOST, ports=(5540, 49153), hops=62, data=b"\x5a", gateway=A, receiver=LAN):
    return receiver + gateway + frame(data, src, dst, ports, hops)[12:]


def trial(allowed, *, sent=314000, router=314005, host=None):
    frames, output, _ = bounded()
    if host is None:
        host = router if allowed else -1
    if allowed:
        frames.insert(-2, (START + router * MS, datagram()))
    output += (f"report_trace=end seen=1 admitted={int(allowed)} first_us={(router - sent) * 1000} "
               "elapsed_us=1000000 conflict=0\n")
    output += f"report sent_ms={sent} router_ms={router} host_ms={host} allowed={int(allowed)}\n"
    return frames, output


class Report(unittest.TestCase):
    def reject(self, frames, output, allowed=True):
        with self.assertRaises((AssertionError, ValueError)):
            verify_report(frames, START, PRIOR, output, allowed)

    def test_report_latency_is_time_to_router(self):
        for allowed in (False, True):
            for delay in (0, 5, 999):
                with self.subTest(allowed=allowed, delay=delay):
                    frames, output = trial(allowed, router=314000 + delay, host=314999 if allowed else -1)
                    self.assertEqual(verify_report(frames, START, PRIOR, output, allowed), delay)
                    self.reject(frames, output, not allowed)

    def test_report_timing_and_log(self):
        for allowed in (False, True):
            for args in (dict(sent=313999), dict(sent=314001), dict(router=313999), dict(router=315000)):
                with self.subTest(allowed=allowed, args=args):
                    self.reject(*trial(allowed, **args), allowed)
            frames, output = trial(allowed)
            lines = output.splitlines(True)
            self.reject(frames, "".join(lines[:-1]), allowed)
            self.reject(frames, output + lines[-1], allowed)
        self.reject(*trial(False, host=314005), False)
        for host in (-1, 314004, 315000):
            self.reject(*trial(True, host=host))
        frames, output = trial(True, host=314006)
        self.reject(frames, output.replace("router_ms=314005", "router_ms=314006"))

    def test_capture_precision(self):
        frames, output = trial(True)
        stamp, raw = frames[-3]
        frames[-3] = stamp + MS - 1, raw
        self.assertEqual(verify_report(frames, START, PRIOR, output, True), 5)
        for skew in (-1, MS):
            frames[-3] = stamp + skew, raw
            self.reject(frames, output)

    def test_trace_matches_router_observation(self):
        for allowed in (False, True):
            frames, output = trial(allowed)
            trace, = [line for line in output.splitlines(True) if line.startswith("report_trace=")]
            for invalid in ("", trace * 2, trace.replace("end", "start"),
                            trace.replace("seen=1", "seen=2"),
                            trace.replace(f"admitted={int(allowed)}", f"admitted={int(not allowed)}"),
                            trace.replace("first_us=5000", "first_us=5001"),
                            trace.replace("elapsed_us=1000000", "elapsed_us=999999"),
                            trace.replace("conflict=0", "conflict=1")):
                with self.subTest(allowed=allowed, invalid=invalid):
                    self.reject(frames, output.replace(trace, invalid), allowed)

    def test_permission_and_packet_count(self):
        frames, granted = trial(True)
        silent, denied = trial(False)
        self.reject(silent, granted)
        self.reject(frames, denied, False)
        self.reject(frames[:-2] + frames[-3:], granted)
        extra = (START + 315500 * MS, datagram())
        self.reject(frames + [extra], granted)
        self.reject(silent + [extra], denied, False)

    def test_report_bracketed_by_old_requests(self):
        frames, output = trial(True)
        for index, ident in ((-4, 11), (-2, 12)):
            stamp, request = frames[index]
            for replacement in ((stamp + MS, request), (stamp, packet(ident, NEXT))):
                changed = frames.copy()
                changed[index] = replacement
                self.reject(changed, output)
            self.reject(frames[:index] + frames[index+1:], output)

    def test_datagram_binding(self):
        frames, output = trial(True)
        stamp, raw = frames[-3]
        for bad in (datagram(src=NEXT), datagram(dst=IPv6Address("fd33::2")),
                    datagram(ports=(5541, 49153)), datagram(ports=(5540, 49152)),
                    datagram(hops=63), datagram(data=b"\x5b"), datagram(data=b"\x5a\x00"),
                    datagram(gateway=B), datagram(receiver=A), raw[:60] + b"\x00\x00" + raw[62:],
                    raw[:60] + bytes([raw[60] ^ 1]) + raw[61:], raw[:-1], raw[:-1] + b"\xff"):
            with self.subTest(raw=bad):
                self.reject(frames[:-3] + [(stamp, bad)] + frames[-2:], output)


if __name__ == "__main__":
    unittest.main()
