#!/usr/bin/env python3
"""Check saved Thread-side DNS-SD responses for an isolated Mac publisher.

python3 tools/reverse_thread.py [--update] TRANSCRIPT TOKEN SERVER IPV6

Use one unprefixed OpenBR CLI transcript. For _obrbench._udp.default.service.arpa.
browse and resolve desk-TOKEN, then browse and resolve lamp-TOKEN, then
browse once after removal. Use explicit SERVER and port 53 for each command.
With --update, repeat the desk browse and resolution after changing just
TXT from v=1 to v=3, before the rename to lamp (v=2).
With --update-wire PCAP SOURCE, also check a receiver-side Ethernet
capture of the desk phase ending before rename. SOURCE is the publisher's
unscoped link-local IPv6 address.
With --lifecycle PCAP SOURCE PROXY MARKERS STATUS and --update, correlate
the full capture with timed actions and two proxy socket observations.
Add --silent DISABLED_STATUS for the separate disabled-proxy and silent
expiry trial. Include its initial disabled browse in the transcript and
a third active status line before publisher isolation in STATUS.
The final named response must contain no instances and end in Done.
Proxy shutdown can also complete a pending browse with an empty response.
Verify continuous proxy operation and LAN withdrawal separately.
"""
import argparse
from collections import deque
from ipaddress import IPv6Address
from pathlib import Path
import re

from discovery_trial import GROUP, SECOND, check_link, link_senders
from mdns_pcap import packets, packets_with_mac
from mdns_wire import AAAA, PTR, SRV, TXT, records, require

DOMAIN = "default.service.arpa."
SERVICE = "_obrbench._udp." + DOMAIN
TTL = r"([1-9][0-9]{0,9})"


def address(value):
    try:
        ip = IPv6Address(value)
    except ValueError:
        raise ValueError("invalid trial address") from None
    require(ip.scope_id is None and ip.packed[0] == 0xfd and any(ip.packed[8:]),
            "expected an unscoped fd00::/8 host")
    return ip


def verify(text, token, server, ipv6, *, update=False, silent=False):
    """Return the explicit resolution TTL sets in trial order."""
    require(isinstance(token, str) and re.fullmatch("[0-9a-f]{8}", token), "invalid trial token")
    server, publisher = address(server), address(ipv6)
    require(server != publisher, "server and publisher must differ")
    lines = deque(line.strip() for line in text.splitlines() if line.strip())

    def take():
        require(lines, "incomplete transcript")
        return lines.popleft()

    def expect(expected):
        require(take() == expected, "unexpected DNS response")

    def query(*args):
        words = take().split()
        require(words[:-2] == ["ot", "dns", *args, SERVICE] and words[-1] == "53" and
                address(words[-2]) == server, "unexpected DNS command or server")

    def browse():
        query("browse")
        expect("DNS browse response for " + SERVICE)

    def record(prefix):
        match = re.fullmatch(re.escape(prefix) + TTL, take())
        require(match and int(match[1]) <= 0xffffffff, "invalid DNS record or TTL")
        return int(match[1])

    def details(port, version, *, inline=False):
        srv = record(f"Port:{port}, Priority:0, Weight:0, TTL:")
        expect(f"Host:obr-{token}.{DOMAIN}")
        line = take()
        # The pinned CLI prints an unspecified address when the browse
        # response has SRV but no additional AAAA. Require a live AAAA on servicehost.
        if inline and line == "HostAddress:0:0:0:0:0:0:0:0 TTL:0":
            aaaa = None
        else:
            host = re.fullmatch(r"HostAddress:(\S+) TTL:" + TTL, line)
            require(host and address(host[1]) == publisher and int(host[2]) <= 0xffffffff,
                    "invalid publisher address or TTL")
            aaaa = int(host[2])
        # OpenThread prints the TXT value bytes in hexadecimal.
        txt = record(f"TXT:[v=3{version}] TTL:")
        return dict(srv=srv, txt=txt, aaaa=aaaa)

    results = []
    if silent:
        require(update, "silent trial requires update")
        browse()
        expect("Error 23: NotFound")
    stages = [("desk", 12345, 1), ("lamp", 12346, 2)]
    if update:
        stages.insert(1, ("desk", 12345, 3))
    for stem, port, version in stages:
        label = f"{stem}-{token}"
        browse()
        expect(label)
        # Browse may include service info as additional records.
        if lines and lines[0].startswith("Port:"):
            details(port, version, inline=True)
        expect("Done")
        query("servicehost", label)
        expect(f"DNS service resolution response for {label} for service {SERVICE}")
        results.append(details(port, version))
        expect("Done")

    # HandleDnsBrowseResponse prints its header even on a DNS client error.
    browse()
    expect("Done")
    require(not lines, "unexpected extra transcript records")
    return results


def verify_update(stream, source, token, ipv6):
    """Require a live desk registration before a later multicast TXT replacement."""
    source = IPv6Address(source)
    require(source.is_link_local and not source.scope_id, "invalid publisher source")
    require(re.fullmatch("[0-9a-f]{8}", token), "invalid trial token")
    service = (b"_obrbench", b"_udp", b"local")
    desk = (b"desk-" + token.encode(), *service)
    host = (b"obr-" + token.encode(), b"local")
    expected = {(service, PTR): desk, (desk, SRV): (12345, host),
                (host, AAAA): address(ipv6), (desk, TXT): (b"v=1",)}
    check_link(stream, [source])
    live = {}
    complete = previous_txt = updated = None
    for now, src, dst, payload in packets(stream):
        # Check before allowing a same-packet refresh to mask an expiry.
        if complete is not None:
            require(min(live.values()) > now, "registration expired during update")
        for owner, kind, ttl, value, flush in records(payload, with_flush=True):
            key = owner, kind
            if key not in expected:
                continue
            require(src == source and ttl, "conflict or withdrawal during desk update")
            if kind == TXT and value == (b"v=1",):
                previous_txt = now
            if kind == TXT and value == (b"v=3",) and updated is None:
                require(dst == GROUP and flush and complete is not None and now > complete
                        and now > previous_txt,
                        "missing cache flush or prior complete registration")
                updated = now
                expected[key] = value
            require(value == expected[key], "unexpected registration change")
            if dst == GROUP:
                live[key] = now + ttl * SECOND
        if complete is None and live.keys() == expected.keys() and min(live.values()) > now:
            complete = now
    require(updated is not None, "missing TXT replacement")


PHASES = ("desk", "update", "updated", "rename", "lamp", "remove", "empty", "done")
SILENT_PHASES = ("disabled", "disabled_done", "desk", "update", "updated", "rename",
                 "lamp", "isolate", "empty", "done")


def verify_lifecycle(stream, source, proxy, token, ipv6, markers, *, silent=False):
    """Check explicit withdrawal or silent expiry on an isolated Ethernet link."""
    source, proxy = IPv6Address(source), IPv6Address(proxy)
    require(source != proxy and all(ip.is_link_local and not ip.scope_id for ip in (source, proxy)),
            "invalid publisher or proxy")
    require(re.fullmatch("[0-9a-f]{8}", token), "invalid trial token")
    phases = SILENT_PHASES if silent else PHASES
    require(set(markers) == set(phases), "missing trial markers")
    times = [markers[p] for p in phases]
    require(all(type(t) is int and t > 0 for t in times) and times == sorted(set(times)),
            "invalid trial times")
    desk, update, updated, rename, lamp, stop_lamp, empty, done = times[-8:]
    # Learn both stable multicast senders over the whole capture. The
    # first proxy query can occur after the disabled window.
    end, senders = link_senders(stream, (source, proxy))
    require(end >= done, "capture ends before final browse")
    service = (b"_obrbench", b"_udp", b"local")
    old, new = ((label + token.encode(), *service) for label in (b"desk-", b"lamp-"))
    host = (b"obr-" + token.encode(), b"local")
    expected = {(old, SRV): (12345, host), (new, SRV): (12346, host),
                (new, TXT): (b"v=2",), (host, AAAA): address(ipv6)}
    live, withdrawn, last = {}, set(), {}
    latest = desk_expiry = 0
    changed = queried = enabled_query = False
    checks = deque([(desk, old), (update, old), (updated, old), (rename, old),
                    (lamp, new), (stop_lamp, new)])
    if silent:
        disabled, disabled_done = times[:2]
        checks.extendleft([(disabled_done, old), (disabled, old)])
    question = b"\x09_obrbench\x04_udp\x05local\0\0\x0c"

    def active(instance, stamp):
        return (all(live.get((instance, kind), 0) > stamp for kind in (PTR, SRV, TXT))
                and live.get((host, AAAA), 0) > stamp)

    for now, src, dst, payload, mac in packets_with_mac(stream):
        while checks and checks[0][0] <= now:
            stamp, instance = checks.popleft()
            require(active(instance, stamp), "missing live registration at marker")
        # A refresh at expiry cannot hide a gap in the live desk update.
        if times[0] < now < rename:
            require(active(old, now), "registration expired during desk phase")
        if silent and disabled <= now <= disabled_done:
            require(src != proxy and mac != senders.get(proxy.packed), "proxy traffic during disabled browse")
        if silent and stop_lamp <= now <= done:
            require(src != source and mac != senders.get(source.packed), "publisher still visible during isolation")
        if src == proxy and dst == GROUP:
            # Isolated fresh browse, one PTR question without known answers.
            if (payload[:12] == bytes.fromhex("000000000001000000000000")
                    and payload[12:-2].lower() == question and payload[-2:] in (b"\0\1", b"\x80\1")):
                queried |= empty < now < done
                enabled_query |= desk < now < update
        for owner, kind, ttl, value, flush in records(payload, with_flush=True):
            if owner == service and kind == PTR:
                require(value in (old, new), "unexpected instance")
                instance = value
            elif (owner, kind) in expected or (owner, kind) == (old, TXT):
                instance = owner
            else:
                continue
            require(src == source and now not in times, "conflicting source or ambiguous timing")
            if silent:
                require(now < stop_lamp, "publisher traffic after isolation")
            key = instance, kind
            require(last.get(key, (None,))[0] != now or last[key] == (now, ttl, value),
                    "ambiguous record change")
            last[key] = now, ttl, value
            if key == (old, TXT):
                if not changed and value == (b"v=3",):
                    require(update < now < updated and ttl and flush and dst == GROUP and active(old, now),
                            "invalid live TXT replacement")
                    changed = True
                require(value == ((b"v=3",) if changed else (b"v=1",)), "stale desk TXT")
            elif kind != PTR:
                require(value == expected[key], "unexpected service data")
            if instance == new:
                require(now > rename, "premature lamp registration")
            stop = rename if instance == old else stop_lamp
            if not ttl:
                require(now > stop and dst == GROUP, "unexpected withdrawal")
                if instance == old:
                    require(now < lamp or key in withdrawn, "late desk withdrawal")
                require(now < empty or key in withdrawn, "late lamp withdrawal")
                withdrawn.add(key)
                continue
            require(now < stop, "stale publication")
            expiry = now + ttl * SECOND
            latest = max(latest, expiry)
            if instance == old:
                desk_expiry = max(desk_expiry, expiry)
            if dst == GROUP:
                live[key] = expiry
    require(not checks and changed and queried, "missing update or fresh proxy browse")
    if silent:
        require(enabled_query, "missing fresh browse after proxy activation")
    require(len(withdrawn) == (3 if silent else 7), "missing service or host goodbye")
    require(lamp > desk_expiry and empty > latest, "browse before natural expiry")


class PrivateParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid trial arguments. See --help.\n")


def main():
    parser = PrivateParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                           allow_abbrev=False)
    parser.add_argument("--update", action="store_true", help="require the intermediate desk TXT update")
    wire = parser.add_mutually_exclusive_group()
    wire.add_argument("--update-wire", nargs=2, metavar=("PCAP", "SOURCE"),
                      help="also verify the desk advertisement and update with --update")
    wire.add_argument("--lifecycle", nargs=5, metavar=("PCAP", "SOURCE", "PROXY", "MARKERS", "STATUS"),
                      help="verify update, rename, removal and proxy browse with --update")
    parser.add_argument("--silent", type=Path, metavar="DISABLED_STATUS",
                        help="with --lifecycle check disabled browse and silent expiry instead of removal")
    parser.add_argument("transcript", type=Path)
    parser.add_argument("token")
    parser.add_argument("server")
    parser.add_argument("ipv6")
    args = parser.parse_args()
    if (args.update_wire or args.lifecycle) and not args.update:
        parser.error("wire checks require --update")
    if args.silent and not args.lifecycle:
        parser.error("--silent requires --lifecycle")
    try:
        results = verify(args.transcript.read_text(encoding="utf-8"), args.token, args.server, args.ipv6,
                         update=args.update, silent=bool(args.silent))
        if args.update_wire:
            path, source = args.update_wire
            with Path(path).open("rb") as stream:
                verify_update(stream, source, args.token, args.ipv6)
        if args.lifecycle:
            from reverse_proxy import verify_proxy
            path, source, proxy, marks, status = args.lifecycle
            markers = {}
            for line in Path(marks).read_text(encoding="ascii").splitlines():
                phase, stamp = line.split()
                require(phase not in markers and stamp.isdecimal(), "invalid trial marker")
                markers[phase] = int(stamp)
            with Path(path).open("rb") as stream:
                verify_lifecycle(stream, source, proxy, args.token, args.ipv6, markers, silent=bool(args.silent))
            with Path(status).open(encoding="ascii") as lines:
                if args.silent:
                    from reverse_proxy import verify_silent
                    with args.silent.open(encoding="ascii") as disabled:
                        verify_silent(disabled, lines, markers)
                else:
                    verify_proxy(lines, markers["empty"], markers["done"])
    except (ValueError, OSError):
        parser.exit(2, "Invalid trial inputs or incomplete DNS evidence.\n")
    if args.update_wire:
        print("PASS  multicast desk TXT replacement with live PTR, SRV and AAAA")
    if args.silent:
        print("PASS  disabled browse, live discovery, silent expiry and fresh proxy query")
    elif args.lifecycle:
        print("PASS  LAN update, rename, withdrawals and post-TTL proxy query with socket checks")
    for index, values in enumerate(results, 1):
        print(f"Resolution {index} TTLs SRV={values['srv']} TXT={values['txt']} AAAA={values['aaaa']}")
    count = "three" if args.update else "two"
    print(f"PASS  {count} Thread resolutions and a successful empty final browse")


if __name__ == "__main__":
    main()
