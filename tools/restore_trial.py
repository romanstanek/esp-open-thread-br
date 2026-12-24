#!/usr/bin/env python3
"""Check saved cold-start or UART restart evidence for one isolated, sole Ethernet gateway.

Both post-boot observations must be clean since startup. Legacy captures
without Spinel metrics report zero coverage and cannot establish RCP health.
"""
import argparse
import hashlib
from ipaddress import IPv6Network
import json
from pathlib import Path
import re

from endurance import USB_COUNTERS, USB_STATE, check_mac_sample, ip_delta, mac_delta, number, snapshots
from fleet_endurance import PROFILES, build_directory, extended_mac
from pair_preflight import capture
from soak_probes import check_stamp, elapsed_ms, wired_pair
from verify import read_flags


UART_MARKERS = ("UART RCP reset failed", "UART RCP incompatible", "UART OpenThread startup failed",
                "uart_restart", "UART restart withheld")
UART_BOOT_FORMAT = b"uart_boot_id=%016llx\n\x00"
P4_BOOT_FORMAT = b"p4_boot_id=%016llx\n\x00"
BOOT_CHECK_FORMAT = b"boot_check=match\x00"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def status_boot_id(lines, key):
    ids = [i for i, line in enumerate(lines) if "uart_boot_id" in line or "p4_boot_id" in line]
    if not ids:
        return None
    require(len(ids) == 1 and ids[0] > 0 and lines[ids[0]-1].startswith("thread_router ") and
            re.fullmatch(key + r"=[0-9a-f]{16}", lines[ids[0]]), "unexpected or ambiguous status boot ID")
    return lines[ids[0]].partition("=")[2]


def check_commands(lines):
    # Read-only status polls are allowed. An explicit intervention can
    # restore a route or re-arm a service before the next snapshot.
    # The optional mdns_follow row appears only when rearming is enabled,
    # even if the worker is currently waiting for a usable route.
    change = re.compile(
        r"\blab\s+(?:auto|stop|publish|reverse|service|boot\s+(?:save|off)|"
        r"(?:btmf|mld|srp)\s+(?:on|off)|srp\s+mdns\s+(?:on|off|require|follow)|group\s+(?!status\b)\S+)"
        r"\b|\bmdns_follow\s*=|(?:^|open-br>\s*)ot\s+(?:thread\s+(?:start|stop)|ifconfig\s+(?:up|down)|"
        r"br\s+(?:enable|disable|(?:routeprf|rioprf|omrconfig)\s+\w+)|"
        r"reset|factoryreset|state\s+\w+|dataset\s+(?:set|commit|init|clear))\b")
    require(not any(change.search(line.strip()) for line in lines), "unexpected recovery intervention")


def snapshot(path, board, flags, elf, *, live_usb=False, post_boot=False, require_boot_check=False):
    require(not live_usb or board == "p4", "USB recovery requires P4")
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]

    def one(marker, pattern):
        found = [line for line in lines if marker in line]
        match = re.fullmatch(pattern, found[0]) if len(found) == 1 else None
        require(match, "missing or ambiguous " + marker)
        return match.groups()

    require(len(lines) > 2 and lines[0].startswith("boot_restore=") and
            lines[1] == "app_elf_sha256=" + elf, "expected a complete status after the boot record")
    info = capture(path, flags, elf)
    require(info["identity"] and (live_usb or info["next_boot"]["mode"] == "automatic"),
            "missing router identity or automatic boot profile")
    check_commands(lines)
    if board != "p4":
        require(not any(marker in line for line in lines for marker in UART_MARKERS),
                "unexpected UART fault in status snapshot")
    if post_boot:
        # Older captures may predate individual grants. Explicit permission
        # or its recorded use contradicts an unattended, echo-only reboot.
        for pattern in ("manual_reverse_echo=0 reverse_requests=0 reverse_replies=0",
                        "auto_reverse_echo=0",
                        "manual_service=off service_requests=0 service_replies=0 service_errors=0 service_unreachable=0",
                        "auto_matter=0", "matter_grants=0 matter_remaining_ms=0 matter_peers=0",
                        "manual_service_reports=0", "withdrawal_ra=none cleanup=none"):
            marker = pattern.partition("=")[0] + "="
            if any(marker in line for line in lines):
                one(marker, pattern)
    phase, *fields = one("boot_restore=", r"boot_restore=(armed|unarmed|not_started)"
                         r"(?: started_ms=(\d+) finished_ms=(\d+) role_waits=(\d+) link_waits=(\d+)"
                         r" role_retries=(\d+) link_retries=(\d+))?")
    require((phase == "not_started") == (fields[0] is None), "incomplete boot record")
    records = list(snapshots(lines))
    profile = "p4-recovery" if live_usb else PROFILES[board]
    require(len(records) == 1 and records[0]["tagged"] and records[0]["task_profile"] == profile
            and records[0].get("role") == info["role"], "inconsistent health sample")
    health = records[0]
    checks = [i for i, line in enumerate(lines) if "boot_check" in line]
    if checks or require_boot_check:
        require(len(checks) == 1 and checks[0] > 0 and lines[checks[0]] == "boot_check=match"
                and lines[checks[0]-1].startswith("Next boot: automatic,"),
                "missing or invalid live boot check")
    health["boot_check"] = bool(checks)
    key = "p4_boot_id" if board == "p4" else "uart_boot_id"
    boot_id = status_boot_id(lines, key)
    if boot_id is not None:
        health[key] = boot_id
    require(health["t"] <= (2**63 - 1) // 1_000_000, "invalid device uptime")
    require(health["stack"]["infra"] is not None and "ip_tx_ok" in health["counters"]
            and "mle_attach" in health["counters"], "missing routing task or Thread counters")
    markers = ["host=", "thread_router ", "routes ready ", "Route update failures=", "lab enabled=", "Next boot:"]
    if board == "p4":
        markers.append("usb ready=")
    markers.append("health ")
    require([marker for line in lines for marker in markers if line.startswith(marker)] == markers,
            "unexpected snapshot order")
    timing = None
    if fields[0] is not None:
        timing = tuple(map(int, fields))
        start, end, *counts = timing
        require(0 <= start <= end < (health["t"] + 1) * 1000 and end <= (2**63 - 1) // 1000
                and max(counts) < 2**32,
                "inconsistent restore clock")
        # Each counted iteration backs off for a second. A link retry also
        # exhausted sixty 100 ms polls. Allow one early tick per delay.
        tick_hz = int(flags.get("FREERTOS_HZ", 100))
        require(tick_hz > 0, "invalid scheduler rate")
        ticks = sum(counts) * (tick_hz - 1) + counts[3] * 60 * max(0, tick_hz // 10 - 1)
        require((end - start + 1) * tick_hz > ticks * 1000, "restore waits exceed elapsed time")
    if board == "p4":
        usb = one("usb ready=", r"usb ready=1 fault=0 halted=0 disconnects=([0-9]+) errors=([0-9]+) "
                                r"overflows=([0-9]+) tx_failures=([0-9]+) attempts=([0-9]+) "
                                r"reopens=([0-9]+) restore_requests=([0-9]+)")
        health["usb"] = tuple(map(int, usb))
        require(max(health["usb"]) < 2**32, "invalid USB counters")
        if "usb_transport" in health:
            observed = tuple(health["usb_transport"][key] for key in USB_STATE + USB_COUNTERS)
            require(observed == (1, 0, 0, *health["usb"]), "USB changed between status and health")
    routes = tuple(map(IPv6Network, one("routes ready", r"routes ready ethernet=(\S+) thread=(\S+)")))
    require(all(net.prefixlen == 64 for net in routes) and routes[0] != routes[1] and
            not any("automatic routes inactive" in line for line in lines), "invalid active routes")
    one("Route update failures=", r"Route update failures=0")
    traffic = tuple(map(int, one("lab enabled=", r"lab enabled=1 requests=(\d+) replies=(\d+) denied=(\d+)")))
    require(max(traffic) < 2**32, "invalid forwarding counters")
    return info, health, phase, timing, routes, traffic


def uart_delay(path, uptime):
    lines = path.read_text().splitlines()
    check_commands(lines)
    # Incompatibility and a missing radio share the restart timestamp.
    # Only a single reset-failed warning can establish this trial's cause.
    rows = [line.strip() for line in lines if any(m in line for m in UART_MARKERS)]
    # An idle REPL prints its prompt without a newline before this asynchronous fault.
    require(len(rows) == 2 and rows[0].removeprefix("open-br> ") ==
            "UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.",
            "expected a single UART reset failure")
    match = re.fullmatch(r"uart_restart start_us=([0-9]{1,19}) elapsed_us=([0-9]{1,19})", rows[1])
    require(match, "missing UART restart decision")
    start, elapsed = map(int, match.groups())
    require(start >= uptime * 1000000 and elapsed >= 30000000 and start + elapsed < 2**63,
            "invalid UART restart timing")
    return elapsed


def check_probe_health(ready, after):
    """Check the two decoded health samples bracketing the wired probes."""
    require(ready["t"] < after["t"], "non-increasing probe uptime")
    left, right = ready["counters"], after["counters"]
    require(all(right[key] >= value for key, value in left.items()),
            "Thread counters went backwards during the probe interval")
    # SetRole and SetLeaderData count actual transitions. A detach and
    # rejoin can end with the original role, partition and router locator.
    require(all(right[key] == left[key] for key in
                ("mle_part_chg", "mle_detached", "mle_child", "mle_router", "mle_leader")),
            "Thread role or partition changed during probes")
    # Two forwarded echoes require two completed IPv6 sends (an ACK may
    # be lost) and two received datagrams on this sole Thread gateway.
    gap = after["t"] - ready["t"]
    ip = ip_delta(ready, after, gap)
    require(ip and ip["ip_tx_ok"] + ip["ip_tx_err"] >= 2 and ip["ip_rx_ok"] >= 2,
            "insufficient Thread IP traffic for two echoes")
    mac = mac_delta(ready, after, gap)
    if "mac" in ready or "mac" in after:
        require(mac and mac["mac_tx"] >= 2 and mac["mac_rx"] >= 2,
                "inconsistent MAC traffic for two echoes")
    return dict(ip=ip, mac=mac)


def inactive_grants(lines):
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
    return tuple(other_traffic)


def check_mac_format(samples, expected_mac_extra):
    # An unavailable reading does not identify the counter layout. All
    # populated readings must still describe the same firmware format.
    require(len({"mac" in sample for sample in samples}) == 1 and
            len({frozenset(sample["mac"]) for sample in samples if sample.get("mac") is not None}) <= 1,
            "mixed MAC counter formats")
    for sample in samples:
        check_mac_sample(sample, expected_mac_extra)


def check_continuity(samples, *, expected_mac_extra=None):
    before, ready, after = samples
    require(before[0] == ready[0] == after[0] and ready[1] == after[1], "boot, routing or permissions changed")
    # A detach and rejoin during recovery is allowed, but the two
    # measured echoes must fall within a stable post-recovery interval.
    require(before[2]["t"] < ready[2]["t"], "expected increasing uptime")
    require(all(ready[2]["counters"][k] >= v for k, v in before[2]["counters"].items()), "counter decreased")
    check_mac_format((before[2], ready[2], after[2]), expected_mac_extra)
    traffic = check_probe_health(ready[2], after[2])
    for left, right in zip(samples, samples[1:]):
        require(all(right[2]["mac"][k] >= v for k, v in left[2]["mac"].items()), "MAC counter decreased")
        require(all(a <= b for a, b in zip(left[5], right[5])), "forwarding counters decreased")
    delta = {k: v - before[3][k] for k, v in ready[3].items()}
    require(ready[3] == after[3] and min(delta.values()) >= 0, "unstable radio counters")
    require(tuple(b-a for a, b in zip(ready[5], after[5])) == (2, 2, 0), "expected two forwarded pairs")
    return traffic, delta


def check_wired(path, size, routes, ready, after):
    """Bound the ping interval by device uptime without assuming synchronized clocks."""
    with path.open() as stream:
        source, target, timeout, rtts, last = wired_pair(stream, size, set(), None, None)
        require(not stream.read(1), "extra wired evidence")
        stream.seek(0)
        stream.readline()  # Validated ping6 header.
        # An interim timeout can precede either reply. Anchor the start
        # to sequence zero's actual arrival and RTT, even if it was last.
        first = check_stamp(next(line for line in stream if "icmp_seq=0 " in line).split()[0], None)
    require(source in routes[0] and target in routes[1], "echo endpoints outside installed routes")
    # Uptime truncates to seconds. Allow nearly one extra second plus
    # wired_pair's 5 ms output skew.
    duration = elapsed_ms(first, last, None) + rtts[0]
    require(duration < (after["t"] - ready["t"] + 1) * 1000 + 5, "probes exceed uptime window")
    return timeout, rtts


def verify(directory, board, flags, elf, *, uart_restart=False, require_uart_id=False, require_p4_id=False,
           require_boot_check=False, expected_mac_extra=None):
    before, ready, after = [snapshot(directory / (name + ".log"), board, flags, elf, post_boot=name != "before",
                                     require_boot_check=require_boot_check)
                            for name in ("before", "ready", "after")]
    for field in ("next_boot", "channel", "radio_version_sha256"):
        require(before[0][field] == ready[0][field] == after[0][field], "changed boot or radio settings")
    require(ready[0] == after[0], "Thread identity changed during probes")
    require(ready[2] == after[2] == "armed" and ready[3] == after[3], "no stable automatic activation")
    reset = "sw" if uart_restart else "poweron"
    require(ready[1]["reset"] == after[1]["reset"] == reset and
            ready[1]["t"] < after[1]["t"] < before[1]["t"], "unexpected reset reason or uptime")
    samples = (before[1], ready[1], after[1])
    check_mac_format(samples, expected_mac_extra)
    traffic = check_probe_health(ready[1], after[1])
    # The old boot may have had faults. On the new boot even identical
    # nonzero samples indicate a problem before the first ready snapshot.
    require(len({sample["boot_check"] for sample in samples}) == 1, "mixed live boot checks")
    for key, required in (("uart_boot_id", require_uart_id), ("p4_boot_id", require_p4_id)):
        ids = [sample.get(key) for sample in samples]
        if required or any(ids):
            require(all(ids) and ids[0] != ids[1] == ids[2], "expected one host reboot")
    require(len({"usb_transport" in sample for sample in samples}) == 1, "mixed USB transport coverage")
    rcp_samples = sum("rcp" in sample for sample in samples)
    require(rcp_samples in (0, 3), "mixed Spinel counter coverage")
    delay = None
    if uart_restart:
        require(board in ("s3", "waveshare", "mp10") and before[0]["identity"][1] == ready[0]["identity"][1],
                "expected UART host on the original partition")
        require(rcp_samples == 3 and all(sample.get("mac") for sample in samples), "missing radio counters")
        delay = uart_delay(directory / "fault.log", before[1]["t"])
    for sample in samples[1:]:
        require(not any(sample.get("rcp", {}).values()), "post-boot Spinel fault or recovery")
        require(not any(sample.get("usb", ())), "post-boot USB fault or recovery")
    require(before[4] == ready[4] == after[4], "routes changed across boot")
    require(tuple(b - a for a, b in zip(ready[5], after[5])) == (2, 2, 0), "expected two forwarded echo pairs")
    timeout, rtts = check_wired(directory / "wired.txt", 8, ready[4], ready[1], after[1])
    start, end, roles, links, role_retries, link_retries = ready[3]
    return dict(board=board, probe_traffic=traffic, reset=reset, uart_delay_us=delay,
                boot_check=samples[0]["boot_check"],
                uart_boot_id_checked="uart_boot_id" in samples[0], p4_boot_id_checked="p4_boot_id" in samples[0],
                worker_started_ms=start, armed_ms=end, worker_elapsed_ms=end-start,
                rcp_samples=rcp_samples, rcp_coverage_complete=rcp_samples == 3,
                role_waits=roles, link_waits=links, role_retries=role_retries, link_retries=link_retries,
                observed_ready_uptime_s=ready[1]["t"], wired_rtt_ms=rtts, interim_timeout=timeout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=PROFILES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--uart-restart", action="store_true", help="check silent UART restart and fault.log")
    args = parser.parse_args()
    build = Path(__file__).resolve().parents[1] / build_directory(args.board, btmf=True)
    try:
        image = (build / "open_br_ping.elf").read_bytes()
        require(image, "empty ELF")
        report = verify(args.directory, args.board, read_flags(build), hashlib.sha256(image).hexdigest(),
                        uart_restart=args.uart_restart, require_uart_id=UART_BOOT_FORMAT in image,
                        require_p4_id=P4_BOOT_FORMAT in image, require_boot_check=BOOT_CHECK_FORMAT in image,
                        expected_mac_extra=extended_mac(image))
    except (OSError, ValueError, KeyError):
        parser.error("check private snapshots, matching Backbone TMF build and wired echo evidence")
    print(json.dumps(report, sort_keys=True))
