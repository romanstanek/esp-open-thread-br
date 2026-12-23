"""Check private evidence of one in-place P4 radio reconnect and subsequent transit."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from endurance import number
from restore_trial import check_probe_health, check_wired, require, snapshot
from verify import read_flags


def sample(path, flags, elf):
    info, health, phase, timing, routes, traffic = snapshot(path, "p4", flags, elf, live_usb=True)
    require(phase != "unarmed" and health["stack"].get("usb_watch") and
            health.get("rcp") and health.get("mac"), "missing recovery diagnostics")
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    # A grant can be opened, used and closed between polls. Keep the
    # per-boot totals so a quiet trial can still follow earlier experiments.
    other_traffic = []
    for pattern in (r"manual_reverse_echo=0 reverse_requests=([0-9]+) reverse_replies=([0-9]+)",
                    r"auto_reverse_echo=0",
                    r"manual_service=off service_requests=([0-9]+) service_replies=([0-9]+) "
                    r"service_errors=([0-9]+) service_unreachable=([0-9]+)",
                    r"auto_matter=0", r"matter_grants=([0-9]+) matter_remaining_ms=0 matter_peers=0",
                    r"manual_service_reports=0"):
        rows = [line for line in lines if pattern.partition("=")[0] + "=" in line]
        match = re.fullmatch(pattern, rows[0]) if len(rows) == 1 else None
        require(match, "unexpected forwarding permissions")
        other_traffic.extend(map(number, match.groups()))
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
    episodes, idle, confirmed = map(number, (episodes, idle, confirmed))
    attempts, reopens, requests = health["usb"][-3:]
    require(confirmed <= reopens == episodes <= attempts <= 5 * episodes and
            idle <= episodes and requests == 0, "inconsistent recovery history")
    radio = dict(zip(("disconnects", "errors", "overflows", "tx_failures", "attempts", "reopens"),
                     health["usb"][:-1]))
    radio.update(episodes=episodes, idle_attempts=idle, spinel_confirmations=confirmed, **health["rcp"])
    continuity = (boot_id, phase, timing, health["code"], info["channel"], info["identity"][1],
                  info["radio_version_sha256"], info["next_boot"], routes, tuple(other_traffic))
    return continuity, info, health, radio, routes, traffic


def verify(directory, flags, elf, *, idle=False):
    samples = [sample(directory / (name + ".log"), flags, elf) for name in ("before", "ready", "after")]
    before, ready, after = samples
    require(len({"usb_transport" in sample[2] for sample in samples}) == 1, "mixed USB transport coverage")
    require(before[0] == ready[0] == after[0] and ready[1] == after[1], "boot, routing or permissions changed")
    # A detach and rejoin during recovery is allowed, but the two
    # measured echoes must fall within a stable post-recovery interval.
    require(before[2]["t"] < ready[2]["t"], "expected increasing uptime")
    require(all(ready[2]["counters"][k] >= v for k, v in before[2]["counters"].items()), "counter decreased")
    traffic = check_probe_health(ready[2], after[2])
    for left, right in zip(samples, samples[1:]):
        require(all(right[2]["mac"][k] >= v for k, v in left[2]["mac"].items()), "MAC counter decreased")
        require(all(a <= b for a, b in zip(left[5], right[5])), "forwarding counters decreased")
    delta = {k: v - before[3][k] for k, v in ready[3].items()}
    require(ready[3] == after[3] and min(delta.values()) >= 0, "unstable radio counters")
    require(all(delta[k] == 1 for k in ("episodes", "disconnects", "reopens", "spinel_confirmations"))
            and 1 <= delta["attempts"] <= 5 and delta["idle_attempts"] <= 1, "expected one recovery")
    # Each delay may wake one tick early at 100 Hz. Both uptimes truncate to seconds.
    window = ready[2]["t"] - before[2]["t"]
    attempts = delta["attempts"]
    nominal = sum((1, 2, 4, 8, 12)[:attempts]) * 1000
    require((window + 1) * 1000 > nominal - attempts * 10, "retry delays exceed capture interval")
    if idle:
        require(delta["idle_attempts"] == 1 and before[5] == ready[5], "expected idle recovery")
    require(tuple(b-a for a, b in zip(ready[5], after[5])) == (2, 2, 0), "expected two forwarded pairs")
    timeout, rtts = check_wired(directory / "wired.txt", 1232, ready[4], ready[2], after[2])
    return dict(board="p4", probe_traffic=traffic, radio_deltas=delta, idle_required=idle,
                observation_window_s=window,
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
        report = verify(args.directory, flags, hashlib.sha256(image).hexdigest(), idle=args.idle)
    except (OSError, ValueError, KeyError):
        parser.error("check private snapshots, matching P4 USB recovery build and wired echo evidence")
    print(json.dumps(report, sort_keys=True))
