"""Read a complete automatic gateway 'lab stats' reply for a Matter trial."""
from ipaddress import IPv6Network
import re


def _counters(line, fields, *, prefix=""):
    """Match firmware field order and canonical unsigned 32-bit decimal output."""
    keys = fields.split()
    pattern = " ".join(key + r"=(0|[1-9][0-9]{0,9})" for key in keys)
    match = re.fullmatch(re.escape(prefix) + pattern, line)
    if not match or any(int(value) > 0xffffffff for value in match.groups()):
        raise ValueError("invalid lab stats counters")
    return dict(zip(keys, map(int, match.groups())))


def parse_stats(reply: str):
    """Return the ready prefixes, current Matter permission and boot service totals."""
    if not isinstance(reply, str):
        raise ValueError("missing lab stats")
    lines = iter(reply.replace("\r\n", "\n").removesuffix("\n").split("\n"))

    def take():
        line = next(lines, None)
        if not line:
            raise ValueError("incomplete lab stats")
        return line

    def expect(line):
        if take() != line:
            raise ValueError("unexpected automatic gateway state")

    # infra_status precedes lab_stats in automatic mode. Arming the manager
    # clears the previous withdrawal result, including after a handoff.
    expect("withdrawal_ra=none cleanup=none")
    routes = re.fullmatch(r"routes ready ethernet=([0-9a-fA-F:]+/64) thread=([0-9a-fA-F:]+/64)", take())
    if not routes:
        raise ValueError("missing automatic routes")
    try:
        ethernet, thread = map(IPv6Network, routes.groups())
    except ValueError:
        raise ValueError("invalid automatic prefixes") from None
    if ethernet == thread or not all(net.subnet_of(IPv6Network("fc00::/7")) or
                                     net.subnet_of(IPv6Network("2000::/3")) for net in (ethernet, thread)):
        raise ValueError("expected distinct unicast prefixes")
    expect("Route update failures=0")
    _counters(take(), "sent received dropped", prefix="ND ")
    _counters(take(), "rio64_positive rio64_zero rejected failed", prefix="RA ")
    _counters(take(), "requests replies denied", prefix="lab enabled=1 ")
    _counters(take(), "reverse_requests reverse_replies", prefix="manual_reverse_echo=0 ")
    expect("auto_reverse_echo=0")
    service = _counters(take(), "service_requests service_replies service_errors service_unreachable",
                        prefix="manual_service=off ")
    active = _counters(take(), "auto_matter")["auto_matter"]
    matter = _counters(take(), "matter_grants matter_remaining_ms matter_peers")
    expect("manual_service_reports=0")
    _counters(take(), "promotions enqueued reinjected expired cancelled full no_memory max_wait_ms",
              prefix="election ")
    if next(lines, None) is not None:
        raise ValueError("extra lab stats output")
    grants, remaining, peers = matter.values()
    if not ((active == 0 and remaining == peers == 0) or
            (active == 1 and grants and 1 <= remaining <= 300_000 and peers in (1, 2))):
        raise ValueError("inconsistent Matter grant")
    return dict(ethernet=ethernet, thread=thread, grants=grants, remaining_ms=remaining, peers=peers,
                requests=service["service_requests"], replies=service["service_replies"],
                errors=service["service_errors"], unreachable=service["service_unreachable"])
