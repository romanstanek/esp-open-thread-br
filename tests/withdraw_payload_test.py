"""Offline withdrawal deadline controls with synthetic Nexus output."""
import unittest
import re
from unittest.mock import Mock

from withdraw_payload import END, check, compare_deadlines


def transcript(delay, primary, retry=None, *, following=20):
    """Vary the 150 s primary and its retry. Both requests reach the peer."""
    mode = f"stop-retry-{delay}" if delay else "stop-now"
    lines = [
        "withdraw_payload bytes=1232",
        "manager initial survivor=0400 failed=0800 selected=0400",
        "start gap_s=45 timeout_s=30 age_s=5 tick_ms=100000",
        "promotion ms=36000 original=1",
        "timeout leader_s=120 survivor_s=30 peer_s=120 dataset_unchanged=1",
        "leader_omr=shared", "router_a ms=130000", "gate ms=133000 running=1 role=3",
        "router_peer ms=140000",
        *(f"mapping id={i} child=1025 peer=3072 a=3072 b=3072" for i in range(141, 144)),
        f"prepare mode={mode} ms=150000 via=A", "withdraw ms=150000 via=A",
    ]
    for i in range(END):
        via = "A" if i >= 149 else "B"
        lines.append(f"return_probe id={i+1} ingress={via} admit=1 witness={int(i == 149)}")
        elapsed = {150: primary, 151: following}.get(i, 20)
        arrival = i*1000 + elapsed if elapsed else 0
        lines.append(f"transit id={i+1} arrival_ms={arrival} via={via if elapsed else '-'} peer_ms={i*1000+10}")
    if delay:
        lines.append(f"retry delay_ms={delay} attempts={int(retry is not None)}")
    if retry is not None:
        arrival = 150000 + retry if retry else 0
        lines.extend([f"retry_route id={END+1} peer=3072 survivor=1024 link=1 hop=3072",
                      f"resend id={END+1} ms={150000+delay} ingress=A a=3072 b=3072",
                      f"repeat id={END+1} parent=151 arrival_ms={arrival} via={'A' if retry else '-'} "
                      f"peer_ms={150000+delay+10}"])
    missed = int(not primary) + int(not following)
    lines.append("qualification checked=1 router_ms=130000 qualified_ms=133000 installed_ms=147000 "
                 f"published_ms=149000 committed_ms=150000 first_ms=149020 denied=0 missed={missed} "
                 f"via_a={END-149-missed} via_b=0 retries=0,0,0")
    return "\n".join(lines)


def replay(text, delay=0, control=None, *, change=None, size=1232, mode=None):
    log = Mock()
    text += "\nwithdraw_phase us=0"
    for rid, arrival, peer in re.findall(r"^(?:transit|repeat) id=(\d+) .*?arrival_ms=(\d+) via=. peer_ms=(-?\d+)", text, re.M):
        for field, ms in (("arrival", arrival), ("peer", peer)):
            if int(ms) > 0:
                text += f"\nwithdraw_time id={rid} {field}_us={int(ms)*1000}"
    log.read_text.return_value = text if change is None else change(text)
    return check(log, size, mode or (f"stop-retry-{delay}" if delay else "stop-now"), control)


def mixed(order, mode):
    """Two consecutive losses. Both retries have opposite ID parity to their parent."""
    odd, even = (0, 1232) if order == "small-first" else (1232, 0)
    fixed = {"stop-now": 0, "stop-retry-500": 500, "stop-retry-900": 900}
    delays = (fixed[mode],) * 2 if mode in fixed else ((900, 500) if not odd else (500, 900))
    text = transcript(0, 0, following=0).replace("bytes=1232", f"bytes={order}").replace(
        "prepare mode=stop-now", f"prepare mode={mode}")
    lines = []
    for line in text.splitlines():
        lines.append(line)
        if not line.startswith("return_probe "):
            continue
        rid = int(line.split()[1][3:])
        size = odd if rid % 2 else even
        lines.append(f"withdraw_frame id={rid} bytes={size}")
        if mode == "stop-now" or rid not in (151, 152):
            continue
        extra = END + rid - 150
        sent = (rid-1)*1000 + delays[rid-151]
        lines.extend([f"retry_route id={extra} peer=3072 survivor=1024 link=1 hop=3072",
                      f"resend id={extra} ms={sent} ingress=A a=3072 b=3072",
                      f"withdraw_frame id={extra} bytes={size}",
                      f"repeat id={extra} parent={rid} arrival_ms={sent+20} via=A peer_ms={sent+10}"])
    if mode != "stop-now":
        lines.append(f"retry delay_ms={fixed.get(mode, 0)} attempts=2")
    return "\n".join(lines)


class MixedRetry(unittest.TestCase):
    def test_matched_deadlines(self):
        def arm(on_time, attempts=3):
            return dict(attempts=attempts, first_on_time=on_time), []

        trial = [arm(1), arm(2), arm(3), arm(2)]
        changes = dict(compare_deadlines([trial]))
        self.assertEqual(changes["stop-now"], {"fewer": 1})
        self.assertEqual(changes["stop-retry-500"], {"equal": 1})
        self.assertEqual(changes["stop-retry-900"], {"more": 1})
        with self.assertRaises(RuntimeError):
            list(compare_deadlines([trial[:-1] + [arm(2, 4)]]))

    def test_both_payload_orders(self):
        for order, adaptive in (("small-first", [920, 520]), ("large-first", [520, 920])):
            control, base, _ = replay(mixed(order, "stop-now"), size=order)
            self.assertEqual(base["first_missing"], 2)
            for mode, expected in (("stop-retry-500", [520, 520]), ("stop-retry-900", [920, 920]),
                                   ("stop-adaptive", adaptive)):
                with self.subTest(order=order, mode=mode):
                    _, counts, times = replay(mixed(order, mode), control=control, size=order, mode=mode)
                    self.assertEqual(times, expected)
                    self.assertEqual(counts["rescued"], 2)
                    self.assertEqual(counts["first_missing"], 0)
                    for size in (0, 1232):
                        attempts = 68 if (size == 0) == (order == "small-first") else 67
                        self.assertEqual(counts[f"size_{size}_attempts"], attempts)
                        self.assertEqual(counts[f"size_{size}_first_on_time"], attempts)
                        self.assertEqual(counts[f"size_{size}_rescued"], 1)

    def test_malformed_mixed_evidence(self):
        order, mode = "small-first", "stop-adaptive"
        control = replay(mixed(order, "stop-now"), size=order)[0]
        text = mixed(order, mode)
        other = replay(mixed("large-first", "stop-now"), size="large-first")[0]
        with self.assertRaises(RuntimeError):
            replay(text, control=other, size=order, mode=mode)
        with self.assertRaises(RuntimeError):
            replay(transcript(0, 20) + "\nwithdraw_frame id=1 bytes=1232")
        frame = "withdraw_frame id=151 bytes=0"
        for old, new in (("bytes=small-first", "bytes=large-first"),
                         (frame, ""), (frame, frame + "\n" + frame), (frame, frame + "1"),
                         ("withdraw_frame id=152 bytes=1232", "withdraw_frame id=152 bytes=0"),
                         (f"withdraw_frame id={END+1} bytes=0", f"withdraw_frame id={END+1} bytes=1232"),
                         (f"withdraw_frame id={END+2} bytes=1232", ""),
                         ("ms=150900 ingress", "ms=150500 ingress"),
                         ("ms=151500 ingress", "ms=151499 ingress"),
                         ("delay_ms=0 attempts=2", "delay_ms=500 attempts=2")):
            with self.subTest(change=old, replacement=new):
                self.assertEqual(text.count(old), 1)
                with self.assertRaises(RuntimeError):
                    replay(text.replace(old, new), control=control, size=order, mode=mode)


class EarlyRetry(unittest.TestCase):
    def test_both_replied(self):
        for delay in (250, 500):
            for primary, retry in ((1100, 1000), (1100, 1001), (800, 900), (900, 800)):
                with self.subTest(delay=delay, primary=primary, retry=retry):
                    control = replay(transcript(0, primary))[0]
                    _, counts, times = replay(transcript(delay, primary, retry), delay, control)
                    self.assertEqual(times, [retry])
                    self.assertEqual(counts["both_at_peer"], 1)
                    self.assertEqual(counts["both_by_deadline"], 1)
                    self.assertEqual(counts["retry_unneeded"], int(primary <= 1000))
                    self.assertEqual(counts["both_replied"], 1)
                    self.assertEqual(counts["rescued"], int(primary > 1000 >= retry))
                    self.assertEqual(counts["rescued_both_at_peer"], counts["rescued"])
                    self.assertEqual(counts["primary_late"], int(primary > 1000))
                    self.assertEqual(counts["retry_late"], int(retry > 1000))
                    self.assertEqual(counts["first_late"], int(min(primary, retry) > 1000))
                    self.assertEqual(counts["first_on_time"] + counts["first_late"], END-150)

    def test_exact_retry_tick(self):
        for delay in (250, 500):
            control = replay(transcript(0, delay))[0]
            _, counts, times = replay(transcript(delay, delay), delay, control)
            self.assertEqual((counts["retries"], times), (0, []))
            with self.assertRaises(RuntimeError):
                replay(transcript(delay, delay, 700), delay, control)

    def test_submillisecond_boundaries(self):
        def later(text):
            return text.replace("arrival_us=150250000", "arrival_us=150250560").replace(
                "arrival_us=151000000", "arrival_us=151000001")

        control = replay(transcript(0, 250), change=later)[0]
        _, counts, _ = replay(transcript(250, 250, 1000), 250, control, change=later)
        self.assertEqual(counts["retry_late"], 1)
        self.assertEqual(counts["retry_unneeded"], 1)
        for bad in ("", "withdraw_time id=151 arrival_us=150251000",
                    "withdraw_time id=151 arrival_us=150250000\n" * 2):
            with self.assertRaises(RuntimeError):
                replay(transcript(0, 250), change=lambda s: s.replace(
                    "withdraw_time id=151 arrival_us=150250000", bad))

    def test_missing_returns_and_changed_following_primary(self):
        control = replay(transcript(0, 0, following=0))[0]
        _, counts, times = replay(transcript(250, 0, 0), 250, control)
        self.assertEqual(times, [])
        for key in ("primary_missing_peer_seen", "retry_missing_peer_seen", "both_at_peer",
                    "first_missing", "primary_gained", "changed_after_retry"):
            self.assertEqual(counts[key], 1, key)
        self.assertEqual(counts["rescued"], 0)

    def test_blocked_before_first_retry(self):
        blocked = "\nwithdraw_blocked id=151 ms=150200"
        control = replay(transcript(0, 0) + blocked)[0]
        text = transcript(250, 0, 600)
        replay(text + blocked, 250, control)
        with self.assertRaises(RuntimeError):
            replay(text, 250, control)

    def test_child_until_promotion_tick(self):
        def promote(text, tick):
            text = text.replace("router_peer ms=140000", f"router_peer ms={tick}")
            for i in range(141, 144):
                text = text.replace(f"mapping id={i} ", f"mapping id={i+11} ")
            return text

        router = "peer=3072 survivor=1024 link=1 hop=3072"
        child = "child=1025 survivor=1024"
        for tick in (150250, 150251):
            control = replay(promote(transcript(0, 0), tick))[0]
            text = promote(transcript(250, 0, 600), tick)
            as_child = text.replace(router, child)
            before = tick > 150250
            _, counts, _ = replay(as_child if before else text, 250, control)
            self.assertEqual(counts["before_promotion"], int(before))
            with self.assertRaises(RuntimeError):
                replay(text if before else as_child, 250, control)
            with self.assertRaises(RuntimeError):
                replay(as_child.replace("child=1025 survivor", "child=1026 survivor"), 250, control)

    def test_second_request_after_deadline(self):
        control = replay(transcript(0, 800))[0]
        text = transcript(250, 800, 1100).replace("peer_ms=150260", "peer_ms=151001")
        _, counts, _ = replay(text, 250, control)
        self.assertEqual(counts["both_at_peer"], 1)
        self.assertEqual(counts["both_by_deadline"], 0)

    def test_bad_resend_and_prefix(self):
        control = replay(transcript(0, 1100))[0]
        text = transcript(250, 1100, 600)
        replay(text, 250, control)
        for old, new in (("ms=150250 ingress", "ms=150251 ingress"),
                         (f"resend id={END+1}", f"resend id={END+2}"),
                         ("parent=151", "parent=152"),
                         ("peer_ms=150010", "peer_ms=150011"),
                         ("arrival_ms=148020", "arrival_ms=148021")):
            with self.subTest(change=new):
                self.assertEqual(text.count(old), 1)
                with self.assertRaises(RuntimeError):
                    replay(text.replace(old, new), 250, control)


if __name__ == "__main__":
    unittest.main()
