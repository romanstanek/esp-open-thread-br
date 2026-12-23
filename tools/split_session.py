"""Own only the two mDNS toggles during a split discovery trial.

The caller owns both consoles and enforces a timeout for each exchange.
Nothing here starts an SRP server, removes a publisher or opens a port.
"""
from contextlib import ExitStack, contextmanager
import time

from mdns_wire import require
from split_trial import GATEWAYS, status


@contextmanager
def mdns(exchange, ports, *, clock=time):
    """Yield set_enabled(bool) after verifying the live, mDNS-off baseline."""
    require(isinstance(ports, dict) and ports.keys() == set(GATEWAYS)
            and all(type(p) is int and 1 <= p <= 65535 for p in ports.values()), "invalid SRP ports")
    ports = ports.copy()

    def read(board, enabled, cleanup=False):
        text = exchange(board, "lab srp status")
        require(isinstance(text, str), "missing SRP status")
        try:
            return status(text, ports[board], enabled, True)
        except ValueError:
            if not cleanup or board != "p4":
                raise
            # Waveshare may have removed lamp before the context exited.
            return status(text, ports[board], enabled, False)

    def settle(board, enabled, cleanup=False):
        # Opening and closing the lwIP socket is asynchronous. Retry only
        # unsettled status, never the command that requests a new socket.
        for attempt in range(21):
            try:
                return read(board, enabled, cleanup)
            except ValueError:
                if attempt == 20:
                    raise
                clock.sleep(.1)

    def check_off(board):
        final = settle(board, False, cleanup=True)
        if not dirty:
            require(final[1:] == current[board][1:], "unexpected mDNS cleanup counters")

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
            require(before[board][1:] == current[board][1:], "unexpected mDNS session change")
        dirty = True
        for board in GATEWAYS:
            exchange(board, "lab srp mdns " + ("on" if enabled else "off"))
        after = {board: settle(board, enabled) for board in GATEWAYS}
        for board, old in before.items():
            require(after[board] == old._replace(opened=old.opened + int(enabled)),
                    "unexpected mDNS transition counters")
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
                    cleanup.callback(exchange, board, "lab srp mdns off")
