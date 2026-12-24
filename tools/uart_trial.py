#!/usr/bin/env python3
"""Check one responsive UART RCP restoration and subsequent wired transit on the same host boot."""
import argparse
import hashlib
import json
from pathlib import Path

from btmf_fleet import check_btmf_profile, check_radio_lines
from fleet_endurance import HOST_LINKS, build_directory, extended_mac
from restore_trial import UART_BOOT_FORMAT, check_continuity, check_wired, inactive_grants, require, snapshot
from verify import read_flags, verify_board_flags


BOARDS = ("s3", "waveshare", "mp10")
FAULTS = ("reset", "timeout")


def sample(path, board, flags, elf):
    info, health, phase, timing, routes, traffic = snapshot(path, board, flags, elf)
    require(phase == "armed" and health.get("rcp") and health.get("mac"),
            "missing automatic recovery diagnostics")
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    require(lines[2].partition(" role=")[0] == HOST_LINKS[board] and
            not any(line.startswith("usb") for line in lines), "unexpected transport")
    require(health.get("uart_boot_id"), "missing UART boot ID")
    # Read live power before sampling counters so a fault during the GET
    # is visible in this snapshot, including the final poll.
    start = next((i for i, line in enumerate(lines) if line.startswith("health uptime_s=")), None)
    require(start is not None, "missing health header")
    power = check_radio_lines(board, lines[:start])
    require(not any("txpower" in line or " dBm" in line for line in lines[start:]), "extra radio query")
    require([line for line in lines if "withdrawal_ra=" in line] == ["withdrawal_ra=none cleanup=none"],
            "unexpected withdrawal or cleanup")
    continuity = (health["uart_boot_id"], power, timing, health["code"], info["channel"], info["identity"][1],
                  info["radio_version_sha256"], info["next_boot"], routes, inactive_grants(lines))
    return continuity, info, health, health["rcp"], routes, traffic


def verify(directory, board, flags, elf, *, fault, expected_mac_extra=None):
    require(board in BOARDS and fault in FAULTS and flags["IDF_TARGET"] == '"esp32s3"',
            "expected a UART board and one fault type")
    samples = [sample(directory / (name + ".log"), board, flags, elf) for name in ("before", "ready", "after")]
    before, ready, after = samples
    traffic, delta = check_continuity(samples, expected_mac_extra=expected_mac_extra)
    require(delta == dict(rcp_timeout=int(fault == "timeout"), rcp_reset=int(fault == "reset"),
                          rcp_restore=1, spinel_parse=0), "expected one fault and one restoration")
    timeout, rtts = check_wired(directory / "wired.txt", 1232, ready[4], ready[2], after[2])
    return dict(board=board, fault=fault, probe_traffic=traffic, radio_deltas=delta,
                observation_window_s=ready[2]["t"] - before[2]["t"],
                wired_rtt_ms=rtts, interim_timeout=timeout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARDS)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--fault", required=True, choices=FAULTS)
    args = parser.parse_args()
    build = Path(__file__).resolve().parents[1] / build_directory(args.board, btmf=True)
    try:
        check_btmf_profile(build, args.board)
        flags = read_flags(build)
        verify_board_flags(args.board, flags)
        image = (build / "open_br_ping.elf").read_bytes()
        require(UART_BOOT_FORMAT in image, "missing UART boot ID format")
        report = verify(args.directory, args.board, flags, hashlib.sha256(image).hexdigest(), fault=args.fault,
                        expected_mac_extra=extended_mac(image))
    except (OSError, ValueError, KeyError, SystemExit):
        parser.error("check private snapshots, matching UART Backbone TMF build and wired echo evidence")
    print(json.dumps(report, sort_keys=True))
