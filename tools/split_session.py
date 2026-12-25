"""Own only the two mDNS toggles during a split discovery trial.

The caller owns both consoles and enforces a timeout for each exchange.
Nothing here starts an SRP server, removes a publisher or opens a port.
"""
from contextlib import ExitStack, contextmanager
import time

from mdns_wire import require
from split_trial import GATEWAYS, parse_status, status


@contextmanager
def mdns(exchange, ports, *, clock=time):
    """Yield set_enabled(bool) after verifying the live, mDNS-off baseline."""
    require(isinstance(ports, dict) and ports.keys() == set(GATEWAYS)
            and all(type(p) is int and 1 <= p <= 65535 for p in ports.values()), "invalid SRP ports")
    ports = ports.copy()

    now = clock.monotonic_ns if hasattr(clock, "monotonic_ns") else clock.time_ns

    def read(board, enabled):
        text = exchange(board, "lab srp status")
        require(isinstance(text, str), "missing SRP status")
        return status(text, ports[board], enabled, True)

    command_end = {}

    def toggle(board, enabled):
        try:
            exchange(board, "lab srp mdns " + ("on" if enabled else "off"))
        finally:
            # A timed-out cleanup command can still have taken effect.
            command_end[board] = now()

    def settle(board, enabled, old=None, cleanup=False):
        # Firmware allows 3000 ms for setup. Give each gateway one more
        # second to observe completion, including time spent in status calls.
        # Time spent on the other console counts against this board too.
        previous = command_end[board]
        deadline = previous + 4_000_000_000
        last = old
        timeout = "mDNS open deadline missed" if enabled else "mDNS release state deadline missed"
        while True:
            text = exchange(board, "lab srp status")
            stamp = now()
            require(previous <= stamp <= deadline, timeout)
            require(isinstance(text, str), "missing SRP status")
            try:
                sample, pending = parse_status(text, ports[board], enabled, True, allow_pending=True)
            except ValueError:
                if not cleanup or board != "p4":
                    raise
                # Waveshare may have removed lamp before the context exited.
                sample, pending = parse_status(text, ports[board], enabled, False, allow_pending=True)
            if old is not None:
                # Socket readiness and the open counter are sampled separately.
                # The counter may advance once during setup, never backwards.
                opens = sample.session.opened - old.session.opened
                if enabled and pending:
                    require(last.session.opened <= sample.session.opened <= old.session.opened + 1,
                            "unexpected pending mDNS open count")
                else:
                    require(opens == int(enabled), "unexpected mDNS open count")
                require(sample.follows(old, opens), "unexpected mDNS transition counters")
                sample.check_traffic(last)
                last = sample
            elif not dirty:
                require(sample.session == current[board].session, "unexpected mDNS cleanup counters")
            if not pending:
                return sample
            require(stamp < deadline, timeout)
            clock.sleep(min(.1, (deadline - stamp) / 1_000_000_000))
            previous = now()
            require(stamp < previous <= deadline, timeout)

    def check_off(board):
        settle(board, False, cleanup=True)

    current = {board: read(board, False) for board in GATEWAYS}
    active = False
    closed = False
    dirty = False

    def set_enabled(enabled):
        nonlocal active, dirty, current
        require(not closed and not dirty and type(enabled) is bool and enabled != active,
                "invalid split mDNS transition")
        before = {board: read(board, active) for board in GATEWAYS}
        for board in GATEWAYS:
            # DNS queries during the preceding phase are expected.
            require(before[board].session == current[board].session, "unexpected mDNS session change")
        dirty = True
        for board in GATEWAYS:
            toggle(board, enabled)
        after = {board: settle(board, enabled, before[board]) for board in GATEWAYS}
        current, active, dirty = after, enabled, False

    try:
        yield set_enabled
    finally:
        closed = True
        if active or dirty:
            # A command timeout can occur after the radio applied it.
            # One broken console must not strand the other socket.
            with ExitStack() as cleanup:
                for board in GATEWAYS:
                    cleanup.callback(check_off, board)
                for board in GATEWAYS:
                    cleanup.callback(toggle, board, False)
