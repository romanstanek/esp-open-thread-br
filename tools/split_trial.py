"""Record and replay the four-board split discovery trial on an isolated link.

The existing console owner calls collect() once per phase. No port is
opened here. The CLI only replays saved records and four Ethernet captures.
"""
import argparse
from contextlib import redirect_stdout
from io import StringIO
from ipaddress import IPv6Address
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import NamedTuple

import btmf_fleet
from handoff_peers import qualified_candidate
from matter_stats import _counters
from mdns_pcap import _frames, ipv6_vlan
from mdns_wire import require
from restore_trial import status_boot_id
import split_publishers
import split_thread
import split_wire

GATEWAYS = ("mp10", "p4")
OBSERVERS = ("s3", "waveshare")
PHASES = {"local": "local", "both": "both", "disabled": "local",
          "restored": "both", "withdrawn": "withdrawn"}


class Session(NamedTuple):
    opened: int
    open_failures: tuple
    forced_stops: int


class Snapshot(NamedTuple):
    dns: tuple
    session: Session
    traffic: tuple

    def follows(self, old, opens=0):
        return self.dns == old.dns and self.session == old.session._replace(opened=old.session.opened + opens)

    def check_traffic(self, old, *, tx=0, rx=0):
        # Background traffic may advance on either gateway. Check minimum
        # progress through both OpenThread and the Ethernet socket.
        require(all(new - previous >= delta for new, previous, delta in
                    zip(self.traffic, old.traffic, (tx, rx, tx, rx), strict=True)),
                "missing or inconsistent mDNS traffic")


def status(reply, port, enabled, live):
    """Require the five-line manual mDNS session used by the split trial."""
    snapshot, _ = parse_status(reply, port, enabled, live, allow_pending=False)
    return snapshot


def parse_status(reply, port, enabled, live, *, allow_pending):
    """Return the observed counters and whether TCP/IP has yet to open or release the PCB."""
    rows = [line.strip() for line in reply.splitlines() if line.strip()]
    require(not any(line.startswith("mdns_follow=") for line in rows),
            "unexpected automatic mDNS rearm in split trial")
    require(len(rows) == 5)
    count = int(live)
    require(rows[0] == f"srp state=running owned=1 port={port} mode=unicast hosts={count} services={count}")
    require(rows[4] == "mdns_required=0")

    def values(line, keys):
        match = re.fullmatch(" ".join(key + r"=([0-9]{1,10})" for key in keys.split()), line)
        require(match)
        result = tuple(map(int, match.groups()))
        require(max(result) <= 0xffffffff)
        return result

    counters = values(rows[1], "dnssd_success dnssd_srp dnssd_name_error dnssd_failure")
    mdns = values(rows[2].removeprefix("mdns "), "enabled owned bound listening tx_multicast "
                  "tx_unicast tx_dropped rx rx_dropped open_failed")
    *backend, released = values(rows[3].removeprefix("mdns_lwip "), "bound open socket opened open_failed "
                                "tx tx_dropped rx rx_dropped stale stops released")
    require(rows[2].startswith("mdns ") and rows[3].startswith("mdns_lwip "))
    require(mdns[:4] == (enabled, enabled, backend[0], enabled))
    require(backend[0] in (0, 1) and (not enabled or backend[0]) and backend[1] == enabled)
    socket = backend[2]
    require(socket in (0, 1) and (enabled or not socket))
    # A close request clears socket before the TCP/IP thread releases the PCB.
    require(released in (0, 1) and (not enabled or not released), "unexpected mDNS socket release state")
    pending = not (socket if enabled else released)
    require(allow_pending or not pending, "missing socket open" if enabled else "unexpected mDNS socket release state")
    require(not socket or backend[3] > 0, "missing socket open")
    session = Session(backend[3], (mdns[-1], backend[4]), backend[-1])
    # OpenThread multicast TX, delivered RX, lwIP successful TX and accepted RX.
    return Snapshot(counters, session, (mdns[4], mdns[7], backend[5], backend[7])), pending


def identities(registration_dir):
    """Use the status rows already checked against the four firmware images."""
    result = {}
    for board in (*GATEWAYS, *OBSERVERS):
        lines = [row.strip() for row in (registration_dir / (board + ".log")).read_text().splitlines()
                 if row.strip()]
        start = lines.index("lab status") + 1
        stop = next((i for i in range(start, len(lines)) if lines[i].startswith("lab enabled=")), None)
        require(stop is not None, "missing registration status")
        result[board] = lines[start:stop]
    return result


GROUP_STATUS = "lab group status"
PERMISSIONS = ("manual_reverse_echo=", "auto_reverse_echo=", "manual_service=",
               "auto_matter=", "matter_grants=", "manual_service_reports=")


def group_off(reply):
    # group_close clears active/joined/pending but retains the old port
    # and lifetime counters, including the cumulative enqueue count.
    require(isinstance(reply, str), "missing group status")
    fields = _counters(reply.strip(), "active joined port queued sent dropped ethernet errors rejected pending",
                       prefix="group ")
    require(fields["port"] <= 65535 and not any(fields[k] for k in ("active", "joined", "pending")),
            "group forwarding not idle")
    return fields


def permissions_off(lines):
    require(len(lines) == len(PERMISSIONS), "incomplete forwarding status")
    _counters(lines[0], "reverse_requests reverse_replies", prefix="manual_reverse_echo=0 ")
    _counters(lines[2], "service_requests service_replies service_errors service_unreachable",
              prefix="manual_service=off ")
    matter = _counters(lines[4], "matter_grants matter_remaining_ms matter_peers")
    require(lines[1] == "auto_reverse_echo=0" and lines[3] == "auto_matter=0" and
            lines[5] == "manual_service_reports=0" and not matter["matter_remaining_ms"] and
            not matter["matter_peers"], "unexpected discovery forwarding permission")


def check_idle(board, group, permissions, forwarding):
    permissions_off(permissions)
    # Historical counts are fine. A new grant can expire before the
    # next read, leaving only the changed grant count behind.
    sample = (group, permissions)
    require(forwarding.setdefault(board, sample) == sample, "forwarding changed during discovery")


def check_hosts(exchange, expected, forwarding):
    for board, identity in expected.items():
        group = group_off(exchange(board, GROUP_STATUS))
        rows = exchange(board, "lab status").splitlines()
        boundary = len(identity)
        require(len(rows) > boundary and rows[:boundary] == identity and re.fullmatch(
            rf"lab enabled={int(board in GATEWAYS)} requests=\d+ replies=\d+ denied=\d+", rows[boundary]),
            "topology changed during discovery")
        check_idle(board, group, rows[boundary+1:], forwarding)


def status_excerpt(reply):
    # Use the same filter as registration. Keep unrelated console state
    # out of the saved DNS transcript.
    require(isinstance(reply, str), "missing command reply")
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    require(lines and not any(line.startswith(("Error", "open-br>", "ot ", "lab status", "lab srp status"))
                              for line in lines), "incomplete or echoed command")
    # A publisher waiting for carrier can still arm itself on this boot.
    # Completed restore history survives a later intentional lab stop.
    restore = [line for line in lines if line.startswith("boot_restore=")]
    require(not restore or (len(restore) == 1 and restore[0].split()[0] in
                            ("boot_restore=not_started", "boot_restore=armed", "boot_restore=unarmed")),
            "pending or ambiguous boot restore")
    # An idle boot has no infra_status row. A stopped AUTO gateway can
    # publish only after cleanup and any required withdrawal have succeeded.
    withdrawal = [line for line in lines if line.startswith("withdrawal_ra=")]
    if withdrawal:
        allowed = (("withdrawal_ra=none cleanup=none",) if any(line.startswith("routes ready") for line in lines)
                   else ("withdrawal_ra=none cleanup=ok", "withdrawal_ra=sent cleanup=ok"))
        require(len(withdrawal) == 1 and withdrawal[0] in allowed, "incomplete routing cleanup")
    require(not any(line.startswith("Route update failures=") and line != "Route update failures=0"
                    for line in lines), "route update failure")
    require(not (any(line.startswith("automatic routes inactive") for line in lines)
                 and any(line.startswith("routes ready") for line in lines)), "conflicting routes")
    # Validate placement before dropping unrelated status rows. Replay
    # checks the key and presence against the specific board and ELF.
    key = "p4_boot_id" if any(line.startswith("p4_boot_id") for line in lines) else "uart_boot_id"
    status_boot_id(lines, key)
    fields = ("app_elf_sha256=", "host=", "thread_router", key, "routes ready", "lab enabled=")
    return "\n".join(line for line in lines if line.startswith(fields + PERMISSIONS))


def phase(name, servers, peers, ports, exchange, expected, previous=None, *, forwarding, last_poll=None):
    """Run the identical sequence against live console adapters or saved responses."""
    mode = PHASES[name]
    check_hosts(exchange, expected, forwarding)
    labels = tuple(split_thread.PUBLISHERS)
    for board, server in zip(GATEWAYS, servers):
        lines = exchange(board, "ot ipaddr mleid").split()
        require(len(lines) == 2 and lines[1] == "Done" and split_thread.address(lines[0]) == server)
    for board, peer in zip(OBSERVERS, peers):
        lines = exchange(board, "ot ipaddr -v").strip().splitlines()
        require(lines and lines[-1].strip() == "Done")
        rows = [line.split() for line in lines[:-1] if line.strip()]
        require([r[1:] for r in rows if IPv6Address(r[0]) == peer] ==
                [["origin:slaac", "plen:64", "preferred:1", "valid:1"]])

    def snapshot():
        return [status(exchange(board, "lab srp status"), ports[board], mode != "local",
                       mode != "withdrawn" or board != "p4") for board in GATEWAYS]

    baseline = snapshot()
    if last_poll is not None:
        # The live driver polls during expiry. Check the first sample
        # before a new query can mask a counter decrease.
        for old, new in zip(last_poll, baseline, strict=True):
            new.check_traffic(old)
    if previous is not None:
        opens = int(name in ("both", "restored"))
        for old, new in zip(previous, baseline):
            require(new.follows(old, opens),
                    "unexpected mDNS session or DNS counters between phases")
            # Both publish before withdrawal. Then P4 sends its goodbye
            # and MP10 answers a fresh probe after the old records expire.
            if name == "withdrawn":
                new.check_traffic(old, tx=2, rx=1)
            else:
                new.check_traffic(old, tx=opens, rx=opens)
    count = 0
    for observer in OBSERVERS:
        transcript = []
        for i, server in enumerate(servers):
            wanted = {"local": (labels[i],), "both": labels, "withdrawn": ("desk",)}[mode]
            for label in (None, *wanted):
                op = "browse" if label is None else "servicehost " + label
                command = f"ot dns {op} {split_thread.SERVICE} {server} 53"
                transcript.extend([command, exchange(observer, command)])
                current = snapshot()
                require(current[1-i].follows(baseline[1-i]), "unexpected response on other gateway")
                require(current[i].session == baseline[i].session, "mDNS session changed during query")
                for old, new in zip(baseline, current):
                    new.check_traffic(old)
                successes, srp, errors, failures = (new - old for new, old in zip(current[i].dns, baseline[i].dns))
                local = (label or labels[i]) == labels[i] and not (mode == "withdrawn" and i == 1)
                require(successes > 0 and errors == failures == 0 and
                        (srp == successes if local else srp == 0), "inconsistent DNS response counters")
                baseline = current
                count += 1
        split_thread.verify("\n".join(transcript), servers, peers, mode)
    check_hosts(exchange, expected, forwarding)
    return count, baseline


def registration(directory, servers, peers, root, *, stage="registration"):
    try:
        with redirect_stdout(StringIO()):
            return split_publishers.verify(directory / stage, servers, peers, root)
    except SystemExit as error:
        raise ValueError("fleet verification failed") from error


def collect(directory, name, servers, peers, root, exchange):
    """exchange(board, command) returns one complete reply without echo or prompt."""
    require(name in PHASES and all(isinstance(a, IPv6Address) and not a.scope_id for a in servers + peers))
    ports = registration(directory, servers, peers, root)
    return record_phase(directory, name, servers, peers, ports, exchange)[0]


def record_phase(directory, name, servers, peers, ports, exchange, previous=None, *, expected=None,
                 forwarding=None, last_poll=None):
    """Continue an already verified session, checking counters before issuing queries."""
    require(name in PHASES, "unknown discovery phase")
    if expected is None:
        expected = identities(directory / "registration")
    path = directory / (name + ".jsonl")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as log:
        def ask(board, command):
            start = time.time_ns()
            reply = exchange(board, command)
            end = time.time_ns()
            require(isinstance(reply, str))
            if command == "lab status":
                reply = status_excerpt(reply)
            log.write(json.dumps([start, end, board, command, reply]) + "\n")
            log.flush()
            return reply
        return phase(name, servers, peers, ports, ask, expected, previous,
                     forwarding={} if forwarding is None else forwarding, last_poll=last_poll)


def lan(path, routers, lower, upper, *, window=None, **control):
    with path.open("rb") as stream:
        split_wire.verify(stream, "_demo._udp", routers, window=window, **control)
        stream.seek(0)
        sources = {IPv6Address(row[0]).packed for row in routers}
        if control:
            browser = IPv6Address(next(iter(control.values()))).packed
            sources.add(browser)
        links = {}
        directed = set()
        last = lower
        for stamp, frame in _frames(stream):
            require(lower < stamp < upper, "LAN capture outside phase")
            last = stamp
            tags = ipv6_vlan(frame)
            if tags is None:
                continue
            pos = 14 + len(tags) * 4
            src = frame[pos+8:pos+24]
            if src in sources:
                link = (tuple(tags), frame[6:12])
                require(links.setdefault(src, link) == link, "changed gateway link")
                if control and src != browser and frame[pos+24:pos+40] == browser:
                    directed.add(frame[:6])
        if "disabled" in control:
            require(browser in links)
        else:
            require(links.keys() == sources)
        if directed:
            require(directed == {links[browser][1]}, "wrong browser destination MAC")
        return links, last


def router_specs(links, peers):
    return [(source, label, host, str(port), "v=" + bytes.fromhex(txt).decode(), str(peer))
            for source, peer, (label, (host, port, txt)) in zip(links, peers, split_thread.PUBLISHERS.items())]


def check_preflight(directory, root, expected):
    """Match the saved radio checks to the verified first registration on this boot."""
    # The first four rows identify the build, radio and Thread attachment,
    # locator and partition, and boot. Routes can change during setup.
    paths = {board: Path(directory) / (board + ".log") for board in expected}
    saved = {board: path.read_text() for board, path in paths.items()}
    digests = {board: rows[0].removeprefix("app_elf_sha256=") for board, rows in expected.items()}
    btmf_fleet.check_attachment(root, Path(directory), digests)
    for board, rows in expected.items():
        key = "p4_boot_id" if board == "p4" else "uart_boot_id"
        require(status_boot_id(rows, key), f"{board}: preflight continuity needs boot ID")
        require(paths[board].read_text() == saved[board], f"{board}: preflight changed during check")
        identity = [line.strip() for line in saved[board].splitlines()
                    if line.strip().startswith(("app_elf_sha256=", "host=", "thread_router ", key + "="))]
        require(identity == rows[:4], f"{board}: identity changed since preflight")


def verify(directory, servers, peers, root, links, browser, *, report_sha256=None,
           preflight=None, require_prewithdraw=False):
    candidate = qualified_candidate(root, report_sha256) if report_sha256 is not None else None
    ports = registration(directory, servers, peers, root)
    expected = identities(directory / "registration")
    checks = {}
    if preflight is not None:
        check_preflight(preflight, root, expected)
        checks["preflight_checked"] = sorted(expected)
    # Standalone phase recordings predate the runner's second registration.
    # Never silently downgrade a partial runner capture to that format.
    current = directory / "prewithdraw"
    if require_prewithdraw or preflight is not None or os.path.lexists(current):
        require(current.is_dir() and not current.is_symlink(), "missing prewithdraw registration")
        for board in expected:
            log = current / (board + ".log")
            require(log.is_file() and not log.is_symlink() and
                    not log.samefile(directory / "registration" / log.name),
                    f"{board}: missing or reused prewithdraw log")
        require(registration(directory, servers, peers, root, stage="prewithdraw") == ports,
                "SRP endpoints changed before withdrawal")
        require(identities(current) == expected, "topology changed before withdrawal")
        checks["prewithdraw_checked"] = sorted(expected)
    last, previous = 0, None
    windows, counts, forwarding = {}, {}, {}
    for name in PHASES:
        with (directory / (name + ".jsonl")).open() as log:
            first = None

            def read(board, command):
                nonlocal first, last
                row = json.loads(log.readline())
                require(isinstance(row, list) and len(row) == 5)
                start, end, source, request, reply = row
                require(type(start) is type(end) is int and last < start <= end)
                require(source == board and request == command and isinstance(reply, str))
                if first is None:
                    first = start
                last = end
                return reply

            counts[name], previous = phase(name, servers, peers, ports, read, expected, previous,
                                           forwarding=forwarding)
            require(not log.readline(), "unexpected command")
            windows[name] = first, last

    routers = router_specs(links, peers)
    window = split_wire.WithdrawalWindow()
    steady, end = lan(directory / "both.pcap", routers, windows["local"][1], windows["disabled"][0],
                      initial=browser, window=window)
    quiet, end = lan(directory / "disabled.pcap", routers, max(end, windows["both"][1]),
                     windows["restored"][0], disabled=browser)
    active, end = lan(directory / "restored.pcap", routers, max(end, windows["disabled"][1]),
                      windows["withdrawn"][0], restored=browser, window=window)
    departure, _ = lan(directory / "withdrawal.pcap", routers, max(end, windows["restored"][1]),
                       windows["withdrawn"][0], withdrawn=browser, window=window)
    require(active == departure and all(active[k] == v for k, v in (*steady.items(), *quiet.items())),
            "different Ethernet address or VLAN across captures")
    coverage = [board for board, rows in expected.items()
                if any(row.startswith(("uart_boot_id=", "p4_boot_id=")) for row in rows)]
    result = dict(queries=counts, observers=len(OBSERVERS), gateways=len(GATEWAYS), boot_id_checked=coverage, **checks)
    if candidate is not None:
        require(qualified_candidate(root, report_sha256) == candidate, "candidate changed during discovery replay")
        result["candidate"] = candidate
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("servers", nargs=2)
    parser.add_argument("peers", nargs=2)
    parser.add_argument("links", nargs=2)
    parser.add_argument("browser")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--report-sha256", help="independently recorded fleet report digest")
    parser.add_argument("--preflight", type=Path, help="match four attachment logs and require prewithdraw logs")
    parser.add_argument("--require-prewithdraw", action="store_true", help="require the runner's second registration")
    args = parser.parse_args()
    try:
        result = verify(args.directory, list(map(split_thread.address, args.servers)),
                        list(map(split_thread.address, args.peers)), args.build_root, args.links, args.browser,
                        report_sha256=args.report_sha256, preflight=args.preflight,
                        require_prewithdraw=args.require_prewithdraw)
    except (OSError, ValueError, KeyError, RecursionError, subprocess.CalledProcessError):
        parser.exit(2, "Cannot verify split discovery evidence\n")
    print(json.dumps(result, sort_keys=True))
