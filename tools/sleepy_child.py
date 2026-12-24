"""Check two private parent CLI excerpts against a retained BTMF qualification."""
import argparse
from ipaddress import IPv6Address, IPv6Network
import json
from pathlib import Path
import re

from fleet_endurance import PROFILES, build_directory
from pair_preflight import MISSING_RADIO, router_identity
from qualify import ROOT, digest, sha256_hex
from qualify_fleet import SCOPE, regular
from verify import parse_uart_status, parse_usb_status, read_flags

# The pinned cli.cpp prints Suprvsn even though its example omits that column.
HEADER = "| ID  | RLOC16 | Timeout    | Age        | LQ In | C_VN |R|D|N|Ver|CSL|QMsgCnt|Suprvsn| Extended MAC     |"
RULE = "+-----+--------+------------+------------+-------+------+-+-+-+---+---+-------+-------+------------------+"


def require(value):
    if not value:
        raise ValueError("invalid sleepy child evidence")


def parent_build(root, rows, board):
    require(board in PROFILES)
    row = rows[board]
    build = root / build_directory(board, btmf=True)
    require(digest(regular(build, "open_br_ping.elf")) == row["app_elf_sha256"])
    for name in ("CMakeCache.txt", "config/sdkconfig.h"):
        require(digest(regular(build, name)) == row["inputs"][name])
    switches = ["LAB_BOARD:STRING=" + board]
    switches += ["LAB_" + name + ":BOOL=ON" for name in ("SRP", "SRP_MDNS", "BBR", "BTMF")]
    switches += ["LAB_" + name + ":BOOL=OFF" for name in ("OTA", "OTA_RECOVERY", "USB_RECOVERY", "FAST_NUD")]
    require(sorted(line for line in (build / "CMakeCache.txt").read_text().splitlines()
                   if line.startswith("LAB_")) == sorted(switches))
    flags = read_flags(build)
    require(flags["IDF_TARGET"] == ('"esp32p4"' if board == "p4" else '"esp32s3"'))
    return row["app_elf_sha256"], flags


def snapshot(text, build, target, partition, channel, *, always_on=None):
    elf, flags = build
    lines = iter(line.strip() for line in text.splitlines() if line.strip())

    def take():
        value = next(lines, None)
        require(value is not None)
        return value

    def command(name):
        require(take() in (name, "open-br> " + name))

    def status():
        require(take() == "app_elf_sha256=" + elf)
        host = take()
        parse = parse_usb_status if flags["IDF_TARGET"] == '"esp32p4"' else parse_uart_status
        role, actual, radio = parse(host, flags)
        require(role in ("router", "leader") and actual == channel and radio.isprintable()
                and radio.lower() not in MISSING_RADIO and 0 < len(radio.encode()) < 127)
        locator, network = router_identity(take())
        require(network == partition)
        return host, locator

    def table(parent):
        command("ot child table")
        require(take() == HEADER and take() == RULE)
        rows = {}
        macs = set()
        while (line := take()) != "Done":
            fields = [part.strip() for part in line.split("|")]
            require(len(fields) == 16 and fields[0] == fields[-1] == "")
            _, child, locator, timeout, age, quality, version, rx, ftd, full, ver, csl, queued, supervision, mac, _ = fields
            require(re.fullmatch(r"0x[0-9a-f]{4}", locator) and re.fullmatch(r"[0-9a-f]{16}", mac))
            for value, limit in ((child, 511), (timeout, 0xffffffff), (age, 0xffffffff), (quality, 3),
                                 (version, 255), (rx, 1), (ftd, 1), (full, 1), (ver, 255), (csl, 1),
                                 (queued, 65535), (supervision, 65535)):
                require(re.fullmatch(r"0|[1-9][0-9]{0,9}", value) and int(value) <= limit)
            rloc = int(locator, 16)
            require(int(child) > 0 and rloc == parent + int(child) and rloc not in rows and mac not in macs)
            rows[rloc] = (mac, rx, ftd, int(age), int(timeout))
            macs.add(mac)
        return rows

    command("lab status")
    first = status()
    left = table(first[1])
    command("ot childip")
    matches = []
    awake = []
    while (line := take()) != "Done":
        match = re.fullmatch(r"([0-9a-f]{4}): ([0-9a-f:]+)", line)
        require(match)
        rloc = int(match[1], 16)
        require(rloc in left)
        address = IPv6Address(match[2])
        if address == target:
            matches.append(rloc)
        if address == always_on:
            awake.append(rloc)
    require(len(matches) == 1 and len(awake) <= 1)
    rloc = matches[0]
    right = table(first[1])
    command("lab status")
    require(status() == first and next(lines, None) is None)

    def child(locator, expected_rx):
        require(locator in right)
        for mac, rx, ftd, age, timeout in (left[locator], right[locator]):
            require(rx == expected_rx and (rx == "1" or ftd == "0") and age < timeout
                    and mac == left[locator][0] and mac not in ("0" * 16, "f" * 16))
        return mac, age, timeout

    mac, age, timeout = child(rloc, "0")
    # A router or child of another parent may be absent from this table.
    require(rloc not in awake)
    awake_mac = child(awake[0], "1")[0] if awake else None
    return mac, rloc, age, timeout, awake_mac


def verify(root, sleepy, prefix, partition, before, after, *, channel=20, after_partition=None, always_on=None):
    root = Path(root).resolve()
    network = IPv6Network(prefix)
    target = IPv6Address(sleepy)
    require(network.prefixlen == 64 and network.network_address.packed[0] == 0xfd
            and not target.scope_id and target in network and target != network.network_address
            and 11 <= channel <= 26)
    if always_on is not None:
        always_on = IPv6Address(always_on)
        require(not always_on.scope_id and always_on in network and always_on not in (target, network.network_address))
    report = json.loads(regular(root, "build-fleet-qualification/report.json").read_text())
    require(report["scope"] == SCOPE and report["checkout"]["dirty"] is False)
    rows = {row["board"]: row for row in report["builds"]}
    require(len(report["builds"]) == len(PROFILES) and rows.keys() == PROFILES.keys())
    require(all(row["profile"] == "btmf" and row["layout"] == "factory" and sha256_hex(row["app_elf_sha256"])
                for row in rows.values()) and len({row["app_elf_sha256"] for row in rows.values()}) == len(rows))
    require(not Path(before[1]).samefile(after[1]))
    evidence = []
    for (board, path), expected in ((before, partition), (after, partition if after_partition is None else after_partition)):
        build = parent_build(root, rows, board)
        evidence.append(snapshot(Path(path).read_text(), build, target, expected, channel, always_on=always_on))
    old, new = evidence
    require(old[0] == new[0])
    result = dict(parent_changed=before[0] != after[0], locator_changed=old[1] != new[1],
                  before=dict(age_s=old[2], timeout_s=old[3]), after=dict(age_s=new[2], timeout_s=new[3]))
    if always_on is not None:
        require(old[4] is None or new[4] is None or old[4] == new[4])
        for phase, sample in zip(("before", "after"), evidence):
            result[phase]["always_on_seen"] = sample[4] is not None
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments or sleepy child evidence")


if __name__ == "__main__":
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("sleepy")
    parser.add_argument("prefix")
    parser.add_argument("--partition", required=True, type=int)
    parser.add_argument("--after-partition", type=int)
    parser.add_argument("--always-on", help="cross-check the other light's OMR address when present")
    parser.add_argument("--channel", type=int, default=20)
    parser.add_argument("--build-root", type=Path, default=ROOT)
    for phase in ("before", "after"):
        parser.add_argument("--" + phase, nargs=2, required=True, metavar=("BOARD", "LOG"))
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.build_root, args.sleepy, args.prefix, args.partition, args.before, args.after,
                                channel=args.channel, after_partition=args.after_partition, always_on=args.always_on)))
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        parser.error("invalid evidence")
