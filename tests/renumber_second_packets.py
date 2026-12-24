"""Synthetic LAN evidence for a second power cut after gateway restoration."""
from ipaddress import IPv6Address
import unittest

from renumber_bounded import resolver
from renumber_poll import trigger_time
from renumber_second import verify, verify_bounded, verify_final, verify_gap, verify_poll, verify_retry, verify_trigger
from renumber_wired_packets import A, B, MS, NEW, NEXT, OLD, PRIOR, advertisement, packet, trial

START = 420000 * MS
ALL = (True,) * 6


def second(delivered=ALL, *, high=False, ingress="B"):
    frames, output = trial(high)
    output = output.replace("via=B", f"via={ingress}")
    peer = PRIOR if high else NEXT
    output += f"second cut_ms={START // MS} steer=0\n"
    for ident, received in enumerate(delivered, 5):
        stamp = START + (ident - 5) * 10000 * MS
        frames.append((stamp, packet(ident, peer)))
        if received:
            frames.append((stamp + 250 * MS, packet(ident, peer, A)))
        selected = "A" if received else "B"
        output += (f"second id={ident} via=A selected={selected} child_ms=100 "
                   f"retries={int(not received)} reply_ms={250 if received else -1}\n")
    return frames, output


def retry(*, delayed=False, installed=300100, registered=305100, delay=250, child=100):
    control, _ = second()
    sent = max(305000, installed, registered, 310000 if delayed else 0)
    ready = int(installed == 300000)
    frames = control + [(START + 300000 * MS, packet(11, NEXT)),
                        (START + sent * MS, packet(12, PRIOR)),
                        (START + (sent + delay) * MS, packet(12, PRIOR, A))]
    output = ("retry counts leader_retries=0 survivor_retries=0\n"
              f"gap start_ms=300000 installed={ready} old={ready} new=0\n"
              "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0\n"
              "gap preferred_ms=305000 thread_ms=20\n"
              f"retry installed_ms={installed} registered_ms={registered} sent_ms={sent} "
              f"child_ms={sent + child} delayed={int(delayed)}\n"
              f"wired id=12 via=A attempted=1 accepted=1 return=A emitted=1 delay={delay}\n")
    return frames, control, output


class Retry(unittest.TestCase):
    def test_later_of_readiness_and_hold(self):
        for installed, registered, delayed, sent in (
                (300000, 305000, False, 305000), (300100, 305100, False, 305100),
                (305200, 305100, False, 305200), (300100, 305100, True, 310000),
                (300100, 310100, True, 310100)):
            for delay, child in ((0, 0), (250, 100), (9999, 9999)):
                with self.subTest(sent=sent, delay=delay):
                    frames, control, log = retry(delayed=delayed, installed=installed,
                                                 registered=registered, delay=delay, child=child)
                    self.assertEqual(verify_retry(frames, control, START, 300000, NEXT, PRIOR, log, delayed),
                                     dict(preferred_ms=305000, thread_ms=20, installed_old=int(installed == 300000),
                                          installed_ms=installed, registered_ms=registered, sent_ms=sent,
                                          child_ms=sent + child, reply_ms=sent + delay))

    def reject(self, frames, control, log, delayed=False):
        with self.assertRaises((AssertionError, ValueError)):
            verify_retry(frames, control, START, 300000, NEXT, PRIOR, log, delayed)

    def test_packet_binding(self):
        frames, control, log = retry()
        self.reject(frames, control[1:], log)
        for i in range(len(control), len(frames)):
            with self.subTest(index=i):
                self.reject(frames[:i] + frames[i+1:], control, log)
                self.reject(frames[:i+1] + frames[i:], control, log)
                stamp, raw = frames[i]
                self.reject(frames[:i] + [(stamp + MS, raw)] + frames[i+1:], control, log)
        for i, replacement in ((-3, packet(11, PRIOR)), (-2, packet(12, NEXT)),
                               (-2, packet(13, PRIOR)), (-1, packet(12, NEXT, A)),
                               (-1, packet(12, PRIOR, B)), (-1, packet(12, PRIOR, A, data=b"mismatch"))):
            changed = frames.copy()
            changed[i] = (frames[i][0], replacement)
            with self.subTest(index=i, raw=replacement):
                self.reject(changed, control, log)
        self.reject(*retry(delay=10000))
        self.reject(*retry(child=-1))
        self.reject(*retry(child=251))

    def test_console_and_schedule(self):
        frames, control, log = retry()
        self.reject(frames, control, log, True)
        self.reject(*retry(delayed=True))
        for old, new in (("installed_ms=300100", "installed_ms=300000"),
                         ("installed_ms=300100", "installed_ms=305200"),
                         ("registered_ms=305100", "registered_ms=305000"),
                         ("preferred_ms=305000", "preferred_ms=305200"),
                         ("sent_ms=305100", "sent_ms=305200"), ("delayed=0", "delayed=1"),
                         ("id=11 via=A", "id=11 via=B"), ("id=12 via=A", "id=12 via=B"),
                         ("return=A", "return=B"), ("delay=250", "delay=251")):
            with self.subTest(field=old):
                self.reject(frames, control, log.replace(old, new))
        for row in log.splitlines(True)[-2:]:
            self.reject(frames, control, log.replace(row, ""))
            self.reject(frames, control, log + row)


def trigger(*, sent=305000, rio=304950, registered=1, child=100, delay=250):
    control, _ = second()
    ready = int(sent == 300000)
    _, raw = advertisement(0, A, OLD)
    frames = control + sorted([(START + rio * MS, raw), (START + 300000 * MS, packet(11, NEXT)),
                               (START + sent * MS, packet(12, PRIOR))], key=lambda row: row[0])
    output = (f"gap start_ms=300000 installed={ready} old={ready} new=0\n"
              "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0\n"
              f"trigger advertised_ms={rio} sent_ms={sent} preferred={int(sent >= 305000)} "
              f"registered={registered} installed=1\n"
              "gap preferred_ms=305000 thread_ms=20\n")
    if delay is not None:
        frames.append((START + (sent + delay) * MS, packet(12, PRIOR, A)))
        output += f"wired id=12 via=A attempted=1 accepted=1 return=A emitted=1 delay={delay}\n"
    reached = -1 if child is None else sent + child
    reply = -1 if delay is None else sent + delay
    output += f"trigger accepted=1 child_ms={reached} reply_ms={reply}\n"
    return frames, control, output, rio


class AdvertisementTrigger(unittest.TestCase):
    def test_poll_interval_hold(self):
        frames, control, output, rio = trigger(sent=310000)
        self.reject(frames, control, output, rio)
        result = verify_trigger(frames, control, START, 300000, NEXT, PRIOR, output, rio, hold=5000)
        self.assertEqual(result["sent_ms"], 310000)
        for sent in (309900, 310100):
            frames, control, output, rio = trigger(sent=sent)
            with self.assertRaises(AssertionError):
                verify_trigger(frames, control, START, 300000, NEXT, PRIOR, output, rio, hold=5000)


    def reject(self, frames, control, output, rio):
        with self.assertRaises((AssertionError, ValueError)):
            verify_trigger(frames, control, START, 300000, NEXT, PRIOR, output, rio)

    def test_first_tick_and_independent_child_observation(self):
        for sent, rio, registered, child, delay in (
                (300000, 300000, 0, None, None), (300100, 300000, 0, 9999, None),
                (305000, 304900, 0, 0, 0), (305100, 305023, 1, 9999, 9999)):
            with self.subTest(sent=sent, delay=delay):
                frames, control, output, _ = trigger(sent=sent, rio=rio, registered=registered,
                                                    child=child, delay=delay)
                self.assertEqual(verify_trigger(frames, control, START, 300000, NEXT, PRIOR, output, rio),
                                 dict(sent_ms=sent, preferred=int(sent >= 305000), registered=registered,
                                      child_ms=-1 if child is None else sent + child,
                                      reply_ms=-1 if delay is None else sent + delay))

    def test_clock_and_state_mismatch(self):
        same, control, output, rio = trigger(sent=300000, rio=300000, registered=0, child=None, delay=None)
        self.reject(same, control, output.replace("installed=1 old=1", "installed=0 old=0"), rio)
        self.reject(same[:-2] + same[-2:][::-1], control, output, rio)
        for options in (dict(rio=304899), dict(rio=305001), dict(sent=305001), dict(child=None),
                        dict(child=-1), dict(child=251), dict(delay=10000), dict(child=10000, delay=None)):
            with self.subTest(options=options):
                self.reject(*trigger(**options))
        frames, control, output, rio = trigger()
        self.reject(frames, control[1:], output, rio)
        self.reject(frames, control, output, rio + 1)
        for old, new in (("preferred=1", "preferred=0"), ("installed=1", "installed=0"),
                         ("registered=1", "registered=2"), ("sent_ms=305000", "sent_ms=305100"),
                         ("thread_ms=20", "thread_ms=5000"), ("trigger accepted=1", "trigger accepted=0"),
                         ("reply_ms=305250", "reply_ms=305251"), ("delay=250", "delay=251"),
                         ("id=11 via=A", "id=11 via=B"), ("id=12 via=A", "id=12 via=B")):
            with self.subTest(field=old):
                self.reject(frames, control, output.replace(old, new), rio)
        for line in output.splitlines(True):
            if line.startswith(("trigger ", "wired id=12 ")):
                self.reject(frames, control, output.replace(line, ""), rio)
                self.reject(frames, control, output + line, rio)

    def test_packet_and_unresolved_evidence(self):
        frames, control, output, rio = trigger()
        for index, bad in ((-4, packet(11, PRIOR)), (-2, packet(12, NEXT)), (-2, packet(13, PRIOR)),
                           (-1, packet(12, PRIOR, B)), (-1, packet(12, NEXT, A)),
                           (-1, packet(12, PRIOR, A, data=b"mismatch"))):
            changed = frames.copy()
            changed[index] = frames[index][0], bad
            with self.subTest(index=index, packet=bad):
                self.reject(changed, control, output, rio)
        missing, _, unresolved, _ = trigger(child=None, delay=None)
        self.reject(missing, control, output, rio)
        self.reject(frames, control, unresolved, rio)
        self.reject(missing[:-1], control, unresolved, rio)
        self.reject(frames + frames[-1:], control, output, rio)
        wired = next(line for line in output.splitlines(True) if line.startswith("wired id=12 "))
        self.reject(missing, control, unresolved + wired, rio)


def poll(*, sent=305000, rio=304950, child=100, delay=250):
    frames, output = second(ingress="A")
    _, raw = advertisement(0, A, OLD)
    frames.append((START + rio * MS, raw))
    return attempt(frames, output, rio, 11, sent, child, delay)


def attempt(frames, output, rio, ident, sent, child, delay):
    frames.append((START + sent * MS, packet(ident, PRIOR)))
    ready = int(sent >= 310000)
    output += (f"trigger advertised_ms={rio} sent_ms={sent} preferred={ready} "
               f"registered={ready} installed=1\n")
    if delay is not None:
        frames.append((START + (sent + delay) * MS, packet(ident, PRIOR, A)))
        output += f"wired id={ident} via=A attempted=1 accepted=1 return=A emitted=1 delay={delay}\n"
    reached = -1 if child is None else sent + child
    reply = -1 if delay is None else sent + delay
    output += f"trigger accepted=1 child_ms={reached} reply_ms={reply}\n"
    return frames, output, rio


class SinglePoll(unittest.TestCase):
    def test_trigger_order_on_shared_tick(self):
        frames, _, rio = poll(sent=305000, rio=305000)
        request = frames[-2]
        self.assertEqual(trigger_time(frames, START, PRIOR, request), rio)
        with self.assertRaises(AssertionError):
            trigger_time(frames[:-3] + [request, frames[-3], frames[-1]], START, PRIOR, request)
        for stamp in (180000, 600001):
            frames, _, _ = poll(sent=stamp, rio=stamp)
            with self.assertRaises(AssertionError):
                trigger_time(frames, START, PRIOR, frames[-2])


    def reject(self, frames, output, rio, hold=0):
        with self.assertRaises((AssertionError, ValueError)):
            verify_poll(frames, START, PRIOR, output, rio, hold)

    def test_direct_and_held_probes(self):
        for hold in (0, 1000, 5000, 8000, 10000):
            sent = 305000 + hold
            ready = int(sent >= 310000)
            for tick, child, delay in ((0, 0, 0), (100, 9999, 9999), (50, 100, None), (50, None, None)):
                with self.subTest(hold=hold, tick=tick, child=child):
                    frames, output, rio = poll(sent=sent, rio=305000 - tick, child=child, delay=delay)
                    self.assertEqual(verify_poll(frames, START, PRIOR, output, rio, hold),
                                     dict(sent_ms=sent, preferred=ready, registered=ready,
                                          child_ms=-1 if child is None else sent + child,
                                          reply_ms=-1 if delay is None else sent + delay))
                    self.reject(frames, output, rio, 5000 - hold)

    def test_hold_and_delivery_windows(self):
        for sent, hold in ((305001, 0), (305000, 50), (309900, 5000), (310100, 5000)):
            with self.subTest(sent=sent, hold=hold):
                self.reject(*poll(sent=sent), hold)
        for options in (dict(delay=10000), dict(child=251), dict(child=None), dict(child=10000, delay=None)):
            with self.subTest(options=options):
                self.reject(*poll(**options))

    def test_only_id_11_to_old(self):
        frames, output, rio = poll()
        no_reply, unresolved, _ = poll(child=None, delay=None)
        self.reject(no_reply, output, rio)
        self.reject(frames, unresolved, rio)
        self.reject(frames, output, rio + 1)
        self.reject(frames, output.replace("id=11 via=A", "id=11 via=B"), rio)
        self.reject(frames, output.replace("sent_ms=305000", "sent_ms=305100"), rio)
        self.reject(frames, output + "gap start_ms=300000 installed=0 old=0 new=0\n", rio)
        self.reject(frames, output + output.splitlines(True)[-2].replace("id=11", "id=12"), rio)
        self.reject(frames[:4] + [(frames[4][0], packet(4, PRIOR))] + frames[5:], output, rio)
        self.reject(no_reply, unresolved + output.splitlines(True)[-2], rio)
        for index, raw in ((-2, packet(11, NEXT)), (-2, packet(12, PRIOR)),
                           (-1, packet(11, PRIOR, B)), (-1, packet(11, PRIOR, A, data=b"mismatch"))):
            changed = frames.copy()
            changed[index] = frames[index][0], raw
            self.reject(changed, output, rio)
        self.reject(frames[:-2] + [(frames[-2][0], packet(11, NEXT))] + frames[-2:], output, rio)
        self.reject(frames + [(frames[-1][0] + MS, packet(12, PRIOR))], output, rio)


def bounded(*, rio=304950, sent=315000, first_child=None, first_delay=None, child=100, delay=250):
    frames, output, _ = poll(rio=rio, child=first_child, delay=first_delay)
    return attempt(frames, output, rio, 12, sent, child, delay)


class ResolverEvidence(unittest.TestCase):
    def test_timers_and_callback_identity(self):
        log = ("resolver timeout=3 initial=15 maximum=120\n"
               "resolver id=11 state=none\nresolver id=11 tx=AddressQuery delay_ms=2123\n"
               "resolver id=12 state=waiting\nresolver id=12 tx=Drop delay_ms=0\n"
               "resolver id=13 state=eligible\nresolver id=13 tx=OK delay_ms=4\n")
        rows = [dict(child_ms=t) for t in (-1, -1, 326000)]
        resolver(log, rows, True)
        self.assertEqual([(r["state"], r["tx"], r["delay"]) for r in rows],
                         [("none", "AddressQuery", 2123), ("waiting", "Drop", 0), ("eligible", "OK", 4)])
        with self.assertRaises(AssertionError):
            resolver(log, rows, False)
        for bad in ("", log + log, log.replace("tx=OK", "tx=Drop"), log.replace("id=12", "id=13"),
                    log.replace("2123", "10000"), log.replace("initial=15", "initial=4"),
                    log.replace("state=none", "state=unknown"), log.replace("tx=Drop", "tx=unknown")):
            with self.assertRaises(AssertionError):
                resolver(bad, rows, True)


class BoundedPoll(unittest.TestCase):
    def reject(self, frames, output, rio, *, third=False):
        with self.assertRaises((AssertionError, ValueError)):
            verify_bounded(frames, START, PRIOR, output, rio, third=third)

    def test_third_attempt_only_after_two_timeouts(self):
        for count, (frames, output, rio) in enumerate((poll(), bounded()), 1):
            rows = verify_bounded(frames, START, PRIOR, output, rio, third=True)
            self.assertEqual(len(rows), count)
            self.assertEqual(rows[-1]["reply_ms"], 305250 + (count - 1) * 10000)
            self.reject(*attempt(frames, output, rio, 13, 325000, 100, 250), third=True)
        self.reject(*bounded(first_child=100, first_delay=250), third=True)
        self.reject(*bounded(delay=None), third=True)
        for child, delay in ((None, None), (100, None), (0, 0), (100, 9999)):
            with self.subTest(child=child, delay=delay):
                frames, output, rio = attempt(*bounded(delay=None), 13, 325000, child, delay)
                self.reject(frames, output, rio)
                rows = verify_bounded(frames, START, PRIOR, output, rio, third=True)
                self.assertEqual([r["sent_ms"] for r in rows], [305000, 315000, 325000])
                self.assertEqual([r["reply_ms"] for r in rows[:2]], [-1, -1])
                self.assertEqual(rows[-1], dict(sent_ms=325000, preferred=1, registered=1,
                                                child_ms=-1 if child is None else 325000 + child,
                                                reply_ms=-1 if delay is None else 325000 + delay))

    def test_third_attempt_timing_and_identity(self):
        for rio, sent in ((304900, 324900), (305000, 325100)):
            self.reject(*attempt(*bounded(delay=None, rio=rio), 13, sent, 100, 250), third=True)
        self.reject(*attempt(*bounded(delay=None), 13, 325000, 100, 10000), third=True)
        self.reject(*attempt(*bounded(delay=None), 12, 325000, 100, 250), third=True)
        frames, output, rio = attempt(*bounded(delay=None), 13, 325000, 100, 250)
        self.reject(frames, output.replace("id=13 via=A", "id=12 via=A"), rio, third=True)
        self.reject(frames[:-1], output, rio, third=True)
        self.reject(frames[:-1] + [(frames[-1][0], packet(13, NEXT, A))], output, rio, third=True)
        misses = attempt(*bounded(delay=None), 13, 325000, None, None)
        self.reject(*attempt(*misses, 14, 335000, 100, 250), third=True)

    def test_retry_only_on_missing_reply(self):
        frames, output, rio = poll(child=100, delay=9999)
        self.assertEqual(verify_bounded(frames, START, PRIOR, output, rio),
                         [dict(sent_ms=305000, preferred=0, registered=0, child_ms=305100, reply_ms=314999)])
        self.reject(*bounded(first_child=100, first_delay=9999))
        for first_child in (None, 100):
            self.reject(*poll(child=first_child, delay=None))
            for child, delay in ((None, None), (100, None), (0, 0), (100, 9999)):
                with self.subTest(first_child=first_child, child=child, delay=delay):
                    frames, output, rio = bounded(first_child=first_child, child=child, delay=delay)
                    self.assertEqual(verify_bounded(frames, START, PRIOR, output, rio), [
                        dict(sent_ms=305000, preferred=0, registered=0,
                             child_ms=-1 if first_child is None else 305100, reply_ms=-1),
                        dict(sent_ms=315000, preferred=1, registered=1,
                             child_ms=-1 if child is None else 315000 + child,
                             reply_ms=-1 if delay is None else 315000 + delay)])

    def test_exact_spacing_and_timeout(self):
        # Both sends fit their individual 100 ms RIO windows, but the retry
        # must be exactly ten seconds after the actual first request.
        self.reject(*bounded(rio=305000, sent=315100))
        self.reject(*bounded(rio=304900, sent=314900))
        self.reject(*bounded(first_child=100, first_delay=10000))
        self.reject(*bounded(delay=10000))
        self.reject(*bounded(delay=None, child=10000))
        self.reject(*bounded(child=None))

    def test_packet_and_console_pairing(self):
        frames, output, rio = bounded()
        self.reject(frames, output, rio + 1)
        self.reject(frames[:-2], output, rio)
        self.reject(frames + [(frames[-1][0] + MS, packet(13, PRIOR))], output, rio)
        self.reject(frames[:-2] + [(frames[-2][0], packet(11, PRIOR, A))] + frames[-2:], output, rio)
        for index, raw in ((-3, packet(11, NEXT)), (-2, packet(12, NEXT)), (-2, packet(11, PRIOR)),
                           (-1, packet(12, PRIOR, B)), (-1, packet(12, PRIOR, A, data=b"mismatch"))):
            changed = frames.copy()
            changed[index] = frames[index][0], raw
            self.reject(changed, output, rio)
        for old, new in (("id=12 via=A", "id=11 via=A"), ("id=12 via=A", "id=12 via=B"),
                         ("reply_ms=315250", "reply_ms=315251"), ("child_ms=-1", "child_ms=315100"),
                         ("advertised_ms=304950 sent_ms=315000", "advertised_ms=305000 sent_ms=315000")):
            with self.subTest(field=old):
                self.reject(frames, output.replace(old, new), rio)
        for line in output.splitlines(True)[-5:]:
            self.reject(frames, output.replace(line, ""), rio)
            self.reject(frames, output + line, rio)


class SecondCut(unittest.TestCase):
    def test_gap_requires_matched_history_and_only_a_thread_reply(self):
        control, _ = second()
        sent = START + 300000 * MS
        frames = control + [(sent, packet(11, NEXT))]
        log = ("gap start_ms=300000 installed=0 old=0 new=0\n"
               "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0\n"
               "gap preferred_ms=305000 thread_ms=20\n")
        for installed in (0, 1):
            output = log.replace("installed=0 old=0", f"installed={installed} old={installed}")
            self.assertEqual(verify_gap(frames, control, START, 300000, NEXT, output), (305000, 20, installed))
        for bad in (frames[1:], frames + [(sent + MS, packet(11, NEXT, A))],
                    control + [(sent + MS, packet(11, NEXT))], control + [(sent, packet(11, PRIOR))]):
            with self.assertRaises((AssertionError, ValueError)):
                verify_gap(bad, control, START, 300000, NEXT, log)
        for bad in ("installed=1", "old=1", "new=1", "accepted=1", "thread_ms=5000", "start_ms=300100"):
            with self.subTest(bad=bad), self.assertRaises((AssertionError, ValueError)):
                key = bad.split("=")[0]
                previous = {"start_ms": 300000, "thread_ms": 20}.get(key, 0)
                verify_gap(frames, control, START, 300000, NEXT, log.replace(f"{key}={previous}", bad))

    def test_final_replacement(self):
        first, last = START + 2100000 * MS, START + 2110000 * MS
        for high in (False, True):
            frames, output = second(high=high)
            self.assertEqual(verify(frames, START, output), ALL)
            for delay in (0, 250, 9999):
                tail = [(first, packet(11, NEXT)), (last, packet(12, PRIOR)),
                        (last + delay * MS, packet(12, PRIOR, A))]
                with self.subTest(high=high, delay=delay):
                    self.assertEqual(verify_final(frames + tail, START, PRIOR, NEXT), delay)

    def test_final_window_boundaries_and_identity(self):
        frames, _ = second()
        first, last = START + 2100000 * MS, START + 2110000 * MS
        tail = [(first, packet(11, NEXT)), (last, packet(12, PRIOR)),
                (last + MS, packet(12, PRIOR, A))]

        def reject(items):
            with self.assertRaises((AssertionError, ValueError)):
                verify_final(items, START, PRIOR, NEXT)

        for index in range(3):
            with self.subTest(missing_or_duplicate=index):
                reject(frames + tail[:index] + tail[index+1:])
                reject(frames + tail[:index+1] + tail[index:])
        for index, bad in (
                (0, (first + MS, packet(11, NEXT))),
                (0, (first, packet(11, PRIOR))),
                (0, (first, packet(11, NEXT, host=IPv6Address("fd33::2")))),
                (0, (first, packet(10, NEXT))),
                (1, (last - MS, packet(12, PRIOR))),
                (1, (last, packet(12, NEXT))),
                (1, (last, packet(12, PRIOR, seq=1))),
                (2, (last + 10000 * MS, packet(12, PRIOR, A))),
                (2, (last + MS, packet(12, PRIOR, B))),
                (2, (last + MS, packet(12, PRIOR, A, data=b"mismatch"))),
                (2, (last + MS, packet(12, NEXT, A))),
                (2, (last + MS, tail[2][1][:-1] + b"\xff"))):
            with self.subTest(replace=index, stamp=bad[0]):
                reject(frames + tail[:index] + [bad] + tail[index+1:])
        reject(frames[:4] + frames[5:] + tail)
        reject(frames + [(START + 60000 * MS, packet(10, NEXT, A))] + tail)
        reject(frames + [(first - MS, packet(11, NEXT))] + tail)
        reject(frames + tail[:1] + [(first + MS, packet(11, NEXT, A))] + tail[1:])
        reject(frames + tail + [(last + 2 * MS, packet(13, PRIOR))])
        reject(frames + [advertisement(500, B, NEW)] + tail)

    def reject(self, frames, output):
        with self.assertRaises((AssertionError, ValueError)):
            verify(frames, START, output)

    def test_ingress_after_cut_independent_of_previous_path(self):
        for high in (False, True):
            for ingress in ("A", "B"):
                for outcomes in (ALL, (False,) * 6, (False, False, True, True, True, True)):
                    with self.subTest(high=high, ingress=ingress, outcomes=outcomes):
                        frames, output = second(outcomes, high=high, ingress=ingress)
                        self.assertEqual(verify(frames, START, output), outcomes)

    def test_silent_b_from_cut_onward(self):
        frames, output = second()
        before = sorted([*frames, advertisement(419, B, NEW), advertisement(425, A, NEW)])
        self.assertEqual(verify(before, START, output), ALL)
        for stamp in (420, 425, 475):
            with self.subTest(stamp=stamp):
                self.reject(sorted([*frames, advertisement(stamp, B, NEW)]), output)
        # B's link-local source still identifies the powered-off router.
        stamp, raw = advertisement(425, B, NEW)
        self.reject(sorted([*frames, (stamp, raw[:6] + A + raw[12:])]), output)

    def test_exact_schedule_and_packet_count(self):
        frames, output = second()
        for i in range(6, len(frames)):
            with self.subTest(index=i):
                self.reject(frames[:i] + frames[i+1:], output)
                self.reject(frames[:i] + frames[i:i+1] + frames[i:], output)
                changed = frames.copy()
                changed[i] = frames[i][0] + MS, frames[i][1]
                self.reject(changed, output)
        self.reject(frames + [(START + 60000 * MS, packet(11, NEXT))], output)
        # Even when the log agrees, a reply at the next send is outside its window.
        frames[7] = frames[8][0], frames[7][1]
        self.reject(frames, output.replace("reply_ms=250", "reply_ms=10000", 1))
        frames[7] = frames[8][0] - MS, frames[7][1]
        last = output.replace("reply_ms=250", "reply_ms=9999", 1).replace("child_ms=100", "child_ms=9999", 1)
        self.assertEqual(verify(frames, START, last), ALL)

    def test_endpoints_and_echo_identity(self):
        frames, output = second()
        self.reject(frames[:4] + frames[5:], output)
        self.reject(frames[:4] + frames[4:5] + frames[4:], output)
        for index, raw in (
                (4, packet(4, PRIOR)), (6, packet(5, PRIOR)),
                (6, packet(5, NEXT, host=IPv6Address("fd33::2"))),
                (6, packet(5, NEXT, seq=1)), (6, packet(5, NEXT, hops=63)),
                (6, A + frames[6][1][6:]), (6, packet(6, NEXT)),
                (7, packet(5, NEXT, B)), (7, packet(5, PRIOR, A)),
                (7, packet(5, NEXT, A, data=b"mismatch")), (7, packet(6, NEXT, A)),
                (7, frames[7][1][:-1] + b"\xff")):
            changed = frames.copy()
            changed[index] = frames[index][0], raw
            with self.subTest(index=index, raw=raw):
                self.reject(changed, output)

    def test_log_agreement(self):
        frames, output = second()
        row = next(line for line in output.splitlines(True) if line.startswith("second id=5 "))
        for change in ("", row + row, row.replace("via=A", "via=B"),
                       row.replace("selected=A", "selected=C"), row.replace("child_ms=100", "child_ms=251"),
                       row.replace("child_ms=100", "child_ms=-1"), row.replace("retries=0", "retries=-1"),
                       row.replace("retries=0", "retries=4294967296"),
                       row.replace("reply_ms=250", "reply_ms=251"), row.replace("id=5", "id=11")):
            with self.subTest(change=change):
                self.reject(frames, output.replace(row, change))
        missing, losses = second((False, True, True, True, True, True))
        self.reject(frames, losses)
        self.reject(missing, output)
        self.reject(missing, losses.replace("child_ms=100", "child_ms=10000", 1))
        self.reject(missing, losses.replace("reply_ms=-1", "reply_ms=-2"))


if __name__ == "__main__":
    unittest.main()
