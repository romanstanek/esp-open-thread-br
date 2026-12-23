#!/usr/bin/env python3
"""Verify four isolated Backbone TMF builds and optionally match saved lab status logs."""
import argparse
from pathlib import Path
import re
import subprocess

from fleet_endurance import PROFILES, build_directory
from pair_preflight import capture
from verify import read_flags, verify


def verify_fleet(root, status_dir=None):
    identities = {}
    for board in PROFILES:
        build = root / build_directory(board, btmf=True)
        # Require the exact experiment on every host before running the full
        # verifier, which also accepts passive BBR and baseline builds.
        expected = {"LAB_BOARD:STRING": board}
        for name in ("SRP", "SRP_MDNS", "BBR", "BTMF", "FAST_NUD", "OTA", "USB_RECOVERY"):
            expected[f"LAB_{name}:BOOL"] = "ON" if name in ("SRP", "SRP_MDNS", "BBR", "BTMF") else "OFF"
        for line in (build / "CMakeCache.txt").read_text().splitlines():
            if line.startswith("LAB_"):
                key, _, value = line.partition("=")
                if expected.pop(key, None) != value:
                    raise ValueError(f"{board}: unexpected or repeated build option {key}")
        if expected:
            raise ValueError(f"{board}: incomplete Backbone TMF configuration")
        status = None if status_dir is None else status_dir / f"{board}.log"
        digest = verify(build, status)
        if digest in identities.values():
            raise ValueError(f"{board}: duplicate ELF identity")
        identities[board] = digest
    return identities


def check_attachment(root, status_dir, identities):
    """Require one coherent pre-fault snapshot per member of the four-router lab."""
    routers = []
    for board in PROFILES:
        path = status_dir / f"{board}.log"
        flags = read_flags(root / build_directory(board, btmf=True))
        router = capture(path, flags, identities[board])
        if router["identity"] is None:
            raise ValueError(f"{board}: missing router identity")
        routers.append(router)
        if board == "p4":
            rows = [line.strip() for line in path.read_text().splitlines() if "usb ready=" in line]
            fields = "disconnects errors overflows tx_failures attempts reopens restore_requests"
            pattern = "usb ready=1 fault=0 halted=0" + "".join(f" {key}=[0-9]+" for key in fields.split())
            if len(rows) != 1 or not re.fullmatch(pattern, rows[0]):
                raise ValueError("p4: expected one ready USB status without fault or halt")
    if (len({r["channel"] for r in routers}) != 1 or
            len({r["identity"][1] for r in routers}) != 1 or
            len({r["identity"][0] for r in routers}) != len(routers) or
            sum(r["role"] == "leader" for r in routers) != 1):
        raise ValueError("expected four distinct routers on one channel and partition with one leader")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-dir", type=Path, help="one lab status and lab boot per BOARD.log, plus lab usb on P4")
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        identities = verify_fleet(root, args.status_dir)
        if args.status_dir is not None:
            check_attachment(root, args.status_dir, identities)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as error:
        parser.error(str(error))
    scope = "builds and saved attachment records" if args.status_dir else "builds only"
    print(f"PASS  four distinct Backbone TMF images ({scope})")
