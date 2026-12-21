#!/usr/bin/env python3
"""Summarize a single router's saved lab health stream as JSON. No device access."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

TASKS = {
    "w5500": "caller ot_main infra tcpip sys_evt w5500_tsk esp_timer".split(),
    "p4-usb": "caller ot_main infra tcpip sys_evt emac_rx usb_events USB-CDC esp_timer".split(),
}
QUEUES = "ip6_mb 6lo_tx_mb 6lo_rx_mb mpl_mb mle_mb coap_mb coap_sec_mb app_coap_mb".split()
IP = "ip_tx_ok ip_tx_err ip_rx_ok ip_rx_err".split()
MLE = "mle_attach mle_part_chg mle_parent_chg mle_detached mle_child mle_router mle_leader".split()
RESETS = ("unknown poweron ext sw panic int_wdt task_wdt wdt deepsleep brownout sdio usb jtag "
          "efuse pwr_glitch cpu_lockup").split()
SECTIONS = ("health", "heap_internal", "stack_min_bytes", "ot_buffers", "ot_children", "ot_counters")


def require(condition):
    if not condition:
        raise ValueError("invalid health record")


def number(value, bits=32):
    require(re.fullmatch(r"[0-9]{1,20}", value))
    n = int(value)
    require(n < 1 << bits)
    return n


def fields(tokens, expected):
    pairs = [token.partition("=") for token in tokens]
    require([key for key, _, _ in pairs] == expected)
    return {key: value for key, _, value in pairs}


def decode(parts):
    header = fields(parts[0], ["uptime_s", "uptime", "reset", "reset_code"])
    t = number(header["uptime_s"], 64)
    require(header["uptime"] == f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m{t%60:02}s")
    code = number(header["reset_code"])
    require(header["reset"] == (RESETS[code] if code < len(RESETS) else "unknown"))
    heap = fields(parts[1], "free min_free largest alloc free_blocks alloc_blocks".split())
    heap = {k: number(v) for k, v in heap.items()}
    require(max(heap["min_free"], heap["largest"]) <= heap["free"])
    names = [token.partition("=")[0] for token in parts[2]]
    profile = next((key for key, tasks in TASKS.items() if names == tasks), None)
    require(profile is not None)
    stack = fields(parts[2], TASKS[profile])
    caller, sep, value = stack["caller"].partition(":")
    require(caller and sep)
    stack["caller"] = value
    stack = {k: None if v == ("unknown" if k == "caller" else "inactive") else number(v)
             for k, v in stack.items()}
    sample = dict(t=t, reset=header["reset"], code=code, heap=heap, stack=stack, counters={},
                  task_profile=profile)
    if len(parts) == 4:
        status = fields(parts[3], ["state", "reason"])
        require(status["state"] == "unavailable" and status["reason"] in ("lock_timeout", "no_instance"))
        return dict(sample, unavailable=status["reason"])

    buf = fields(parts[3], ["total", "free", "used", "max_used", *QUEUES])
    queues = {}
    for key in QUEUES:
        messages, buffers = buf[key].split("/")
        number(messages, 16)
        queues[key] = number(buffers, 16)
    total, free, used = [None if buf[k] == "unknown" else number(buf[k], 16)
                         for k in ("total", "free", "used")]
    require(used == (None if None in (total, free) else total - free))
    children = fields(parts[4], "role active restoring total max free sleepy queued_msgs".split())
    role = children.pop("role")
    require(role in ("disabled", "detached", "child", "router", "leader", "unknown"))
    c = {k: number(v, 32 if k == "queued_msgs" else 16) for k, v in children.items()}
    require(c["sleepy"] <= c["total"] == c["active"] + c["restoring"])
    require(c["total"] + c["free"] == c["max"])
    tokens = parts[5]
    for group, keys, bits in (("ip", IP, 32), ("mle", MLE, 16)):
        if tokens[:1] == [group + "_counters=unavailable"]:
            tokens = tokens[1:]
        else:
            values = fields(tokens[:len(keys)], keys)
            sample["counters"].update({k: number(v, bits) for k, v in values.items()})
            tokens = tokens[len(keys):]
    require(not tokens)
    return dict(sample, role=role, free=free, used=used, queues=queues, max_used=number(buf["max_used"], 16),
                queued=c["queued_msgs"], children=c["total"])


def snapshots(lines, expected_elf=None):
    bracket_open = False
    parts = []
    digest = None
    for line_no, line in enumerate(lines, 1):
        # A prefixed snapshot cannot be safely ignored among raw samples.
        if any(marker in line and not line.lstrip().startswith(marker)
               for marker in ("health uptime_s=", "app_elf_sha256=")):
            raise ValueError(f"prefixed record at line {line_no}")
        tokens = line.split()
        if not tokens:
            continue
        section = tokens[0]
        if section.startswith("app_elf_sha256="):
            if not re.fullmatch(r"app_elf_sha256=[0-9a-f]{64}", line.strip()) or digest not in (None, section):
                raise ValueError(f"inconsistent build identity at line {line_no}")
            if expected_elf is not None:
                if parts or section != "app_elf_sha256=" + expected_elf:
                    raise ValueError(f"unexpected build identity at line {line_no}")
                bracket_open = False
            digest = section
        if section not in SECTIONS and section != "ot_status":
            continue
        unavailable = section == "ot_status" and len(parts) == 3
        if not unavailable and section != SECTIONS[len(parts)]:
            raise ValueError(f"unexpected health section at line {line_no}")
        if expected_elf is not None and not parts:
            if digest is None:
                raise ValueError("missing build identity before first sample")
            bracket_open = True
        parts.append(tokens[1:])
        if unavailable or len(parts) == len(SECTIONS):
            try:
                sample = decode(parts)
            except ValueError:
                raise ValueError(f"invalid snapshot ending at line {line_no}") from None
            yield sample
            parts = []
    if parts:
        raise ValueError("truncated final snapshot")
    if bracket_open:
        raise ValueError("missing build identity after last sample")


def summarize(lines, min_span, max_gap, max_heap_drop=None, expected_elf=None, require_ip_progress=False):
    active_intervals = 0
    issues, roles, inactive = Counter(), Counter(), Counter()
    minima, peaks, queue_peaks, boots = {}, {}, {}, []
    previous = None
    profile = None
    count = largest_gap = longest_run = 0
    run_start = 0
    first_issue = {}

    def flag(reason):
        issues[reason] += 1
        first_issue.setdefault(reason, count)

    for s in snapshots(lines, expected_elf):
        if profile is not None and profile != s["task_profile"]:
            raise ValueError("mixed health task profiles")
        profile = s["task_profile"]
        count += 1
        heap = s["heap"]
        if not previous or s["t"] < previous["t"] or s["code"] != previous["code"]:
            if previous:
                flag("boot_discontinuity")
            if s["reset"] not in ("poweron", "sw", "ext", "usb", "jtag"):
                flag("reset_needs_review")
            boot = dict(first_sample=count, reset=s["reset"], start_s=s["t"], samples=0,
                        heap_free_start=heap["free"], largest_start=heap["largest"],
                        counter_delta={k: 0 for k in IP + MLE})
            boots.append(boot)
            run_start = s["t"]
            previous = None
        else:
            gap = s["t"] - previous["t"]
            largest_gap = max(largest_gap, gap)
            if not gap:
                flag("duplicate_uptime")
            if gap > max_gap:
                flag("sampling_gap")
                run_start = s["t"]
            if 0 < gap <= max_gap:
                keys = ("ip_tx_ok", "ip_rx_ok")
                if all(k in previous["counters"] and k in s["counters"] for k in keys):
                    stalled = [k for k in keys if s["counters"][k] <= previous["counters"][k]]
                    if not stalled:
                        active_intervals += 1
                    elif require_ip_progress:
                        for k in stalled:
                            flag(k + "_no_progress")
                elif require_ip_progress:
                    flag("ip_progress_unknown")
            if heap["min_free"] > previous["heap"]["min_free"]:
                flag("heap_watermark_reset")

        longest_run = max(longest_run, s["t"] - run_start)
        boot["samples"] += 1
        boot["end_s"] = s["t"]
        boot["span_s"] = s["t"] - boot["start_s"]
        boot["heap_free_change"] = heap["free"] - boot["heap_free_start"]
        boot["largest_change"] = heap["largest"] - boot["largest_start"]
        if max_heap_drop is not None and boot["heap_free_change"] < -max_heap_drop:
            flag("heap_drop_exceeded")
        # Preserve evidence of later failures even if a missing reading
        # has already made the whole segment's delta unknowable.
        deltas = boot["counter_delta"]
        for key in deltas:
            if key not in s["counters"]:
                deltas[key] = None
                continue
            if not previous or key not in previous["counters"]:
                continue
            change = s["counters"][key] - previous["counters"][key]
            if change < 0:
                flag("counter_decrease")
                deltas[key] = None
            elif deltas[key] is not None:
                deltas[key] += change
            if key in ("ip_tx_err", "ip_rx_err") and change > 0:
                flag("ip_errors_increased")
        for key in ("free", "min_free", "largest"):
            minima["heap_" + key] = min(minima.get("heap_" + key, heap[key]), heap[key])
        if heap["largest"] < 16384:
            flag("small_largest_block")
        for task, value in s["stack"].items():
            if value is None:
                inactive[task] += 1
                if task != "infra" or (previous and previous["stack"][task] is not None):
                    flag("missing_stack")
            else:
                key = "stack_" + task
                minima[key] = min(minima.get(key, value), value)
                if value < 512:
                    flag("low_stack")
        if "unavailable" in s:
            flag(s["unavailable"])
        else:
            roles[s["role"]] += 1
            if s["role"] not in ("router", "leader"):
                flag("not_routing_role")
            if len(s["counters"]) < len(IP + MLE):
                flag("missing_counters")
            if s["used"] is None:
                flag("unknown_buffers")
            else:
                minima["buffers_free"] = min(minima.get("buffers_free", s["free"]), s["free"])
                if not s["free"]:
                    flag("buffers_exhausted")
            for key, value in s["queues"].items():
                queue_peaks[key] = max(queue_peaks.get(key, 0), value)
            for key in ("used", "max_used", "queued", "children"):
                if s[key] is not None:
                    peaks[key] = max(peaks.get(key, 0), s[key])
        previous = s
    if not count:
        raise ValueError("no health snapshots")
    for boot in boots:
        if boot["samples"] == 1:
            boot["counter_delta"] = None
    if count < 2 or longest_run < min_span:
        flag("insufficient_span")
    return dict(expected_elf=expected_elf, require_ip_progress=require_ip_progress,
                bidirectional_intervals=active_intervals, samples=count, task_profile=profile,
                required_span_s=min_span, allowed_gap_s=max_gap, largest_gap_s=largest_gap,
                longest_run_s=longest_run, first_issue_sample=first_issue,
                max_heap_drop=max_heap_drop, queue_buffer_peaks=queue_peaks,
                segments=boots, roles=roles, minima=minima, peaks=peaks, missing_stacks=inactive, issues=issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--min-span-s", type=int, default=48 * 3600, help="required continuous seconds (default 172800)")
    parser.add_argument("--max-gap-s", type=int, default=900, help="largest permitted interval (default 900)")
    parser.add_argument("--max-heap-drop", type=int, help="allowed drop in free bytes from segment start")
    parser.add_argument("--expected-elf", help="require matching lab status ELF hashes before and after samples")
    parser.add_argument("--require-ip-progress", action="store_true",
                        help="require increasing IP TX and RX successes in each sampled interval")
    args = parser.parse_args()
    if args.expected_elf is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_elf):
        parser.error("expected ELF must be 64 lowercase hexadecimal characters")
    if args.min_span_s < 0 or args.max_gap_s <= 0:
        parser.error("span must be nonnegative and gap must be positive")
    if args.max_heap_drop is not None and args.max_heap_drop < 0:
        parser.error("heap drop must be nonnegative")
    try:
        with args.log.open(encoding="utf-8", errors="replace") as lines:
            report = summarize(lines, args.min_span_s, args.max_gap_s, args.max_heap_drop,
                               args.expected_elf, args.require_ip_progress)
    except OSError:
        parser.error("cannot read health log")
    except ValueError as error:
        parser.error(str(error))
    json.dump(report, sys.stdout, sort_keys=True, indent=2)
    print()
    return int(bool(report["issues"]))


if __name__ == "__main__":
    sys.exit(main())
