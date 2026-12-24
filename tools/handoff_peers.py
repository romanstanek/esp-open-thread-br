"""Bind four board labels to stable Thread OMR addresses from private CLI excerpts."""
import argparse
from ipaddress import IPv6Address, IPv6Network
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile

from btmf_fleet import check_btmf_profile
from fleet_endurance import build_directory
from pair_preflight import MISSING_RADIO, router_identity
from qualify import ROOT, check_profile, digest
from qualify_fleet import ADMIT_MARKER, PATH_MARKERS, RETURN_MARKER, SCOPE, regular
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT, status_boot_id
from verify import parse_uart_status, parse_usb_status, read_flags

BOARDS = dict(s="s3", w="waveshare", m="mp10", p="p4")
ROW = re.compile(r"([0-9a-fA-F:]+) origin:(thread|slaac|dhcp6|manual) "
                 r"plen:([0-9]{1,3}) preferred:([01]) valid:([01])")


def require(value):
    if not value:
        raise ValueError("invalid or inconsistent peer evidence")


def qualified_candidate(root, report_sha256):
    """Bind the selection to an independently supplied report after qualify_fleet --check."""
    directory = Path(root).resolve() / "build-fleet-qualification"
    raw = regular(directory, "report.json").read_bytes()
    if sha256(raw).hexdigest() != report_sha256:
        raise ValueError("fleet qualification digest mismatch")
    report = json.loads(raw)
    require(isinstance(report, dict) and report.get("scope") == SCOPE)
    source, rows = report.get("checkout"), report.get("builds")
    require(isinstance(source, dict) and source.get("dirty") is False and
            isinstance(source.get("commit"), str) and re.fullmatch("[0-9a-f]{40}", source["commit"]))
    require(isinstance(rows, list) and len(rows) == len(BOARDS))
    images = {}
    for row in rows:
        require(isinstance(row, dict) and row.get("profile") == "btmf" and row.get("layout") == "factory")
        board = row.get("board")
        require(board in BOARDS.values() and board not in images)
        elf, _ = peer_build(root, board, True)
        if elf != row.get("app_elf_sha256") or elf in images.values():
            raise ValueError(f"{board}: ELF differs from selected fleet or is duplicated")
        images[board] = elf
    return dict(report_sha256=report_sha256, commit=source["commit"], app_elf_sha256=images)


def admit_capable(root, board, btmf):
    build = Path(root).resolve() / build_directory(board, btmf)
    return ADMIT_MARKER in regular(build, "open_br_ping.elf").read_bytes()


def return_capable(root, board, btmf):
    build = Path(root).resolve() / build_directory(board, btmf)
    return RETURN_MARKER in regular(build, "open_br_ping.elf").read_bytes()


def path_capable(root, btmf):
    for board in BOARDS.values():
        build = Path(root).resolve() / build_directory(board, btmf)
        image = regular(build, "open_br_ping.elf").read_bytes()
        if not all(marker in image for marker in PATH_MARKERS):
            return False
    return True


def boot_capable(root, board, btmf):
    build = Path(root).resolve() / build_directory(board, btmf)
    marker = P4_BOOT_FORMAT if board == "p4" else UART_BOOT_FORMAT
    return marker in regular(build, "open_br_ping.elf").read_bytes()


def bracket_id(lines, p4):
    """Require the two status excerpts around an address read to agree."""
    routers = [i for i, line in enumerate(lines) if line.startswith("thread_router ")]
    require(len(routers) == 2)
    key = "p4_boot_id" if p4 else "uart_boot_id"
    first = status_boot_id(lines[:routers[1]], key)
    require(first == status_boot_id(lines[routers[1]:], key))
    return first


def snapshot(text, elf, flags, network):
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    p4 = flags["IDF_TARGET"] == '"esp32p4"'
    boot = bracket_id(rows, p4)
    lines = iter(rows)

    def command(name):
        require(next(lines, None) in (name, "open-br> " + name))

    def status():
        command("lab status")
        require(next(lines, None) == "app_elf_sha256=" + elf)
        parse = parse_usb_status if p4 else parse_uart_status
        role, channel, radio = parse(next(lines, ""), flags)
        require(role in ("router", "leader") and 11 <= channel <= 26 and radio.isprintable()
                and radio.lower() not in MISSING_RADIO and 0 < len(radio.encode()) < 127)
        locator, partition = router_identity(next(lines, ""))
        if boot:
            require(next(lines, "") == ("p4_boot_id=" if p4 else "uart_boot_id=") + boot)
        return role, channel, radio, locator, partition, boot

    identity = status()
    command("ot ipaddr -v")
    seen = set()
    hosts, mesh = [], []
    while (line := next(lines, "")) != "Done":
        match = ROW.fullmatch(line)
        require(match and int(match[3]) <= 128)
        address = IPv6Address(match[1])
        require(address not in seen and not address.is_multicast and not address.is_unspecified)
        seen.add(address)
        locator_iid = address.packed[8:14] == b"\x00\x00\x00\xff\xfe\x00"
        if address in network:
            require(match.groups()[1:] == ("slaac", "64", "1", "1") and any(address.packed[8:]))
            # ESP-IDF lets OpenThread answer locator IIDs before the lwIP
            # peer trace sees them, regardless of the address prefix.
            require(not locator_iid)
            hosts.append(str(address))
        # Require a single valid mesh-local router locator. Thread anycast
        # locators share this IID prefix but use reserved router ID 63.
        if (match[2] == "thread" and match[3] == "64" and match[5] == "1"
                and address.packed[0] == 0xfd and locator_iid):
            locator = int.from_bytes(address.packed[14:], "big")
            if locator < 0xfc00 and not locator & 0x3ff:
                require(locator == identity[3])
                mesh.append(address.packed[:8])
    require(len(hosts) == len(mesh) == 1)
    require(status() == identity and next(lines, None) is None)
    return identity, hosts[0], mesh[0]


def peer_build(root, board, btmf):
    """Check the selected profile before trusting a board's reported identity."""
    build = Path(root).resolve() / build_directory(board, btmf)
    regular(build, "CMakeCache.txt")
    if btmf:
        check_btmf_profile(build, board)
    else:
        try:
            check_profile(build, board, "factory")
        except SystemExit:
            raise ValueError("unexpected factory profile") from None
    regular(build, "config/sdkconfig.h")
    flags = read_flags(build)
    require(flags["IDF_TARGET"] == ('"esp32p4"' if board == "p4" else '"esp32s3"'))
    elf = digest(regular(build, "open_br_ping.elf"))
    return elf, flags


def stable_peers(before, after, omr, root=ROOT, *, btmf=False):
    """Return a private map suitable for handoff_matrix --peer-map."""
    try:
        network = IPv6Network(omr)
        addr = network.network_address
        require(network.prefixlen == 64 and addr.scope_id is None and "%" not in str(omr)
                and (addr.packed[0] & 0xfe == 0xfc or addr.packed[0] & 0xe0 == 0x20))
        captures, builds, routers, networks = set(), set(), set(), set()
        leaders = 0
        result = {}
        for label, board in BOARDS.items():
            elf, flags = peer_build(root, board, btmf)
            require(elf not in builds)
            builds.add(elf)
            pair = []
            for directory in (before, after):
                log = regular(Path(directory).resolve(), label + ".log")
                info = log.stat()
                key = (info.st_dev, info.st_ino)
                require(key not in captures)
                captures.add(key)
                pair.append(snapshot(log.read_text(), elf, flags, network))
            require(pair[0] == pair[1])
            (role, channel, _, locator, partition, boot), host, mesh = pair[0]
            require(bool(boot) == boot_capable(root, board, btmf))
            leaders += role == "leader"
            routers.add(locator)
            networks.add((channel, partition, mesh))
            result[label] = host
        require(leaders <= 1 and len(networks) == 1 and len(routers) == len(set(result.values())) == 4)
        return result
    except (OSError, KeyError, ValueError):
        raise ValueError("invalid or inconsistent peer evidence or build inputs") from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("check arguments, private evidence, build inputs and unused output path")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--omr", required=True)
    parser.add_argument("--build-root", type=Path, default=ROOT)
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        peers = stable_peers(args.before, args.after, args.omr, args.build_root, btmf=args.btmf)
        # Publish a complete file exclusively. Never follow or replace an existing destination.
        with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent) as tmp:
            os.fchmod(tmp.fileno(), 0o600)
            json.dump(peers, tmp)
            tmp.write("\n")
            tmp.flush()
            os.link(tmp.name, args.output)
    except (OSError, ValueError):
        parser.error("invalid evidence")


if __name__ == "__main__":
    main()
