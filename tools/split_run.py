"""Run the five discovery phases from the exclusive owner of an isolated SRP trial."""
from ipaddress import IPv6Address
from pathlib import Path
import time

from discovery_trial import SECOND
from mdns_wire import require
import split_registration
from split_session import mdns
from split_removal import await_removal
import split_trial
import split_wire


def run(directory, servers, peers, root, links, browser, *, exchange, adds, capture, browse,
        owns_lamp, clock=time, report_sha256=None):
    """Use fresh add receipts. Only the owner of the disposable lamp may withdraw it.

    capture(path) yields a flush function and checks for drops on context
    exit. browse() sends one independent LAN query. All clocks use UTC.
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
    ports = split_registration.collect(initial, servers, peers, root, exchange, adds)
    expected = split_trial.identities(initial)
    routers = split_trial.router_specs(links, peers)

    previous = None

    def observe(name):
        nonlocal previous
        _, previous = split_trial.record_phase(directory, name, servers, peers, ports, exchange, previous,
                                               expected=expected)

    def verify_sessions():
        for i, board in enumerate(split_trial.GATEWAYS):
            current = split_trial.status(exchange(board, "lab srp status"), ports[board], True, True)
            require(current == previous[i], "session or DNS counters changed before removal")

    def check(path, **control):
        with path.open("rb") as stream:
            split_wire.verify(stream, "_demo._udp", routers, **control)

    def probes():
        browse()
        clock.sleep(3)
        browse()
        clock.sleep(2)

    def recheck():
        current = directory / "prewithdraw"
        require(split_registration.collect(current, servers, peers, root, exchange, adds, enabled=True)
                == ports, "SRP endpoints changed")
        require(split_trial.identities(current) == expected, "topology changed")
        require(owns_lamp() is True, "lost ownership of test registration")

    def wait_goodbye(path, flush):
        # Never infer withdrawal from silence. Wait for an actual goodbye,
        # including the latest positive lifetime from any unicast refresh.
        for _ in range(30):
            clock.sleep(1)
            flush()
            if path.stat().st_size < 24:
                continue
            with path.open("rb") as stream:
                deadline = split_wire.withdrawal_deadline(stream, "_demo._udp", routers, browser)
            if deadline is not None:
                break
        else:
            raise ValueError("missing lamp goodbye")
        remaining = (deadline - clock.time_ns()) / SECOND
        require(-31 <= remaining <= 86400, "check tap clock and advertised TTL")
        # A long TTL must not hide capture failure or a revived registration.
        while remaining > 30:
            clock.sleep(30)
            flush()
            for board in split_trial.GATEWAYS:
                split_trial.status(exchange(board, "lab srp status"), ports[board], True, board == "mp10")
            elapsed = remaining
            remaining = (deadline - clock.time_ns()) / SECOND
            require(remaining < elapsed, "tap clock did not advance")
        clock.sleep(max(0, remaining) + 1)
        require(clock.time_ns() > deadline, "cache deadline has not passed")

    with mdns(exchange, ports, clock=clock) as set_enabled:
        observe("local")
        path = directory / "both.pcap"
        with capture(path):
            set_enabled(True)
            clock.sleep(5)
            browse()
            clock.sleep(2)
        check(path)
        observe("both")
        for phase, enabled in (("disabled", False), ("restored", True)):
            set_enabled(enabled)
            clock.sleep(5)
            path = directory / (phase + ".pcap")
            with capture(path):
                probes()
            check(path, **{phase: browser})
            observe(phase)

        path = directory / "withdrawal.pcap"
        with capture(path) as flush:
            recheck()
            probes()
            flush()
            # Confirm both answers came after a fresh query and were
            # simultaneously live at the second probe.
            # Check the actual advertised lifetime before withdrawing lamp.
            # A longer lifetime would tie up the bounded tap during expiry.
            check(path, restored=browser, max_departing_ttl=180)
            verify_sessions()
            check_candidate()
            # The probes leave several seconds for a publisher to reboot
            # after the registration check. Read Waveshare last.
            split_trial.check_hosts(lambda board, cmd: split_trial.status_excerpt(exchange(board, cmd)), expected)
            require(owns_lamp() is True, "lost ownership before removal")
            require(exchange("waveshare", "ot srp client host remove 1").strip() == "Done",
                    "lamp removal not acknowledged")
            await_removal(exchange, clock, peer=peers[1])
            wait_goodbye(path, flush)
            for board in split_trial.GATEWAYS:
                split_trial.status(exchange(board, "lab srp status"), ports[board], True, board == "mp10")
            probes()
        check(path, withdrawn=browser)
        observe("withdrawn")
    return split_trial.verify(directory, servers, peers, root, links, browser, report_sha256=report_sha256)
