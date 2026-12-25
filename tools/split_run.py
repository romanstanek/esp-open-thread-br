"""Run the five discovery phases from the exclusive owner of an isolated SRP trial."""
from ipaddress import IPv6Address
from pathlib import Path
import time

import btmf_fleet
from discovery_trial import SECOND
from mdns_wire import require
from restore_trial import status_boot_id
import split_registration
from split_session import mdns
from split_removal import await_removal
import split_trial
import split_wire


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


def run(directory, servers, peers, root, links, browser, *, exchange, adds, capture, browse,
        owns_lamp, clock=time, report_sha256=None, preflight=None):
    """Use fresh add receipts. Only the owner of the disposable lamp may withdraw it.

    capture(path) yields a flush function and checks for drops on context
    exit. browse() sends one independent LAN query. All clocks use UTC.
    Pass preflight as the directory of the four BTMF attachment logs
    to require continuity before any DNS queries or mDNS state changes.
    The caller retains responsibility for client and server teardown.
    """
    def check_candidate():
        if report_sha256 is not None:
            split_trial.qualified_candidate(root, report_sha256)

    check_candidate()
    directory = Path(directory)
    sources = [IPv6Address(ip) for ip in [*links, browser]]
    require(len(sources) == len(set(sources)) == 3 and
            all(ip.is_link_local and not ip.scope_id for ip in sources), "invalid tap endpoints")
    require(owns_lamp() is True, "require exclusive ownership of test registration")
    directory.mkdir(mode=0o700)
    initial = directory / "registration"
    forwarding = {}
    ports = split_registration.collect(initial, servers, peers, root, exchange, adds, forwarding=forwarding)
    expected = split_trial.identities(initial)
    if preflight is not None:
        check_preflight(preflight, root, expected)
    routers = split_trial.router_specs(links, peers)

    previous = None

    def observe(name, *, last_poll=None):
        nonlocal previous
        _, previous = split_trial.record_phase(directory, name, servers, peers, ports, exchange, previous,
                                               expected=expected, forwarding=forwarding, last_poll=last_poll)

    def verify_sessions(*, removed):
        for i, board in enumerate(split_trial.GATEWAYS):
            current = split_trial.status(exchange(board, "lab srp status"), ports[board], True,
                                         not removed or board == "mp10")
            require(current.follows(latest[i]), "session or DNS counters changed during withdrawal")
            current.check_traffic(latest[i], tx=int(not removed), rx=int(not removed))
            latest[i] = current

    def live(board, cmd):
        reply = exchange(board, cmd)
        return split_trial.status_excerpt(reply) if cmd == "lab status" else reply

    window = split_wire.WithdrawalWindow()
    observed_links = {}

    def check(path, opened, **control):
        # Reject buffered traffic from earlier captures before authorizing
        # removal. Reuse the same lower bound across all withdrawal flushes.
        current, _ = split_trial.lan(path, routers, opened, clock.time_ns() + SECOND, window=window, **control)
        for source, link in current.items():
            require(observed_links.setdefault(source, link) == link, "Ethernet identity changed between captures")

    def probes():
        browse()
        clock.sleep(3)
        browse()
        clock.sleep(2)

    def recheck():
        current = directory / "prewithdraw"
        require(split_registration.collect(current, servers, peers, root, exchange, adds, enabled=True,
                                           forwarding=forwarding)
                == ports, "SRP endpoints changed")
        require(split_trial.identities(current) == expected, "topology changed")
        require(owns_lamp() is True, "lost ownership of test registration")

    def now():
        # Compare the tap's UTC deadline with elapsed time from before
        # removal. Never rebase the clock after a step or a host suspend.
        mono = clock.monotonic_ns()
        wall = clock.time_ns()
        require(abs(wall - mono - offset) <= SECOND // 10, "withdrawal clock changed")
        return min(wall, mono + offset)

    def wait_goodbye(path, flush):
        def pause(ns):
            before = clock.monotonic_ns()
            clock.sleep(ns / SECOND)
            require(clock.monotonic_ns() - before >= ns - SECOND // 1000, "withdrawal sleep interrupted")

        # Never infer withdrawal from silence. Wait for an actual goodbye,
        # including the latest positive lifetime from any unicast refresh.
        for _ in range(30):
            pause(SECOND)
            now()
            flush()
            if path.stat().st_size < 24:
                continue
            with path.open("rb") as stream:
                deadline = split_wire.withdrawal_deadline(stream, "_demo._udp", routers, browser,
                                                          window=window)
            if deadline is not None:
                break
        else:
            raise ValueError("missing lamp goodbye")
        remaining = deadline - now()
        require(-31 * SECOND <= remaining <= (window.limit + 1) * SECOND, "check tap clock and advertised TTL")
        # Leave one second for capture timestamp precision. Even the
        # final partial wait must be followed by fresh console checks.
        remaining += SECOND
        for _ in range(window.limit // 30 + 1):
            interval = min(30 * SECOND, max(SECOND, remaining))
            pause(interval)
            now()
            flush()
            split_trial.check_hosts(live, expected, forwarding)
            verify_sessions(removed=True)
            updated = deadline + SECOND - now()
            require(updated < remaining, "tap clock did not advance")
            if updated <= SECOND // 1000:
                return
            remaining = updated
        raise ValueError("cache deadline has not passed")

    with mdns(exchange, ports, clock=clock) as set_enabled:
        observe("local")
        path = directory / "both.pcap"
        opened = clock.time_ns()
        with capture(path):
            set_enabled(True)
            clock.sleep(5)
            browse()
            clock.sleep(2)
        check(path, opened, initial=browser)
        observe("both")
        for phase, enabled in (("disabled", False), ("restored", True)):
            set_enabled(enabled)
            clock.sleep(5)
            path = directory / (phase + ".pcap")
            opened = clock.time_ns()
            with capture(path):
                probes()
            check(path, opened, **{phase: browser})
            observe(phase)

        path = directory / "withdrawal.pcap"
        latest = previous.copy()
        mono = clock.monotonic_ns()
        opened = clock.time_ns()
        offset = opened - mono
        with capture(path) as flush:
            recheck()
            probes()
            # The reader publishes only complete frames. Allow up to two
            # extra seconds for buffered probes, without sending more or
            # retrying invalid answers, timing or TTLs.
            for attempt in range(21):
                flush()
                try:
                    if path.stat().st_size < 24:
                        raise split_wire.MissingProbes("missing tap header")
                    check(path, opened, restored=browser)
                    break
                except split_wire.MissingProbes:
                    if attempt == 20:
                        raise
                    clock.sleep(.1)
            verify_sessions(removed=False)
            check_candidate()
            # The probes leave several seconds for a publisher to reboot
            # after the registration check. Read Waveshare last.
            split_trial.check_hosts(live, expected, forwarding)
            split_registration.recheck_lamp(exchange, servers[1], peers[1], ports["p4"])
            # Bracket the five client reads with the publisher's identity.
            # A successful service reply may precede a boot change.
            split_trial.check_hosts(live, {"waveshare": expected["waveshare"]}, forwarding)
            # Include frames delivered while the final board reads ran.
            flush()
            check(path, opened, restored=browser)
            now()
            require(owns_lamp() is True, "lost ownership before removal")
            require(exchange("waveshare", "ot srp client host remove 1").strip() == "Done",
                    "lamp removal not acknowledged")
            await_removal(exchange, clock, peer=peers[1])
            wait_goodbye(path, flush)
            probes()
        check(path, opened, withdrawn=browser)
        observe("withdrawn", last_poll=latest)
    result = split_trial.verify(directory, servers, peers, root, links, browser, report_sha256=report_sha256)
    if preflight is not None:
        result["preflight_checked"] = sorted(expected)
    return result
