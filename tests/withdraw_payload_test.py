"""Offline withdrawal deadline controls with synthetic Nexus output."""
import unittest
import re
from unittest.mock import Mock

from withdraw_payload import END, LOCAL_MODES, check, compare_deadlines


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


def mixed(order, mode, *, full_arrival=0, polls=(), refresh=((1025, -1), (3072, 3072))):
    """Vary the full-size reply and inject the supplied route observations."""
    odd, even = (0, 1232) if order == "small-first" else (1232, 0)
    fixed = {"stop-now": 0, "stop-retry-500": 500, "stop-retry-900": 900}
    full_delay = {"stop-wait-fixed": 750, "stop-early": 250, "stop-refresh-early": 250}.get(mode, 500)
    text = transcript(0, full_arrival if odd else 0, following=full_arrival if even else 0)
    text = text.replace("bytes=1232", f"bytes={order}").replace(
        "prepare mode=stop-now", f"prepare mode={mode}")
    lines = []
    attempts = 0
    if mode == "stop-witness":
        text = text.replace("return_probe id=150 ", "withdraw_witness ms=149000 before=2\nreturn_probe id=150 ")
    snapshot = "withdraw_snapshot ms=150000 before=2\n" if mode == "stop-snapshot" else ""
    text = text.replace("withdraw ms=150000 via=A\n", "").replace(
        "return_probe id=151 ", f"withdraw ms=150000 via=A\n{snapshot}return_probe id=151 ")
    for line in text.splitlines():
        lines.append(line)
        if not line.startswith("return_probe "):
            continue
        rid = int(line.split()[1][3:])
        size = odd if rid % 2 else even
        if mode == "stop-rolling" and not size and rid >= 150:
            lines.insert(-1, f"withdraw_rolling ms={(rid-1)*1000} before=2")
        lines.append(f"withdraw_frame id={rid} bytes={size}")
        if mode == "stop-now" or rid not in (151, 152):
            continue
        hop = 3072
        if size and mode == "stop-wait":
            for index, hop in enumerate(polls):
                full_delay = 500 + 25*index
                lines.append(f"withdraw_wait id={rid} ms={(rid-1)*1000+full_delay} peer=3072 hop={hop}")
        if size and mode in LOCAL_MODES:
            for index, (prior, before, cache, now) in enumerate(polls):
                full_delay = 500 + 25*index
                hop = 3072 if now & 8 else 65534
                lines.append(f"withdraw_growth id={rid} ms={(rid-1)*1000+full_delay} prior={prior} "
                             f"before={before:x} cache={cache} now={now:x}")
        if size and full_arrival:
            continue
        attempts += 1
        extra = END + attempts
        sent = (rid-1)*1000 + fixed.get(mode, full_delay if size else 900)
        after = cache if size and mode in LOCAL_MODES and polls else 3072
        if mode in ("stop-refresh", "stop-refresh-early"):
            prior, after = refresh[rid-151]
            lines.append(f"withdraw_refresh id={rid} ms={sent} prior={prior} after={after}")
        lines.extend([f"retry_route id={extra} peer=3072 survivor=1024 link={int(hop == 3072)} hop={hop}",
                      f"resend id={extra} ms={sent} ingress=A a={after} b=3072",
                      f"withdraw_frame id={extra} bytes={size}",
                      f"repeat id={extra} parent={rid} arrival_ms={sent+20} via=A peer_ms={sent+10}"])
    if mode != "stop-now":
        lines.append(f"retry delay_ms={fixed.get(mode, 0)} attempts={attempts}")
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


class RefreshRetry(unittest.TestCase):
    def trial(self, order="large-first", mode="stop-refresh", change=None, **kwargs):
        control = replay(mixed(order, "stop-now", **kwargs), size=order)[0]
        return replay(mixed(order, mode, **kwargs), control=control, size=order, mode=mode, change=change)

    def test_only_child_entries_evicted(self):
        for order, expected in (("large-first", [520, 920]), ("small-first", [920, 520])):
            for observations in (((1025, -1), (3072, 3072)), ((-1, -1), (-2, -2)),
                                 ((0, 0), (1, -1)), ((0xf800, 0xf800), (0xf9ff, -1))):
                with self.subTest(order=order, observations=observations):
                    _, counts, times = self.trial(order, refresh=observations)
                    self.assertEqual(times, expected)
                    self.assertEqual(counts["rescued"], 2)

    def test_wrong_state_even_when_resend_matches(self):
        for observation in ((1025, 1025), (3072, -1), (-2, -1), (-1, 3072), (-3, -3),
                            (0x200, -1), (0xfbff, -1), (0xfc00, 0xfc00), (0xfc01, -1)):
            with self.subTest(observation=observation), self.assertRaises(RuntimeError):
                self.trial(refresh=(observation, (3072, 3072)))

    def test_missing_extra_and_inconsistent_refresh(self):
        row = "withdraw_refresh id=151 ms=150500 prior=1025 after=-1"
        for old, new in ((row, ""), (row, row + "\n" + row),
                         ("withdraw_refresh id=151", f"withdraw_refresh id={END+1}"),
                         ("ms=150500 prior", "ms=150501 prior"),
                         ("ms=151900 prior", "ms=151500 prior"),
                         ("ingress=A a=-1 b=3072", "ingress=A a=1025 b=3072"),
                         ("ingress=A a=3072 b=3072", "ingress=A a=-1 b=3072")):
            with self.subTest(change=new), self.assertRaises(RuntimeError):
                self.trial(change=lambda text: text.replace(old, new))
        with self.assertRaises(RuntimeError):
            self.trial(mode="stop-adaptive", change=lambda text: text + "\n" + row)
        self.assertEqual(self.trial(full_arrival=500)[2], [920])
        with self.assertRaises(RuntimeError):
            self.trial(full_arrival=500, change=lambda text: text + "\n" + row)


class WaitRetry(unittest.TestCase):
    def trial(self, mode, *, polls=(), arrival=0, order="large-first", change=None):
        control = replay(mixed(order, "stop-now", full_arrival=arrival), size=order)[0]
        text = mixed(order, mode, full_arrival=arrival, polls=polls)
        return replay(text, control=control, size=order, mode=mode, change=change)[1:]

    def test_growth_wait(self):
        wait = (1025, 2, -1, 2)
        ready = (1025, 2, -1, 10)
        for order in ("large-first", "small-first"):
            for polls, elapsed in (([wait]*11, 770), ([wait, ready], 545), ([ready], 520),
                                   ([wait, (1025, 2, 1025, 2)], 545), ([(1025, 2, -2, 2)], 520),
                                   ([(0, 2, -1, 2)], 520), ([(1025, 2, -1, 3)], 520)):
                with self.subTest(order=order, polls=polls):
                    _, times = self.trial("stop-growth", polls=polls, order=order)
                    self.assertCountEqual(times, [elapsed, 920])
        self.assertEqual(self.trial("stop-growth", polls=[wait], arrival=525)[1], [920])
        self.assertEqual(self.trial("stop-growth", arrival=500)[1], [920])

    def test_snapshot(self):
        polls = [(1025, 2, -1, 2), (1025, 2, -1, 10)]
        self.assertEqual(self.trial("stop-snapshot", polls=polls)[1], [545, 920])
        row = "withdraw_snapshot ms=150000 before=2"
        for replacement in ("", row+"0", row+"\n"+row, row.replace("150000", "150001")):
            with self.assertRaises(RuntimeError):
                self.trial("stop-snapshot", polls=polls, change=lambda text: text.replace(row, replacement))
        with self.assertRaises(RuntimeError):
            self.trial("stop-growth", polls=polls, change=lambda text: text+"\n"+row)

    def test_rolling_uses_immediately_preceding_sample(self):
        for order, ms in (("small-first", 150000), ("large-first", 149000)):
            polls = [(1025, 2, -1, 2), (1025, 2, -1, 10)]
            self.assertCountEqual(self.trial("stop-rolling", polls=polls, order=order)[1], [545, 920])
            row = f"withdraw_rolling ms={ms} before=2"
            for replacement in ("", row+"0", row+"\n"+row, row.replace(str(ms), str(ms-1))):
                with self.assertRaises(RuntimeError):
                    self.trial("stop-rolling", polls=polls, order=order, change=lambda text: text.replace(row, replacement))

    def test_witness_before_probe(self):
        polls = [(1025, 2, -1, 2), (1025, 2, -1, 10)]
        self.assertEqual(self.trial("stop-witness", polls=polls)[1], [545, 920])
        row = "withdraw_witness ms=149000 before=2"
        for replacement in ("", row+"0", row+"\n"+row, row.replace("149000", "150000")):
            with self.assertRaises(RuntimeError):
                self.trial("stop-witness", polls=polls, change=lambda text: text.replace(row, replacement))
        with self.assertRaises(RuntimeError):
            self.trial("stop-growth", polls=polls, change=lambda text: text+"\n"+row)

    def test_snapshot_must_precede_first_send(self):
        def move(text):
            start = text.index("withdraw ms=")
            end = text.index("withdraw_frame id=151 ")
            next_probe = text.index("return_probe id=152 ")
            return text[:start] + text[end:next_probe] + text[start:end] + text[next_probe:]
        with self.assertRaises(RuntimeError):
            self.trial("stop-snapshot", polls=[(1025, 2, -1, 10)], change=move)

    def test_local_cache_matches_concurrent_mapping(self):
        def shift(text):
            text = text.replace("router_peer ms=140000", "router_peer ms=150000")
            for i in range(141, 144):
                text = text.replace(f"mapping id={i} ", f"mapping id={i+10} ")
            return text
        order = "large-first"
        control = replay(shift(mixed(order, "stop-now")), size=order)[0]
        for mode in ("stop-snapshot", "stop-growth"):
            text = shift(mixed(order, mode, polls=[(3072, 2, -1, 10)]))
            replay(text, control=control, size=order, mode=mode)
            with self.assertRaises(RuntimeError):
                replay(text.replace("prior=3072", "prior=1025"), control=control, size=order, mode=mode)

    def test_growth_rejects_bad_evidence(self):
        wait = (1025, 2, -1, 2)
        ready = (1025, 2, -1, 10)
        for polls in ([wait]*10, [wait]*12, [ready, ready], [wait, (1025, 4, -1, 10)],
                      [(1536, 2, -1, 2)], [(1025, 2, -3, 2)], [(1025, 2, 0, 1 << 63)]):
            with self.subTest(polls=polls), self.assertRaises(RuntimeError):
                self.trial("stop-growth", polls=polls)
        for old, new in (("ms=150525 prior", "ms=150524 prior"), ("ingress=A a=-1", "ingress=A a=3072"),
                         ("now=a", "now=3"), ("survivor=1024", "survivor=4096")):
            with self.assertRaises(RuntimeError):
                self.trial("stop-growth", polls=[wait, ready], change=lambda text: text.replace(old, new))
        with self.assertRaises(RuntimeError):
            self.trial("stop-growth", polls=[wait, ready], arrival=525)

    def test_poll_cannot_follow_resend(self):
        def move(text):
            polls, other = [], []
            for line in text.splitlines():
                (polls if line.startswith(("withdraw_wait", "withdraw_growth")) else other).append(line)
            return "\n".join(other + polls)

        for mode, polls in (("stop-wait", [65534, 3072]), ("stop-growth", [(1025, 2, -1, 10)])):
            with self.assertRaises(RuntimeError):
                self.trial(mode, polls=polls, change=move)

    def test_child_at_first_poll_retries_immediately(self):
        def promote(text):
            text = text.replace("router_peer ms=140000", "router_peer ms=150501")
            for i in range(141, 144):
                text = text.replace(f"mapping id={i} ", f"mapping id={i+11} ")
            return text.replace("peer=3072 survivor=1024 link=1 hop=3072", "child=1025 survivor=1024", 1)

        order, mode = "large-first", "stop-wait"
        control = replay(promote(mixed(order, "stop-now")), size=order)[0]
        text = promote(mixed(order, mode))
        _, counts, times = replay(text, control=control, size=order, mode=mode)
        self.assertEqual(times, [520, 920])
        self.assertEqual(counts["before_promotion"], 1)
        with self.assertRaises(RuntimeError):
            replay(text + "\nwithdraw_wait id=151 ms=150500 peer=3072 hop=3072",
                   control=control, size=order, mode=mode)

    def test_cap_and_first_valid_hop(self):
        for order in ("small-first", "large-first"):
            for polls, elapsed in (([65534]*11, 770), ([3072], 520), ([65534, 65534, 1024], 570)):
                with self.subTest(order=order, polls=polls):
                    counts, times = self.trial("stop-wait", polls=polls, order=order)
                    self.assertEqual(times, [elapsed, 920] if order == "large-first" else [920, elapsed])
                    self.assertEqual(counts["rescued"], 2)
        self.assertEqual(self.trial("stop-wait-fixed")[1], [770, 920])

    def test_arrival_suppresses_poll_and_retry(self):
        for arrival, count in ((499, 0), (500, 0), (501, 1), (525, 1), (750, 10)):
            with self.subTest(arrival=arrival):
                counts, times = self.trial("stop-wait", polls=[65534]*count, arrival=arrival)
                self.assertEqual(times, [920])
                self.assertEqual(counts["size_1232_retries"], 0)
                with self.assertRaises(RuntimeError):
                    self.trial("stop-wait", polls=[65534]*(count+1), arrival=arrival)
        self.assertEqual(self.trial("stop-wait-fixed", arrival=750)[1], [920])

    def test_invalid_poll_and_send(self):
        row = "withdraw_wait id=151 ms=150525 peer=3072 hop=65534"
        for replacement in ("", row + "\n" + row, row.replace("151 ", "152 "),
                            row.replace("525", "526"), row.replace("3072", "4096"),
                            row.replace("65534", "4096"), row.replace("65534", "1024")):
            with self.subTest(replacement=replacement), self.assertRaises(RuntimeError):
                self.trial("stop-wait", polls=[65534, 65534, 3072],
                           change=lambda text: text.replace(row, replacement))
        for mode in ("stop-wait", "stop-wait-fixed"):
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                self.trial(mode, polls=[65534]*11, change=lambda text: text + "\n" + row)
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                self.trial(mode, polls=[65534]*11, change=lambda text: text.replace(
                    "ms=150750 ingress", "ms=150749 ingress"))
        with self.assertRaises(RuntimeError):
            self.trial("stop-wait", polls=[65534]*10)
        with self.assertRaises(RuntimeError):
            self.trial("stop-wait", polls=[1024], change=lambda text: text.replace(
                "link=0 hop=1024", "link=1 hop=3072"))
        with self.assertRaises(RuntimeError):
            self.trial("stop-wait", polls=[3072], change=lambda text: text +
                       "\nwithdraw_wait id=152 ms=151500 peer=3072 hop=3072")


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
