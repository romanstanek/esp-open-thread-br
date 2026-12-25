#!/usr/bin/env python3
"""Check saved pre-fault lab status and lab boot records against a trusted qualification."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from verify import parse_uart_status, parse_usb_status
from qualify import BOARDS, PROFILES, ROOT, check_application, check_build_log, command_logs, sha256_hex

MISSING_RADIO = {"unknown", "none", "n/a", "n.a.", "na", "null", "nil",
                 "unavailable", "-", "?", "??", "???"}
UART_KEYS = ("IDF_TARGET", "LAB_RCP_UART", "LAB_RCP_RX", "LAB_RCP_TX", "LAB_RCP_BAUD")


def sdkconfig_flags(data):
    # Kconfig writes disabled booleans as comments. Missing settings are
    # distinct from explicitly disabled settings in a board profile.
    flags = {}
    for line in data.decode().splitlines():
        enabled = re.fullmatch(r"CONFIG_(\w+)=(.+)", line)
        disabled = re.fullmatch(r"# CONFIG_(\w+) is not set", line)
        if not (enabled or disabled):
            continue
        key, value = enabled.groups() if enabled else (disabled[1], "n")
        if key in flags and flags[key] != value:
            raise ValueError("conflicting sdkconfig settings")
        flags[key] = value
    return flags


def build_directory(board, profile):
    return f"build-{board}" if profile == "factory" else f"build-{profile}-{board}"


def reports_identity(board, profile, row, root):
    # Missing serial output cannot distinguish an old binary from a truncated
    # capture. Use the trusted flash digest and embedded ELF for that decision.
    image = (root / build_directory(board, profile) / "open_br_ping.bin").read_bytes()
    if hashlib.sha256(image).hexdigest() != row["flash_files"]["open_br_ping.bin"]:
        raise ValueError("application differs from qualification")
    try:
        check_application(image, row["app_elf_sha256"], board)
    except SystemExit as exc:
        raise ValueError("invalid qualified application") from exc
    if (b"app_elf_sha256=%s\n" not in image or
            b"host=%s uart=%d rx=%d tx=%d baud=%d role=%s channel=%u rcp=%s\n" not in image):
        raise ValueError("unrecognized UART status format")
    return b"thread_router" in image


def configuration(board, profile, row, root):
    data = (root / build_directory(board, profile) / "sdkconfig").read_bytes()
    if hashlib.sha256(data).hexdigest() != row["sdkconfig_sha256"]:
        raise ValueError("local sdkconfig differs from qualification")
    flags = sdkconfig_flags(data)
    wanted = sdkconfig_flags((ROOT / "boards" / f"{board}.defaults").read_bytes())
    if any(flags.get(key) != value for key, value in wanted.items()):
        raise ValueError("sdkconfig does not match the board profile")
    if any(key not in flags for key in UART_KEYS):
        raise ValueError("sdkconfig missing UART settings")
    return flags


def router_identity(line):
    match = re.fullmatch(r"thread_router rloc16=([0-9a-f]{4}) partition=(0|[1-9][0-9]{0,9})", line)
    if not match:
        raise ValueError("malformed Thread router identity")
    rloc, partition = int(match[1], 16), int(match[2])
    # Router IDs 0..62 have no child bits. ID 63 is reserved.
    if rloc & 0x3ff or rloc >= 0xfc00 or partition > 0xffffffff:
        raise ValueError("invalid Thread router identity")
    return rloc, partition


def capture(path, flags, elf):
    return capture_text(path.read_text(), flags, elf)


def capture_text(text, flags, elf):
    # Only accept one pre-fault snapshot. A boot preference is not the current mode.
    identity = None
    stage = 0
    for line in text.splitlines():
        line = line.strip()
        if "app_elf_sha256=" in line:
            if stage != 0 or line != "app_elf_sha256=" + elf:
                raise ValueError("unexpected firmware identity")
            stage = 1
        elif "host=" in line:
            if stage != 1:
                raise ValueError("unexpected host record")
            parse = parse_usb_status if flags["IDF_TARGET"] == '"esp32p4"' else parse_uart_status
            role, channel, radio = parse(line, flags)
            if (role not in ("router", "leader") or not 11 <= channel <= 26 or
                    not line.partition(" rcp=")[0].endswith(f" channel={channel}")):
                raise ValueError("expected attached router or leader on a Thread channel")
            if (not radio or radio.lower() in MISSING_RADIO or not radio.isprintable() or
                    len(radio.encode()) >= 127):
                raise ValueError("missing or possibly truncated radio version")
            stage = 2
        elif "thread_router" in line:
            if stage != 2 or identity is not None:
                raise ValueError("ambiguous Thread router identity")
            identity = router_identity(line)
        elif "Next boot:" in line:
            if stage != 2:
                raise ValueError("unexpected boot record")
            auto = re.fullmatch(r"Next boot: automatic, OMR=(custom|auto) RIO=(low|med|high|auto) "
                                r"\(requires matching dataset\)", line)
            if not auto and line != "Next boot: idle":
                raise ValueError("invalid boot record")
            boot = dict(mode="automatic", omr=auto[1], rio=auto[2]) if auto else dict(mode="idle")
            stage = 3
        elif "Next boot setting updated." in line or "Boot profile error:" in line:
            raise ValueError("boot preference changed or unreadable")
    if stage != 3:
        raise ValueError("need one lab status followed by lab boot")
    return dict(identity=identity, role=role, channel=channel, next_boot=boot, app_elf_sha256=elf,
                radio_version_sha256=hashlib.sha256(radio.encode()).hexdigest())


def check(directory, profile, captures, root=ROOT):
    report = json.loads((directory / "report.json").read_text())
    checkout = report["checkout"]
    if checkout["dirty"] is not False or not re.fullmatch("[0-9a-f]{40}", checkout["commit"]):
        raise ValueError("clean qualification required")
    if report["logs"] != command_logs(directory):
        raise ValueError("qualification logs changed")
    if len(captures) != 2 or not captures.keys() <= set(BOARDS) or profile not in PROFILES:
        raise ValueError("select two distinct UART boards and one profile")
    routers = {}
    for board, path in captures.items():
        rows = [r for r in report["builds"] if r["profile"] == profile and r["board"] == board]
        if len(rows) != 1 or rows[0]["layout"] != ("ota" if profile == "ota" else "factory"):
            raise ValueError("missing or ambiguous build record")
        elf = rows[0]["app_elf_sha256"]
        if not sha256_hex(elf) or sum(r["app_elf_sha256"] == elf for r in report["builds"]) != 1:
            raise ValueError("invalid or ambiguous firmware identity")
        check_build_log(directory, board, profile, elf)
        flags = configuration(board, profile, rows[0], root)
        routers[board] = capture(path, flags, elf)
        if reports_identity(board, profile, rows[0], root) != (routers[board]["identity"] is not None):
            raise ValueError("router identity record disagrees with qualified firmware")
    a, b = routers.values()
    if a["channel"] != b["channel"] or a["role"] == b["role"] == "leader":
        raise ValueError("inconsistent pre-fault channel or two leaders")
    # Keep actual addresses in the private inputs. Accept legacy pairs only
    # when both predate the status line, and make the missing check explicit.
    left, right = a.pop("identity"), b.pop("identity")
    if (left is None) != (right is None):
        raise ValueError("only one Thread router identity")
    if left is not None and (left[0] == right[0] or left[1] != right[1]):
        raise ValueError("duplicate router locator or different Thread partitions")
    return dict(commit=checkout["commit"], profile=profile, routers=routers,
                router_identity_checked=left is not None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, help="retained checkout containing the board builds")
    parser.add_argument("--profile", choices=PROFILES, required=True)
    for board in BOARDS:
        parser.add_argument("--" + board, type=Path)
    args = parser.parse_args()
    try:
        root = args.build_root or (args.directory.resolve().parent
                                  if args.directory.name.startswith("build-qualification-") else ROOT)
        result = check(args.directory, args.profile, {b: getattr(args, b) for b in BOARDS if getattr(args, b)}, root)
    except (KeyError, TypeError, ValueError, OSError):
        parser.error("check the qualification, matching images and sdkconfigs, and two raw status/boot captures")
    print(json.dumps(result, sort_keys=True, indent=2))
