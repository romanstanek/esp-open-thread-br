"""Observe completion of the one-shot Waveshare SRP removal, without retrying it."""
import re

from mdns_wire import require
from split_thread import address


def await_removal(exchange, clock, *, peer=None):
    """Require a cleared host, empty service list and still-running client.

    In the pinned OT client, Done acknowledges a queued removal. Only after
    the update completes does HandleUpdateDone clear the registered host
    and unlink its services. The caller separately checks the server and tap.
    """
    now = clock.monotonic_ns if hasattr(clock, "monotonic_ns") else clock.time_ns
    start = now()
    previous = start
    timeout = 30 * 10**9

    def read(field):
        nonlocal previous
        reply = exchange("waveshare", "ot srp client " + field)
        stamp = now()
        require(previous <= stamp <= start + timeout, "client removal deadline missed")
        previous = stamp
        require(isinstance(reply, str), "missing SRP reply")
        lines = [line.strip() for line in reply.splitlines() if line.strip()]
        require(lines and lines[-1] == "Done", "incomplete SRP reply")
        return lines[:-1]

    for attempt in range(31):
        host = read("host")
        if host == ["name:(null), state:Removed, addrs:[]"]:
            require(not read("service"), "unexpected services after removal")
            require(read("state") == ["Enabled"], "SRP client stopped during removal")
            return
        match = len(host) == 1 and re.fullmatch(
            r'name:"right", state:(?:ToRemove|Removing), addrs:\[([0-9a-fA-F:]+)\]', host[0])
        require(match, "unexpected host during removal")
        try:
            current = address(match[1])
        except ValueError:
            raise ValueError("invalid removing host address") from None
        require(peer is None or peer == current, "removing host changed address")
        peer = current
        if attempt < 30 and previous < start + timeout:
            clock.sleep(min(1, (start + timeout - previous) / 10**9))
        else:
            break
    raise ValueError("SRP removal did not complete")
