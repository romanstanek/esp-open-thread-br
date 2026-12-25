#!/usr/bin/env python3
"""Summarize a single router's saved lab health stream as JSON. No device access."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

BOOT_FAULT = re.compile(
    r"(?:open-br>[ \t]*)?(?:ESP-ROM:esp32|rst:0x[0-9a-fA-F]+\b.*?,[ \t]*boot:0x[0-9a-fA-F]+\b"
    r"|Guru Meditation Error:"
    # uart_fault_stop disables forwarding before waiting for a restart.
    r"|UART (?:RCP reset failed|RCP incompatible|OpenThread startup failed|restart withheld)\b"
    r"|uart_restart\b)"
)

TASKS = {
    "w5500": "caller ot_main infra tcpip sys_evt w5500_tsk esp_timer".split(),
    "ch390": "caller ot_main infra tcpip sys_evt ch390_tsk esp_timer".split(),
    "p4-usb": "caller ot_main infra tcpip sys_evt emac_rx usb_events USB-CDC esp_timer".split(),
    "p4-recovery": "caller ot_main infra tcpip sys_evt emac_rx usb_events USB-CDC esp_timer usb_watch".split(),
}
QUEUES = "ip6_mb 6lo_tx_mb 6lo_rx_mb mpl_mb mle_mb coap_mb coap_sec_mb app_coap_mb".split()
IP = "ip_tx_ok ip_tx_err ip_rx_ok ip_rx_err".split()
MLE = "mle_attach mle_part_chg mle_parent_chg mle_detached mle_child mle_router mle_leader".split()
# The pinned MLE implementation counts actual role entries and partition
# changes. An attach attempt by itself does not establish a transition.
TOPOLOGY = {"mle_part_chg", "mle_detached", "mle_child", "mle_router", "mle_leader"}
MAC = ("mac_tx mac_rx mac_ack_req mac_acked mac_direct_exp mac_indirect_exp mac_cca "
       "mac_abort mac_busy mac_dup mac_fcs").split()
MAC_EXTRA = ["mac_unknown", "mac_sec"]
USB_STATE = ["usb_ready", "usb_fault", "usb_halted"]
USB_COUNTERS = ("usb_disconnects usb_errors usb_overflows usb_tx_failures usb_attempts "
                "usb_reopens usb_restore_requests").split()
ECHO = ["echo32_req", "echo32_reply"]
HISTORY = ["req_seq", "reply_seq"]
ECHO_TIMES = ["req_ms", "reply_ms"]
ECHO_DEPTH = 16
ROUTER_DEPTH = 8
RCP = "rcp_timeout rcp_reset rcp_restore spinel_parse".split()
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


def echo_marker(image, key):
    # Require the entire C string, not an unrelated field ending in _req_ms.
    marker = key.encode() + b"\0"
    return image.startswith(marker) or b"\0" + marker in image


def echo_layout(image):
    """Read the two optional history capabilities once per retained image."""
    seq = [echo_marker(image, k) for k in HISTORY]
    ticks = [echo_marker(image, k) for k in ECHO_TIMES]
    if seq[0] != seq[1] or ticks[0] != ticks[1] or (ticks[0] and not seq[0]):
        raise ValueError("incomplete echo history markers")
    return seq[0], ticks[0]


def echo_outcome_layout(image):
    attempts = b" echo32_attempts=%" in image
    outcomes = b" echo32_outcomes=" in image
    if attempts != outcomes:
        raise ValueError("incomplete echo outcome markers")
    return outcomes


def check_mac_sample(sample, expected_mac_extra):
    """A missing read is distinct from an image with a different MAC layout."""
    if expected_mac_extra and "unavailable" not in sample and "mac" not in sample:
        raise ValueError("MAC counters disagree with image")
    if expected_mac_extra is not None and sample.get("mac") is not None:
        if (MAC_EXTRA[0] in sample["mac"]) is not expected_mac_extra:
            raise ValueError("MAC counters disagree with image")


def check_echo_sample(sample, previous, layout):
    if "unavailable" in sample:
        return
    present, timed = layout
    if ("echo_history" in sample) != present or ("echo_times" in sample) != timed:
        raise ValueError("echo history disagrees with image")
    if not present or not previous or "unavailable" in previous:
        return
    for counter, field, tick in zip(ECHO, HISTORY, ECHO_TIMES):
        delta = sample["echo"][counter] - previous["echo"][counter]
        if delta < 0:
            raise ValueError("echo counter decreased")
        old = previous["echo_history"][field]
        new = sample["echo_history"][field]
        kept = len(new) - delta
        if kept > 0:
            if old[-kept:] != new[:kept]:
                raise ValueError("echo history changed")
            if timed and previous["echo_times"][tick][-kept:] != sample["echo_times"][tick][:kept]:
                raise ValueError("echo timestamps changed")


def check_router_events(sample, previous, expected=None):
    check_retained(sample, previous, expected, "router_events", "router_log", "router event")


def check_echo_outcomes(sample, previous, expected=None):
    check_retained(sample, previous, expected, "echo32_attempts", "echo32_outcomes", "echo outcome")


def check_retained(sample, previous, expected, counter, log, name):
    if "unavailable" in sample:
        return
    present = log in sample
    if expected is not None and present != expected:
        raise ValueError(f"{name}s disagree with image")
    if not previous or "unavailable" in previous:
        return
    if present != (log in previous):
        raise ValueError(f"mixed {name} formats")
    if not present:
        return
    added = sample[counter] - previous[counter]
    if added < 0:
        raise ValueError(f"{name} count decreased")
    kept = len(sample[log]) - added
    if kept > 0 and previous[log][-kept:] != sample[log][:kept]:
        raise ValueError(f"{name} history changed")


def echo_ring(raw, keys, counts, width):
    result = {}
    for key, counter in zip(keys, ECHO):
        count = min(counts[counter], ECHO_DEPTH)
        text = raw[key]
        require(re.fullmatch(r"[0-9a-f]{%d}" % (width * count), text) if count else text == "-")
        result[key] = [int(text[i:i+width], 16) for i in range(0, width * count, width)]
    return result


def decode(parts):
    header = fields(parts[0], ["uptime_s", "uptime", "reset", "reset_code"])
    t = number(header["uptime_s"], 64)
    require(header["uptime"] == f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m{t%60:02}s")
    code = number(header["reset_code"])
    require(header["reset"] == (RESETS[code] if code < len(RESETS) else "unknown"))
    tagged = bool(parts[-1] and parts[-1][-1].startswith("sample_s="))
    if tagged:
        require(parts[-1].pop() == "sample_s=" + header["uptime_s"])
    heap_keys = "free min_free largest alloc free_blocks alloc_blocks".split()
    heap = fields(parts[1][:len(heap_keys)], heap_keys)
    transport = parts[1][len(heap_keys):]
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
    sample = dict(t=t, reset=header["reset"], code=code, heap=heap, stack=stack, caller_task=caller,
                  counters={}, task_profile=profile, tagged=tagged)
    if transport:
        require(tagged and profile in ("p4-usb", "p4-recovery"))
        usb = fields(transport, USB_STATE + USB_COUNTERS)
        sample["usb_transport"] = {k: number(v, 1 if k in USB_STATE else 32) for k, v in usb.items()}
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
    maximum = number(buf["max_used"], 16)
    require(used is None or used <= maximum)
    require(total is None or maximum <= total)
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
    if tokens[:1] == ["mac_counters=unavailable"]:
        sample["mac"] = None
        tokens = tokens[1:]
    elif tokens:
        sample["mac"] = {k: number(v) for k, v in fields(tokens[:len(MAC)], MAC).items()}
        tokens = tokens[len(MAC):]
        if tokens and tokens[0].startswith("mac_unknown="):
            values = fields(tokens[:len(MAC_EXTRA)], MAC_EXTRA)
            sample["mac"].update({k: number(v) for k, v in values.items()})
            tokens = tokens[len(MAC_EXTRA):]
    if tokens:
        require(tagged)
        sample["rcp"] = {k: number(v) for k, v in fields(tokens[:len(RCP)], RCP).items()}
        if len(tokens) > len(RCP):
            tokens = tokens[len(RCP):]
            sample["echo"] = {k: number(v) for k, v in fields(tokens[:len(ECHO)], ECHO).items()}
            if len(tokens) > len(ECHO):
                tokens = tokens[len(ECHO):]
                timed = len(tokens) > len(HISTORY)
                keys = HISTORY + ECHO_TIMES if timed else HISTORY
                if len(tokens) > len(keys):
                    keys = keys + ["router_events", "router_log"]
                if len(tokens) > len(keys):
                    keys = keys + ["echo32_attempts", "echo32_outcomes"]
                raw = fields(tokens, keys)
                sample["echo_history"] = echo_ring(raw, HISTORY, sample["echo"], 4)
                if timed:
                    sample["echo_times"] = echo_ring(raw, ECHO_TIMES, sample["echo"], 8)
                if "router_events" in raw:
                    sample["router_events"] = number(raw["router_events"])
                    count = min(sample["router_events"], ROUTER_DEPTH)
                    log = raw["router_log"]
                    require(len(log) == 11 * count if count else log == "-")
                    entries = [log[i:i+11] for i in range(0, 11 * count, 11)]
                    for entry in entries:
                        require(re.fullmatch(r"[+-][0-9a-f]{10}", entry) and int(entry[1:3], 16) <= 62)
                    sample["router_log"] = entries
                if "echo32_attempts" in raw:
                    sample["echo32_attempts"] = number(raw["echo32_attempts"])
                    count = min(sample["echo32_attempts"], ECHO_DEPTH)
                    log = raw["echo32_outcomes"]
                    require(len(log) == 5 * count if count else log == "-")
                    entries = [log[i:i+5] for i in range(0, 5 * count, 5)]
                    require(all(re.fullmatch(r"[0-9a-f]{4}[sapfq]", entry) for entry in entries))
                    sample["echo32_outcomes"] = entries
    return dict(sample, role=role, free=free, used=used, queues=queues, max_used=maximum, total=total,
                queued=c["queued_msgs"], children=c["total"])


def snapshots(lines, expected_elf=None):
    bracket_open = False
    parts = []
    digest = None
    mac_format = mac_extra = None
    rcp_format = echo_format = usb_format = router_format = outcome_format = None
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
            if parts or not re.fullmatch(r"app_elf_sha256=[0-9a-f]{64}", line.strip()) or digest not in (None, section):
                raise ValueError(f"inconsistent build identity at line {line_no}")
            if expected_elf is not None:
                if section != "app_elf_sha256=" + expected_elf:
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
            has_usb = "usb_transport" in sample
            if usb_format is not None and usb_format != has_usb:
                raise ValueError(f"mixed USB transport formats at line {line_no}")
            usb_format = has_usb
            if "unavailable" not in sample:
                has_mac = "mac" in sample
                if mac_format is not None and mac_format != has_mac:
                    raise ValueError(f"mixed MAC counter formats at line {line_no}")
                mac_format = has_mac
                # Unavailable readings say nothing about the image's MAC layout.
                if sample.get("mac") is not None:
                    extended = MAC_EXTRA[0] in sample["mac"]
                    if mac_extra is not None and mac_extra != extended:
                        raise ValueError(f"mixed MAC counter formats at line {line_no}")
                    mac_extra = extended
                has_rcp = "rcp" in sample
                if rcp_format is not None and rcp_format != has_rcp:
                    raise ValueError(f"mixed Spinel counter formats at line {line_no}")
                rcp_format = has_rcp
                has_echo = ("echo" in sample, "echo_history" in sample, "echo_times" in sample)
                if echo_format is not None and echo_format != has_echo:
                    raise ValueError(f"mixed echo counter formats at line {line_no}")
                echo_format = has_echo
                has_router_log = "router_log" in sample
                if router_format is not None and router_format != has_router_log:
                    raise ValueError(f"mixed router event formats at line {line_no}")
                router_format = has_router_log
                has_outcomes = "echo32_outcomes" in sample
                if outcome_format is not None and outcome_format != has_outcomes:
                    raise ValueError(f"mixed echo outcome formats at line {line_no}")
                outcome_format = has_outcomes
            yield sample
            parts = []
    if parts:
        raise ValueError("truncated final snapshot")
    if bracket_open:
        raise ValueError("missing build identity after last sample")


def interval_delta(previous, current, max_gap, group, keys):
    """Never infer zero errors from a gap, reset or incomplete counter row."""
    if previous["code"] != current["code"] or not 0 < current["t"] - previous["t"] <= max_gap:
        return None
    a, b = previous.get(group, {}), current.get(group, {})
    if any(k not in a or k not in b or a[k] > b[k] for k in keys):
        return None
    return {k: b[k] - a[k] for k in keys}


def ip_delta(previous, current, max_gap):
    return interval_delta(previous, current, max_gap, "counters", IP)


def mac_delta(previous, current, max_gap):
    """Return diagnostic host MAC changes only across one intact interval."""
    if (previous.get("mac") is None or current.get("mac") is None or
            previous["mac"].keys() != current["mac"].keys()):
        return None
    keys = MAC + MAC_EXTRA if MAC_EXTRA[0] in current["mac"] else MAC
    changes = interval_delta(previous, current, max_gap, "mac", keys)
    if changes is None or not changes["mac_acked"] <= changes["mac_ack_req"] <= changes["mac_tx"]:
        return None
    return changes


def summarize(lines, min_span, max_gap, max_heap_drop=None, expected_elf=None, require_ip_progress=False,
              max_largest_drop=None, *, mac_intervals=None, rcp_intervals=None, ip_intervals=None, echo_intervals=None,
              require_stable_topology=False, expected_echo_layout=None, expected_mac_extra=None,
              expected_router_events=None, expected_echo_outcomes=None):
    active_intervals = 0
    rcp_samples = rcp_observed = 0
    usb_samples = usb_observed = 0
    issues, roles, inactive = Counter(), Counter(), Counter()
    minima, peaks, queue_peaks, boots = {}, {}, {}, []
    previous = None
    profile = tagged = None
    count = largest_gap = longest_run = 0
    run_start = 0
    first_issue = {}

    def flag(reason):
        issues[reason] += 1
        first_issue.setdefault(reason, count)

    def observed_lines():
        # Ignore startup chatter before the first identity or health
        # record. A terminal fault may have no subsequent health sample,
        # so associate each banner with the most recent sample header.
        observed = False
        sample_index = 0
        for line in lines:
            text = line.lstrip()
            if text.startswith("health uptime_s="):
                sample_index += 1
                observed = True
            elif text.startswith("app_elf_sha256="):
                observed = True
            elif observed and BOOT_FAULT.match(text):
                issues["console_fault"] += 1
                first_issue.setdefault("console_fault", max(1, sample_index))
            yield line

    for s in snapshots(observed_lines(), expected_elf):
        if profile is not None and profile != s["task_profile"]:
            raise ValueError("mixed health task profiles")
        if tagged is not None and tagged != s["tagged"]:
            raise ValueError("mixed health snapshot formats")
        check_mac_sample(s, expected_mac_extra)
        tagged = s["tagged"]
        profile = s["task_profile"]
        count += 1
        heap = s["heap"]
        gap = 0
        if previous is not None:
            if ip_intervals is not None:
                ip_intervals.append(ip_delta(previous, s, max_gap))
            if echo_intervals is not None:
                echo_intervals.append(interval_delta(previous, s, max_gap, "echo", ECHO))
            changes = mac_delta(previous, s, max_gap)
            if mac_intervals is not None:
                mac_intervals.append(changes)
        if not previous or s["t"] < previous["t"] or s["code"] != previous["code"]:
            if previous:
                flag("boot_discontinuity")
            if s["reset"] not in ("poweron", "sw", "ext", "usb", "jtag"):
                flag("reset_needs_review")
            boot = dict(first_sample=count, reset=s["reset"], start_s=s["t"], samples=0,
                        heap_free_start=heap["free"], largest_start=heap["largest"],
                        sampled_s=0, gap_s=0, complete_ot_s=0,
                        worst_free_drop=0, worst_largest_drop=0,
                        worst_free_drop_sample=None, worst_largest_drop_sample=None,
                        counter_delta={k: 0 for k in IP + MLE}, mac_delta=None,
                        usb_start=s.get("usb_transport"), usb_delta=None,
                        rcp_start=s.get("rcp"), rcp_delta=None)
            last_rcp = None
            last_router = None
            last_max_used = None
            last_stack = {}
            boots.append(boot)
            run_start = s["t"]
            previous = None
        else:
            # A missing MAC interval invalidates only this diagnostic total.
            if boot["samples"] == 1 or changes is None:
                boot["mac_delta"] = changes
            elif boot["mac_delta"] is not None:
                boot["mac_delta"] = {k: boot["mac_delta"][k] + changes[k] for k in changes}
            gap = s["t"] - previous["t"]
            largest_gap = max(largest_gap, gap)
            if not gap:
                flag("duplicate_uptime")
            if gap > max_gap:
                flag("sampling_gap")
                run_start = s["t"]
                boot["gap_s"] += gap
            if 0 < gap <= max_gap:
                boot["sampled_s"] += gap
                # A missing middle observation invalidates both surrounding
                # intervals. Never infer resource coverage across a gap.
                if all(len(x["counters"]) == len(IP + MLE) and x["used"] is not None
                       for x in (previous, s)):
                    boot["complete_ot_s"] += gap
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

        # A combined stream spanning the soak/endurance handoff has
        # already checked each image separately. Still compare retained
        # slots across the gap, even without an explicit image layout.
        if expected_echo_layout is not None or "echo_history" in s:
            layout = expected_echo_layout or (True, "echo_times" in s)
            check_echo_sample(s, previous, layout)

        # A missed OT lock leaves any retained events verifiable at the next poll.
        check_router_events(s, last_router, expected_router_events)
        check_echo_outcomes(s, last_router, expected_echo_outcomes)
        if "router_log" in s:
            last_router = s

        # USB host counters are independent of the OT lock and can reveal
        # a complete disconnect/reopen between two apparently healthy polls.
        if "usb_transport" in s:
            usb_samples += 1
            usb = s["usb_transport"]
            for key, wanted in zip(USB_STATE, (1, 0, 0)):
                if usb[key] != wanted:
                    flag("usb_not_ready" if key == "usb_ready" else key)
            if previous:
                prior = previous["usb_transport"]
                for key in USB_COUNTERS:
                    if usb[key] > prior[key]:
                        flag(key + "_increased")
                if any(usb[key] < prior[key] for key in USB_COUNTERS):
                    flag("usb_counter_decrease")
                delta = interval_delta(previous, s, max_gap, "usb_transport", USB_COUNTERS)
                if delta is not None:
                    usb_observed += 1
                if boot["samples"] == 1 or delta is None:
                    boot["usb_delta"] = delta
                elif boot["usb_delta"] is not None:
                    for key in USB_COUNTERS:
                        boot["usb_delta"][key] += delta[key]

        # RCP restoration counts attempts. Check any growth since the last
        # reading, but only give interval credit for adjacent valid readings.
        radio = None
        if "rcp" in s:
            rcp_samples += 1
            if last_rcp is not None:
                diff = {key: s["rcp"][key] - last_rcp[key] for key in RCP}
                for key, change in diff.items():
                    if change > 0:
                        flag(key + "_increased")
                if min(diff.values()) < 0:
                    flag("rcp_counter_decrease")
                elif 0 < gap <= max_gap and "rcp" in previous:
                    radio = diff
                    rcp_observed += 1
            last_rcp = s["rcp"]
        if count > 1 and rcp_intervals is not None:
            rcp_intervals.append(radio)
        if boot["samples"] == 1 or radio is None:
            boot["rcp_delta"] = radio
        elif boot["rcp_delta"] is not None:
            boot["rcp_delta"] = {k: boot["rcp_delta"][k] + radio[k] for k in RCP}

        # Track declines even when the segment ends back at its baseline.
        # Do not connect peaks and troughs across a missing interval.
        if not 0 < gap <= max_gap:
            high = {k: heap[k] for k in ("free", "largest")}
        for key in high:
            high[key] = max(high[key], heap[key])
            drop = high[key] - heap[key]
            metric = "worst_" + key + "_drop"
            if drop > boot[metric]:
                boot[metric] = drop
                boot[metric + "_sample"] = count
            if key == "largest" and max_largest_drop is not None and drop > max_largest_drop:
                flag("largest_drop_exceeded")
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
            if require_stable_topology and key in TOPOLOGY and change > 0:
                flag(key + "_increased")
        for key in ("free", "min_free", "largest"):
            minima["heap_" + key] = min(minima.get("heap_" + key, heap[key]), heap[key])
        if heap["largest"] < 16384:
            flag("small_largest_block")
        for task, value in s["stack"].items():
            if value is None:
                inactive[task] += 1
                if task != "infra" or boot["samples"] > 1:
                    flag("missing_stack")
            else:
                key = "stack_" + task
                minima[key] = min(minima.get(key, value), value)
                if value < 512:
                    flag("low_stack")
                stack_key = None if task == "caller" and s["caller_task"] == "unknown" else (
                    ("caller", s["caller_task"]) if task == "caller" else task)
                if stack_key is not None:
                    if stack_key in last_stack and value > last_stack[stack_key]:
                        flag("stack_watermark_reset")
                    last_stack[stack_key] = value
        if "unavailable" in s:
            flag(s["unavailable"])
        else:
            if last_max_used is not None and s["max_used"] < last_max_used:
                flag("buffer_watermark_reset")
            if s["free"] and s["max_used"] == s["total"] and last_max_used != s["max_used"]:
                flag("buffer_limit_reached")
            last_max_used = s["max_used"]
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
    return dict(sample_uptime_checked=tagged, expected_elf=expected_elf, require_ip_progress=require_ip_progress,
                require_stable_topology=require_stable_topology,
                bidirectional_intervals=active_intervals, samples=count, task_profile=profile,
                usb_samples=usb_samples, usb_intervals_observed=usb_observed,
                rcp_samples=rcp_samples, rcp_intervals_observed=rcp_observed,
                required_span_s=min_span, allowed_gap_s=max_gap, largest_gap_s=largest_gap,
                longest_run_s=longest_run, first_issue_sample=first_issue,
                max_heap_drop=max_heap_drop, max_largest_drop=max_largest_drop, queue_buffer_peaks=queue_peaks,
                segments=boots, roles=roles, minima=minima, peaks=peaks, missing_stacks=inactive, issues=issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--min-span-s", type=int, default=48 * 3600, help="required continuous seconds (default 172800)")
    parser.add_argument("--max-gap-s", type=int, default=900, help="largest permitted interval (default 900)")
    parser.add_argument("--max-heap-drop", type=int, help="allowed drop in free bytes from segment start")
    parser.add_argument("--max-largest-drop", type=int,
                        help="allowed decline in largest free block from the continuous run peak (bytes)")
    parser.add_argument("--expected-elf", help="require matching lab status ELF hashes before and after samples")
    parser.add_argument("--require-sample-uptime", action="store_true",
                        help="reject legacy captures without a matching final sample_s field")
    parser.add_argument("--require-ip-progress", action="store_true",
                        help="require increasing IP TX and RX successes in each sampled interval")
    args = parser.parse_args()
    if args.expected_elf is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_elf):
        parser.error("expected ELF must be 64 lowercase hexadecimal characters")
    if args.min_span_s < 0 or args.max_gap_s <= 0:
        parser.error("span must be nonnegative and gap must be positive")
    if args.max_heap_drop is not None and args.max_heap_drop < 0:
        parser.error("heap drop must be nonnegative")
    if args.max_largest_drop is not None and args.max_largest_drop < 0:
        parser.error("largest block drop must be nonnegative")
    try:
        with args.log.open(encoding="utf-8", errors="replace") as lines:
            report = summarize(lines, args.min_span_s, args.max_gap_s, args.max_heap_drop,
                               args.expected_elf, args.require_ip_progress, args.max_largest_drop)
        if args.require_sample_uptime and not report["sample_uptime_checked"]:
            parser.error("missing sample uptime markers")
    except OSError:
        parser.error("cannot read health log")
    except ValueError as error:
        parser.error(str(error))
    json.dump(report, sys.stdout, sort_keys=True, indent=2)
    print()
    return int(bool(report["issues"]))


if __name__ == "__main__":
    sys.exit(main())
