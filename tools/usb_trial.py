"""Check private evidence of one in-place P4 radio reconnect and subsequent transit."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from endurance import number
from fleet_endurance import extended_mac
from restore_trial import P4_BOOT_FORMAT, check_continuity, check_wired, inactive_grants, require, snapshot
from verify import read_flags


def sample(path, flags, elf):
    info, health, phase, timing, routes, traffic = snapshot(path, "p4", flags, elf, live_usb=True)
    require(phase != "unarmed" and health["stack"].get("usb_watch") and
            health.get("rcp") and health.get("mac"), "missing recovery diagnostics")
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    usb = [line for line in lines if line.startswith("usb")]
    require(len(usb) == 4 and usb[0].startswith("usb ready="), "expected one USB status")
    start = lines.index(usb[0])
    require(lines[start:start+4] == usb, "split USB record")
    match = re.fullmatch(r"usb_recovery episodes=(\d+) restart_due_uptime_ms=0\n"
                         r"usb_boot_id=([0-9a-f]{16})\n"
                         r"usb_quarantined=0 idle_attempts=(\d+) spinel_confirmations=(\d+)",
                         "\n".join(usb[1:]))
    require(match, "incomplete or unsettled recovery")
    episodes, boot_id, idle, confirmed = match.groups()
    require(health.get("p4_boot_id", boot_id) == boot_id, "USB and status boot IDs disagree")
    episodes, idle, confirmed = map(number, (episodes, idle, confirmed))
    attempts, reopens, requests = health["usb"][-3:]
    require(confirmed <= reopens == episodes <= attempts <= 5 * episodes and
            idle <= episodes and requests == 0, "inconsistent recovery history")
    radio = dict(zip(("disconnects", "errors", "overflows", "tx_failures", "attempts", "reopens"),
                     health["usb"][:-1]))
    radio.update(episodes=episodes, idle_attempts=idle, spinel_confirmations=confirmed, **health["rcp"])
    continuity = (boot_id, phase, timing, health["code"], info["channel"], info["identity"][1],
                  info["radio_version_sha256"], info["next_boot"], routes, inactive_grants(lines))
    return continuity, info, health, radio, routes, traffic


def verify(directory, flags, elf, *, idle=False, require_p4_id=False, expected_mac_extra=None):
    samples = [sample(directory / (name + ".log"), flags, elf) for name in ("before", "ready", "after")]
    before, ready, after = samples
    ids = ["p4_boot_id" in sample[2] for sample in samples]
    require(all(ids) or (not require_p4_id and not any(ids)), "missing P4 status boot ID")
    require(len({"usb_transport" in sample[2] for sample in samples}) == 1, "mixed USB transport coverage")
    traffic, delta = check_continuity(samples, expected_mac_extra=expected_mac_extra)
    require(all(delta[k] == 1 for k in ("episodes", "disconnects", "reopens", "spinel_confirmations"))
            and 1 <= delta["attempts"] <= 5 and delta["idle_attempts"] <= 1, "expected one recovery")
    # Each delay may wake one tick early at 100 Hz. Both uptimes truncate to seconds.
    window = ready[2]["t"] - before[2]["t"]
    attempts = delta["attempts"]
    nominal = sum((1, 2, 4, 8, 12)[:attempts]) * 1000
    require((window + 1) * 1000 > nominal - attempts * 10, "retry delays exceed capture interval")
    if idle:
        require(delta["idle_attempts"] == 1 and before[5] == ready[5], "expected idle recovery")
    timeout, rtts = check_wired(directory / "wired.txt", 1232, ready[4], ready[2], after[2])
    return dict(board="p4", probe_traffic=traffic, radio_deltas=delta, idle_required=idle,
                observation_window_s=window, p4_boot_id_checked=all(ids),
                wired_rtt_ms=rtts, interim_timeout=timeout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--idle", action="store_true")
    args = parser.parse_args()
    build = Path(__file__).resolve().parents[1] / "build-p4-recovery"
    try:
        flags = read_flags(build)
        cache = (build / "CMakeCache.txt").read_text().splitlines()
        require(flags["IDF_TARGET"] == '"esp32p4"' and all(cache.count(row) == 1 for row in
                ("LAB_USB_RECOVERY:BOOL=ON", "LAB_OTA:BOOL=OFF", "LAB_BOARD:STRING=p4")), "wrong build")
        image = (build / "open_br_ping.elf").read_bytes()
        require(image, "empty ELF")
        report = verify(args.directory, flags, hashlib.sha256(image).hexdigest(), idle=args.idle,
                        require_p4_id=P4_BOOT_FORMAT in image, expected_mac_extra=extended_mac(image))
    except (OSError, ValueError, KeyError):
        parser.error("check private snapshots, matching P4 USB recovery build and wired echo evidence")
    print(json.dumps(report, sort_keys=True))
