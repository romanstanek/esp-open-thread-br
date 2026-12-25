"""Read-only topology checks for an isolated four-board handoff.

exchange(label, command) returns a complete reply without echo or prompt.
Keep OT's final Done. Preserve transcripts separately for build verification.
"""
from dataclasses import dataclass
from ipaddress import IPv6Address, IPv6Network
import re

from endurance import BOOT_FAULT
from fleet_endurance import HOST_LINKS
from handoff_peers import BOARDS, ROW
from pair_preflight import MISSING_RADIO, router_identity
from restore_trial import status_boot_id


def require(ok):
    if not ok:
        raise ValueError("inconsistent handoff topology")


@dataclass(frozen=True)
class Status:
    role: str
    enabled: bool
    partition: int
    locator: int
    channel: int
    elf: str
    host: str
    radio: str
    routes: tuple
    counters: tuple
    boot_id: str | None

    @property
    def configuration(self):
        """Fields expected to survive both promotion and a cold start."""
        return self.channel, self.elf, self.host, self.radio

    @property
    def router(self):
        return self.role, self.partition, self.locator, self.configuration, self.boot_id

    @property
    def ready(self):
        return self.enabled and bool(self.routes)

    @property
    def requests(self):
        return self.counters[0]

    @property
    def replies(self):
        return self.counters[1]

    @property
    def denied(self):
        return self.counters[2]


@dataclass(frozen=True)
class Board(Status):
    address: str
    mesh: bytes

    @property
    def identity(self):
        return self.router, self.address, self.mesh


def parse_status(text, *, ota_custom_omr=None):
    require(isinstance(text, str))
    lines = [line.strip() for line in text.splitlines()]
    require(not any(BOOT_FAULT.match(line) for line in lines))

    def field(prefix, pattern, optional=False):
        rows = [line for line in lines if line.startswith(prefix)]
        if optional and not rows:
            return None
        require(len(rows) == 1)
        match = re.fullmatch(pattern, rows[0])
        require(match)
        return match.groups()

    elf, = field("app_elf_sha256=", r"app_elf_sha256=([0-9a-f]{64})")
    host, role, channel, radio = field("host=", r"(host=.+) role=(leader|router) channel=([0-9]+) rcp=(.+)")
    require(11 <= int(channel) <= 26 and radio.isprintable() and radio.lower() not in MISSING_RADIO
            and len(radio.encode()) < 127)
    locator, partition = router_identity(field("thread_router", r"(thread_router .+)")[0])
    enabled, *counts = field("lab enabled=", r"lab enabled=([01]) requests=(\d+) replies=(\d+) denied=(\d+)")
    counters = tuple(map(int, counts))
    require(max(counters) <= 0xffffffff)
    ready = field("routes ready", r"routes ready ethernet=(\S+) thread=(\S+)", True)
    failures = field("Route update failures", r"Route update failures=(0)", True)
    routes = ()
    if ready:
        require(enabled == "1" and failures and not any(line.startswith("automatic routes inactive") for line in lines))
        routes = tuple(map(IPv6Network, ready))
        ethernet, thread = routes
        ula = IPv6Network("fc00::/7")
        require(ethernet != thread and all(net.prefixlen == 64 and "%" not in str(net) for net in routes))
        require(ethernet.subnet_of(ula))
        require(thread.subnet_of(ula) or
                (thread == ota_custom_omr and thread.subnet_of(IPv6Network("2000::/3"))))
    boot = status_boot_id(lines, "p4_boot_id" if host == HOST_LINKS["p4"] else "uart_boot_id")
    return Status(role, enabled == "1", partition, locator, int(channel), elf, host, radio, routes, counters, boot)


def ot(exchange, label, command):
    text = exchange(label, command)
    require(isinstance(text, str))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    require(lines and lines[-1] == "Done" and lines.count("Done") == 1
            and not any(line.startswith("Error") for line in lines))
    return lines[:-1]


def addresses(rows, network, locator):
    seen, hosts, mesh = set(), [], []
    for line in rows:
        match = ROW.fullmatch(line)
        require(match and int(match[3]) <= 128)
        address = IPv6Address(match[1])
        require(address not in seen and not address.is_multicast and not address.is_unspecified)
        seen.add(address)
        if address in network:
            require(match.groups()[1:] == ("slaac", "64", "1", "1") and any(address.packed[8:]))
            hosts.append(str(address))
        if (match[2] == "thread" and match[3] == "64" and match[5] == "1"
                and address.packed[0] == 0xfd and address.packed[8:14] == b"\0\0\0\xff\xfe\0"):
            short = int.from_bytes(address.packed[14:], "big")
            if short < 0xfc00 and not short & 0x3ff:
                require(short == locator)
                mesh.append(address.packed[:8])
    require(len(hosts) == len(mesh) == 1)
    return hosts[0], mesh[0]


def snapshot(exchange):
    states = {key: parse_status(exchange(key, "lab status")) for key in BOARDS}
    networks = {s.routes for s in states.values() if s.ready}
    require(len(networks) == 1 and all(s.enabled == s.ready for s in states.values()))
    network = next(iter(networks))[1]
    result = {}
    for key, status in states.items():
        require(status.host == HOST_LINKS[BOARDS[key]])
        address, mesh = addresses(ot(exchange, key, "ot ipaddr -v"), network, status.locator)
        result[key] = Board(**vars(status), address=address, mesh=mesh)
    boards = result.values()
    require(len({(s.channel, s.partition, s.mesh) for s in boards}) == 1
            and sum(s.role == "leader" for s in boards) <= 1
            and len({s.elf for s in boards}) == len({s.locator for s in boards})
            == len({s.address for s in boards}) == 4)
    return result


class StaleDemotion(ValueError):
    """Only the departing gateway's low route remains inconsistent."""


def _local_medium(exchange, label, installed):
    # Leader data can still say medium before a delayed low arrives.
    # Local entries may lack their final RLOC until synchronization.
    # A restarted manager can already advertise medium while the on-link
    # getter still returns ::/0. Match both live prefixes to installed routes.
    link = ot(exchange, label, "ot br onlinkprefix favored")
    omr = ot(exchange, label, "ot br omrprefix favored")
    require(len(link) == len(omr) == 1 and re.fullmatch(r"[0-9a-f:]+/64", link[0]))
    mesh = re.fullmatch(r"([0-9a-f:]+/64) prf:low", omr[0])
    require(mesh and (IPv6Network(link[0]), IPv6Network(mesh[1])) == installed)
    require(ot(exchange, label, "ot br routeprf") == ["med"])
    require(ot(exchange, label, "ot br rioprf") == ["med"])
    rows = ot(exchange, label, "ot netdata show local")
    require(rows.count("Prefixes:") == rows.count("Routes:") == rows.count("Services:") == 1)
    require("Contexts:" not in rows and "Commissioning:" not in rows)
    routes = rows.index("Routes:")
    require(rows[0] == "Prefixes:" and rows.index("Services:") == routes + 2)
    require(re.fullmatch(r"fc00::/7 sa? med [0-9a-f]{4}", rows[routes+1]))


def check_pair(exchange, a, b, baseline, steered=False, *, overlap=False, demoted=None, rollback=False):
    require(a in BOARDS and b in BOARDS and a != b and set(baseline) == set(BOARDS))
    current = snapshot(exchange)
    active = {k for k, s in current.items() if s.enabled}
    require({a, b} <= active if overlap else {a, b} == active)
    allowed = {current[k].locator for k in active}
    require({s.routes for s in baseline.values() if s.ready} == {current[a].routes})
    expected = {current[a].locator: "low" if steered else "med", current[b].locator: "med"}
    if demoted is not None:
        require(overlap and not steered and set(demoted) == active - {a, b})
        expected.update({current[k].locator: "low" for k in demoted})
    stale = False
    for key, state in current.items():
        require(state.identity == baseline[key].identity)
        rows = ot(exchange, key, "ot netdata show")
        require(rows.count("Prefixes:") == rows.count("Routes:") == rows.count("Services:") == 1)
        start, middle, end = (rows.index(section) for section in ("Prefixes:", "Routes:", "Services:"))
        require(start == 0 < middle < end)
        # A gateway can forward using another router's favored OMR without
        # publishing it. Both the generated and custom OMRs must be low.
        # With fc00::/7 (not ::/0) the manager leaves the default flag clear.
        prefixes = rows[start+1:middle]
        require(2 <= len(prefixes) <= len(allowed))
        publishers = set()
        for line in prefixes:
            match = re.fullmatch(r"([0-9a-f:]+/64) paos low ([0-9a-f]{4})", line)
            require(match and IPv6Network(match[1]) == current[a].routes[1])
            publishers.add(int(match[2], 16))
        require(len(publishers) == len(prefixes) and expected.keys() <= publishers <= allowed)
        routes = rows[middle+1:end]
        require(2 <= len(routes) <= len(allowed))
        observed = {}
        for line in routes:
            match = re.fullmatch(r"fc00::/7 sa? (low|med) ([0-9a-f]{4})", line)
            require(match)
            observed[int(match[2], 16)] = match[1]
        require(len(observed) == len(routes) and observed.keys() <= allowed)
        if not overlap and not steered and observed == {current[a].locator: "low", current[b].locator: "med"}:
            stale = True
        else:
            require(expected.items() <= observed.items())
    if steered or demoted is not None:
        # Published routes can lag a local change. RIO preference is
        # independent of Thread Network Data and needs its own readback.
        for label in sorted(active):
            preference = expected[current[label].locator]
            require(ot(exchange, label, "ot br routeprf") == [preference])
            require(ot(exchange, label, "ot br rioprf") == [preference])
    if rollback:
        require(not steered and not overlap)
        for label in (a, b):
            _local_medium(exchange, label, current[label].routes)
    if stale:
        raise StaleDemotion("inconsistent handoff topology")
    return current
