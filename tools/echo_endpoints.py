"""Shared endpoint requirements for routed Ethernet-to-Thread echo evidence."""
from ipaddress import IPv6Address


def require_routed_pair(host, peer):
    for address in (host, peer):
        if not isinstance(address, IPv6Address) or address.scope_id is not None:
            raise ValueError("expected unscoped IPv6 endpoints")
        data = address.packed
        if not any(data[8:]) or not (data[0] & 0xfe == 0xfc or data[0] & 0xe0 == 0x20):
            raise ValueError("expected unicast IPv6 endpoints")
    if host.packed[:8] == peer.packed[:8]:
        raise ValueError("expected separate wired and Thread prefixes")
