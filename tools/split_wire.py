"""Check two routers' simultaneous LAN publications in a classic Ethernet pcap.

python3 tools/split_wire.py lan.pcap _demo._udp \
    --router fe80::1 desk left 12345 v=1 fd31:42:1::1 \
    --router fe80::2 lamp right 12346 v=2 fd31:42:1::2

Each router supplies its link-local source, instance label, host label (omit
.local), port, one literal TXT string and IPv6 address. Use a steady capture
with distinct instances and hosts. Only multicast responses count. Both sets
of records must still be live at the last mDNS packet. With --withdrawn
instead check a goodbye from router two, a fresh post-TTL browse answered
by router one and a repeat probe at least two seconds later. This checks LAN
evidence only and cannot establish Thread browse results or SRP ownership.
"""
import argparse
from ipaddress import IPv6Address
from pathlib import Path
import re

from discovery_trial import GROUP, SECOND, check_link
from mdns_pcap import packets
from mdns_wire import AAAA, PTR, SRV, TXT, records, require


class WithdrawalWindow:
    """Carry the longest observed lamp lifetime across one split trial."""

    def __init__(self, limit=180):
        self.limit = limit
        self.expiry = 0

    def observe(self, now, ttl):
        require(ttl <= self.limit, "departing publication exceeds withdrawal TTL budget")
        if ttl:
            self.expiry = max(self.expiry, now + ttl * SECOND)


class MissingProbes(ValueError):
    """A live tap may not yet have published both complete query frames."""


def label(value):
    data = value.encode()
    require(1 <= len(data) <= 63 and value.isprintable(), "invalid label")
    return data.lower()


def update_lifetime(latest, field, now, ttl):
    # Equal timestamps leave the order of different lifetimes unknown.
    previous = latest.get(field)
    expiry = now + ttl * SECOND
    require(previous is None or previous[0] != now or previous[1] == expiry,
            "conflicting lifetimes at the same timestamp")
    latest[field] = now, expiry


def check_restart(frames, browser, query, shared, expected, fields, restored, departing, window, *, initial=False):
    """Fresh multicast probes bracket silence or a complete post-restart answer."""
    probes = []
    live = {}
    latest = {}
    last_answer = None
    routers = {src for src, _ in expected.values()}
    for now, src, dst, packet in frames:
        if dst == GROUP and packet.lower() == query:
            require(src == browser, "competing browser probe")
            probes.append(now)
            continue
        if not restored:
            require(src not in routers, "gateway mDNS traffic while disabled")
        for owner, kind, ttl, value in records(packet, full_srv=True):
            if kind == PTR and owner != shared:
                continue
            key = value if kind == PTR else owner
            if kind == PTR:
                require((key, PTR) in fields, "unexpected instance in isolated browse")
            if (key, kind) not in fields:
                continue
            router, wanted = expected[key]
            require(restored and src == router and ttl and value == wanted[kind],
                    "unexpected LAN publication during restart")
            if window is not None and src == departing:
                window.observe(now, ttl)
            # Later announcements and direct replies can shorten a cached
            # lifetime, but cannot provide a missing timely multicast answer.
            if dst in (GROUP, browser) and len(probes) == 1:
                update_lifetime(latest, (key, kind), now, ttl)
            if dst == GROUP and len(probes) == 1 and 0 < now - probes[0] <= 2 * SECOND:
                live[key, kind] = now + ttl * SECOND
                last_answer = now
    if initial:
        require(len(probes) == 1, "need one initial browser probe")
        require(live.keys() == fields and now < min(live.values()) and all(now < end for _, end in latest.values()),
                "missing fresh initial answers")
        return 2
    if len(probes) < 2:
        raise MissingProbes("need two fresh probes two to ten seconds apart")
    require(len(probes) == 2 and 2 * SECOND <= probes[1] - probes[0] <= 10 * SECOND,
            "need two fresh probes two to ten seconds apart")
    if restored:
        require(live.keys() == fields and last_answer < probes[1] < min(live.values())
                and all(probes[1] < end for _, end in latest.values()),
                "missing fresh answers from both gateways")
    return 2 if restored else 0


def verify(stream, service, routers, *, initial=None, withdrawn=None, disabled=None, restored=None, subtypes=False,
           max_departing_ttl=None, window=None):
    """Check the two --router argument groups and return the publication count."""
    return _verify(stream, service, routers, initial=initial, withdrawn=withdrawn, disabled=disabled, restored=restored,
                   subtypes=subtypes, max_departing_ttl=max_departing_ttl, window=window)


def withdrawal_deadline(stream, service, routers, browser, *, max_departing_ttl=None, window=None):
    """Return the latest cache deadline in epoch ns once the goodbye is visible.

    This intermediate result only schedules fresh probes. Acceptance still
    requires verify() on the closed capture, including the probe replies.
    """
    require(browser is not None, "missing independent browser")
    return _verify(stream, service, routers, withdrawn=browser, scheduling=True,
                   max_departing_ttl=max_departing_ttl, window=window)


def _verify(stream, service, routers, *, initial=None, withdrawn=None, disabled=None, restored=None, scheduling=False,
            subtypes=False, max_departing_ttl=None, window=None):
    require(re.fullmatch(r"_[a-zA-Z0-9-]{1,15}\._(?:tcp|udp)", service), "invalid service type")
    shared = tuple(label(part) for part in service.split(".")) + (b"local",)
    expected = {}
    sources = []
    for source, instance, host, port, txt, address in routers:
        src, addr = IPv6Address(source), IPv6Address(address)
        require(src.is_link_local and src.scope_id is None and src not in sources, "invalid router source")
        require(addr.scope_id is None and (addr.packed[0] & 0xfe == 0xfc or addr.packed[0] & 0xe0 == 0x20),
                "expected ULA or global address")
        sources.append(src)
        name = (label(instance),) + shared
        target = (label(host), b"local")
        require("." not in host and name not in expected and target not in expected, "ambiguous names")
        require(re.fullmatch(r"[1-9][0-9]{0,4}", port) and int(port) <= 65535, "invalid port")
        require(1 <= len(txt.encode()) <= 255, "invalid TXT")
        expected[name] = (src, {PTR: name, SRV: (0, 0, int(port), target), TXT: (txt.encode(),)})
        expected[target] = (src, {AAAA: addr})
    require(len(sources) == 2, "need two routers")

    departing = sources[1]
    controls = [value for value in (initial, withdrawn, disabled, restored) if value is not None]
    require(len(controls) <= 1, "select one capture phase")
    if controls:
        browser = IPv6Address(controls[0])
        require(browser.is_link_local and browser.scope_id is None and browser not in sources,
                "expected a separate link-local browser")
        sources.append(browser)
        query = (bytes.fromhex("000000000001000000000000") +
                 b"".join(bytes([len(part)]) + part for part in shared) + b"\0\0\x0c\0\x01")
    check_link(stream, sources)
    fields = {(key, kind) for key, (_, wanted) in expected.items() for kind in wanted}
    memberships = set()
    if subtypes:
        require(not controls and service == "_demo._udp", "use a separate stable subtype capture")
        for instance, sub in ((b"desk", b"_both"), (b"lamp", b"_both"), (b"desk", b"_desk")):
            name = (instance,) + shared
            require(name in expected, "need desk and lamp")
            memberships.add((name, (sub, b"_sub") + shared))
        fields.update(memberships)
    if max_departing_ttl is not None:
        require((initial is not None or restored is not None or withdrawn is not None) and
                type(max_departing_ttl) is int and max_departing_ttl > 0,
                "TTL budget requires an active capture")
        require(window is None, "duplicate withdrawal TTL budget")
        window = WithdrawalWindow(max_departing_ttl)
    if initial is not None or disabled is not None or restored is not None:
        return check_restart(packets(stream), browser, query, shared, expected, fields, disabled is None,
                             departing, window, initial=initial is not None)
    if window is not None and withdrawn is not None and not scheduling:
        # The full trial must retain the same pre-removal evidence that
        # authorized removal live. The first goodbye can be a host AAAA.
        def prefix():
            for frame in packets(stream):
                _, src, _, packet = frame
                if src == departing and any(
                        not ttl and ((value if kind == PTR else owner), kind) in fields
                        for owner, kind, ttl, value in records(packet, full_srv=True)):
                    break
                yield frame

        check_restart(prefix(), browser, query, shared, expected, fields, True, departing, window)
        stream.seek(0)
    expires = {}
    complete = False
    goodbye = probe = answered_probe = None
    last_expiry = window.expiry if window is not None else 0
    first_probe = None
    final_probes = 0
    last_answer = None
    fresh = {}
    latest = {}
    now = 0
    for now, src, dst, packet in packets(stream):
        if dst != GROUP and withdrawn is None and window is None:
            continue
        if withdrawn is not None and dst == GROUP and packet.lower() == query:
            require(src == browser, "competing browser probe")
            if goodbye is None:
                if window is not None and first_probe is None:
                    # A full-lifetime refresh may have reached the browser
                    # between captures, before this continuous observation.
                    first_probe = now
                    last_expiry = max(last_expiry, now + window.limit * SECOND)
                continue
            if window is not None:
                require(now > max(goodbye, last_expiry), "browse before cache expiry")
                final_probes += 1
                require(final_probes <= 2, "extra post-expiry probe")
                if final_probes == 2:
                    require(2 * SECOND <= now - probe <= 10 * SECOND, "invalid post-expiry probe interval")
                    require(answered_probe == probe and last_answer < now < min(fresh.values())
                            and all(now < end for _, end in latest.values()),
                            "missing live answer to first post-expiry probe")
            elif now <= max(goodbye, last_expiry):
                continue
            # Only the same browser on this VLAN can close the observation.
            if answered_probe is not None and now - answered_probe >= 2 * SECOND:
                complete = True
            probe = now
            fresh.clear()
            continue
        # The native responder can append the host AAAA goodbye before
        # the service PTR, including in a separate packet. Compare against
        # the last positive lifetimes, before processing this response.
        both = expires.keys() == fields and min(expires.values()) > now
        for owner, kind, ttl, value in records(packet, full_srv=True):
            if kind == PTR and owner != shared:
                if subtypes and owner[1:] == (b"_sub",) + shared:
                    require((value, owner) in memberships and src == expected[value][0] and ttl,
                            "unexpected or withdrawn subtype membership")
                    expires[value, owner] = now + ttl * SECOND
                continue
            key = value if kind == PTR else owner
            if (subtypes or withdrawn is not None) and kind == PTR:
                require((key, PTR) in fields, "unexpected instance in isolated browse")
            if key not in expected:
                continue
            router, wanted = expected[key]
            if kind not in wanted:
                continue
            require(src == router and value == wanted[kind], "conflicting LAN publication")
            if subtypes:
                require(ttl, "withdrawal during stable subtype capture")
            if window is not None and src == departing:
                window.observe(now, ttl)
            if withdrawn is not None and src != departing and dst in (GROUP, browser):
                # A directed goodbye invalidates this browser's evidence
                # even after the closing probe, just like a multicast one.
                require(ttl, "surviving registration withdrawn")
                if probe is not None:
                    update_lifetime(latest, (key, kind), now, ttl)
            if dst != GROUP:
                # A unicast answer can refresh a browser's cache but cannot
                # prove the multicast browse worked or the service withdrew.
                if src == departing and ttl:
                    require(goodbye is None, "withdrawn registration reappeared")
                    last_expiry = max(last_expiry, now + ttl * SECOND)
                continue
            if ttl or withdrawn is None:
                expires[key, kind] = now + ttl * SECOND
            if withdrawn is None:
                continue
            if src == departing:
                if ttl:
                    require(goodbye is None, "withdrawn registration reappeared")
                    last_expiry = max(last_expiry, expires[key, kind])
                elif goodbye is None:
                    require(both, "missing simultaneous publications before withdrawal")
                    if kind == PTR:
                        goodbye = now
            else:
                if probe is not None and 0 < now - probe <= 2 * SECOND:
                    fresh[key, kind] = expires[key, kind]
                    last_answer = now
                    if len(fresh) == 4 and min(fresh.values()) > now and answered_probe is None:
                        answered_probe = probe
    if scheduling:
        return None if goodbye is None else max(goodbye, last_expiry)
    if withdrawn is not None:
        if window is not None:
            require(final_probes == 2, "need two post-expiry probes")
        require(complete, "missing complete post-expiry browse with two seconds of observation")
        return 1
    require(expires.keys() == fields and min(expires.values()) > now, "missing or expired LAN publication")
    return 2


def main():
    parser = argparse.ArgumentParser(description="Verify two LAN mDNS publications in a saved Ethernet pcap.")
    parser.add_argument("capture", type=Path)
    parser.add_argument("service")
    parser.add_argument("--withdrawn", metavar="BROWSER", help="second router withdrawn, first still publishing")
    parser.add_argument("--subtypes", action="store_true", help="also check _both and _desk subtype membership")
    parser.add_argument("--router", action="append", nargs=6, required=True,
                        metavar=("SRC", "INSTANCE", "HOST", "PORT", "TXT", "AAAA"))
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as stream:
            verify(stream, args.service, args.router, withdrawn=args.withdrawn, subtypes=args.subtypes)
    except (OSError, ValueError):
        parser.error("check LAN capture and two router specifications")
    if args.subtypes:
        print("PASS  shared and desk-only subtype membership on Ethernet")
    print("PASS  withdrawal and fresh post-TTL LAN browse" if args.withdrawn else
          "PASS  two simultaneous LAN mDNS publications")


if __name__ == "__main__":
    main()
