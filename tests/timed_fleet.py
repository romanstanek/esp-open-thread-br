"""Offline synthetic 48-hour and seven-day traffic replay with current echo histories."""
import argparse
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import re
from runpy import run_path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from endurance import echo_outcome_layout, snapshots, summarize
from fleet_endurance import HOST_LINKS, PROFILES, build_directory, extended_mac, fleet, router_history
from handoff_peers import qualified_candidate
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_boot import field, inspect
from frag_timeouts import capable
from soak_capture import FragmentSampler, QueueSampler, terminal_poll_ns
from soak_echo import analyze
from soak_fixtures import mesh
from soak_report import MODES, report
from soak_fragments import fragment_intervals, handoff_count
from soak_queue import queue_handoff_count

# Cross the alarm wrap in the second interval, independently on each board.
START = (1 << 32) // 1000 - 430
LOSS = 14
QUEUE_MARKERS = (b"\0echoqueue\0", b"\0echo_queue total=%lu entries=%s\n\0")


def histories(n, board, start, *, late=False, missing=None, reverse_request_lost=False, gap_s=0):
    count = n * 10 if board in ("mp10", "p4") else 0

    def ring(reply):
        # P4 sends the request. Losing it suppresses both callbacks.
        # A lost reply leaves the MP10 request callback intact.
        skip = count > LOSS and ((reply and board == "p4" and missing is not None)
                                 or (not reply and board == "mp10" and missing == "request"))
        if reverse_request_lost and count > LOSS:
            skip |= (reply and board == "mp10") or (not reply and board == "p4")
        ids = [i for i in range(max(0, count - 17), count) if not skip or i != LOSS][-16:]
        seq = "".join(f"{i:04x}" for i in ids) or "-"
        # MP10 sends first, then P4. One delayed P4 reply crosses the CLI deadline.
        offset = 8200 if (board == "mp10") == reply else 9600

        def stamp(i):
            lag = 1200 if late and reply and board == "p4" and i == LOSS else 0
            idle = gap_s if i >= MODES["soak"][0] // 30 else 0
            return ((start + idle)*1000 + 30000*i + offset + 16*reply + lag) % (1 << 32)
        ticks = "".join(f"{stamp(i):08x}" for i in ids) or "-"
        return count - int(skip), seq, ticks

    req, req_seq, req_ms = ring(False)
    rep, rep_seq, rep_ms = ring(True)
    return (f" echo32_req={req} echo32_reply={rep} req_seq={req_seq} reply_seq={rep_seq}"
            f" req_ms={req_ms} reply_ms={rep_ms}")


def counters(n, extended, expired=0):
    return (f" mac_tx={100*n} mac_rx={100*n} mac_ack_req={90*n} mac_acked={90*n-expired}"
            f" mac_direct_exp={expired} mac_indirect_exp=0 mac_cca=0 mac_abort=0 mac_busy=0"
            " mac_dup=0 mac_fcs=0" + (" mac_unknown=0 mac_sec=0" if extended else ""))


def check_outcomes(root, builds, outcomes):
    """Exercise the retained layout separately from the fixed soak workload."""
    logs = {board: root / (board + ".log") for board in PROFILES}
    for board, path in logs.items():
        if not outcomes[board]:
            continue
        original = path.read_text()
        # Strip only the outcome pair. Keep timestamps and router events intact.
        stripped, n = re.subn(r" echo32_attempts=\S+ echo32_outcomes=\S+", "", original)
        assert n == 577
        path.write_text(stripped)
        try:
            fleet(logs, builds, btmf=True)
        except ValueError as error:
            assert str(error) == f"{board}: echo outcomes disagree with image", error
        else:
            raise AssertionError(f"{board}: accepted stripped reply outcomes")
        path.write_text(original)

    # S3 and Waveshare normally have no local mesh requests. Give each
    # capable spare one request in its first interval and retain it through
    # the remaining polls. No extra probe is credited to the soak.
    saved = {}
    for board in ("s3", "waveshare"):
        if not outcomes[board]:
            continue
        path = logs[board]
        saved[path] = path.read_text()
        start = START + list(PROFILES).index(board) + 1
        tick = (start * 1000 + 8000) % (1 << 32)
        seq = "fffe" if board == "s3" else "ffff"
        empty = histories(0, board, start) + " router_events=0 router_log=- echo32_attempts=0 echo32_outcomes=-"
        active = (f" echo32_req=1 echo32_reply=0 req_seq={seq} reply_seq=- req_ms={tick:08x} reply_ms=-"
                  f" router_events=0 router_log=- echo32_attempts=1 echo32_outcomes={seq}q")
        head, marker, tail = saved[path].partition(empty)
        assert marker and tail.count(empty) == 576
        path.write_text(head + marker + tail.replace(empty, active))
    if saved:
        assert fleet(logs, builds, btmf=True)["health_checks_passed"]
        for path, original in saved.items():
            path.write_text(original)


def check_idle_gap(lines, image, board):
    """Split four sampled polls around timer wrap and vary only the retained rings."""
    starts = [i for i, line in enumerate(lines) if line.startswith("app_elf_sha256=")]
    assert len(starts) == 2 * 577
    starts = starts[::2]  # Each health sample is bracketed by two status replies.
    queue = board in ('mp10', 'p4')

    def stage(start, histories):
        part = []
        for index, total in enumerate(histories, start):
            for line in lines[starts[index]:starts[index+1]]:
                if line.startswith("frag_timeouts "):
                    entries = ("rfffcf2c0beef0000abcd0070", "p00000014beef0001abce0070")
                    line = f"frag_timeouts total={total} entries={''.join(entries[:total]) or '-'}"
                if line.startswith("echo_queue "):
                    entries = ("beeffffcf2c0w", "beef00000014q")
                    line = f"echo_queue total={total} entries={''.join(entries[:total]) or '-'}"
                part.append(line)
        rows = list(snapshots(part, expected_elf=sha256(image).hexdigest()))
        fragments, events = [], []
        fragment_intervals(part, rows, image, 330, history=fragments, queue_history=events)
        return fragments, events

    left = stage(0, (0, 1))
    right = stage(2, (2, 2))
    reset = stage(2, (0, 0))
    for index, count in enumerate((handoff_count, queue_handoff_count)):
        if index and not queue:
            assert count(left[index], right[index], 330) is None
            continue
        assert count(left[index], right[index], 330) == 1
        try:
            count(left[index], reset[index], 330)
        except ValueError as error:
            assert "total decreased" in str(error), error
        else:
            raise AssertionError("idle counter reset survived timer wrap")


def check_fragments(root, builds):
    """Replay two distinct first-echo failures with all four console histories."""
    images = {b: (builds / build_directory(b, True) / "open_br_ping.elf").read_bytes() for b in PROFILES}
    if not any(capable(img) for img in images.values()):
        return  # Retained fleet from before the reassembly observer.
    assert all(capable(img) for img in images.values())
    logs = {b: root / (b + ".log") for b in PROFILES}
    timeline, wired = root / "timeline.jsonl", root / "wired.txt"
    saved = {path: path.read_text() for path in (*logs.values(), timeline, wired)}
    try:
        events = list(map(json.loads, saved[timeline].splitlines()))
        assert events[-3]["probes"] == 5759 and events[-3]["results"]["w1232"]
        events[-3]["results"]["w1232"] = False
        events[-1]["probe_anomalies"] = 1
        timeline.write_text("".join(json.dumps(row) + "\n" for row in events))
        prefix, tail = saved[wired].rsplit("PING6(", 1)
        pair = tail.splitlines(keepends=True)
        assert pair[0].startswith("1280=") and "icmp_seq=1" in pair[2]
        pair[1] = pair[2].split()[0] + " Request timeout for seq 0\n"
        pair[2] = pair[2].replace(".005759 ", ".037759 ")
        pair[5] = pair[5].replace("2 packets received, 0.0%", "1 packets received, 50.0%")
        pair[6] = pair[6].replace("30.000/31.000/32.000/1.000", "32.000/32.000/32.000/nan")
        wired.write_text(prefix + "PING6(" + "".join(pair))
        for receiver, kind in (("waveshare", "r"), ("mp10", "p")):
            for board, path in logs.items():
                image = images[board]
                queue = QueueSampler(board, image)
                fragments = FragmentSampler(board, image)
                expected_reads = ["lab health", "lab fragtimeouts"]
                if board in ("mp10", "p4"):
                    expected_reads.insert(1, "lab echoqueue")
                lines, count = [], 0
                for line in saved[path].splitlines():
                    if line.startswith("app_elf_sha256="):
                        opening = line
                    if board == "mp10":
                        line = line.replace(" replies=23040 denied=", " replies=23039 denied=")
                    if line.startswith("health uptime_s="):
                        begin = len(lines)
                    lines.append(line)
                    if not line.startswith("ot_counters "):
                        continue
                    frag = "frag_timeouts total=0 entries=-"
                    if board == receiver and count == 576:
                        lines[-1] = line.replace("ip_rx_err=0", "ip_rx_err=1")
                        now = int(line.partition(" sample_s=")[2])
                        stamp = ((now - 24) * 1000) % (1 << 32)
                        frag = f"frag_timeouts total=1 entries={kind}{stamp:08x}beef0000abcd0070"

                    reads = []

                    def read(command, timeout):
                        reads.append(command)
                        return {"lab health": "\n".join(lines[begin:]), "lab echoqueue": "echo_queue total=0 entries=-",
                                "lab fragtimeouts": frag}[command]

                    health = queue.poll(opening, read)
                    lines[begin:] = fragments.collect(health, read).splitlines()
                    assert not queue.error and not fragments.error
                    assert reads == expected_reads, (board, count, reads)
                    count += 1
                assert count == 577
                if kind == "r":
                    check_idle_gap(lines, image, board)
                assert sum(line.startswith("frag_timeouts ") for line in lines) == count
                expected = count if board in ("mp10", "p4") else 0
                assert sum(line.startswith("echo_queue ") for line in lines) == expected
                path.write_text("\n".join(lines) + "\n")
            result = report(root, builds, "soak", btmf=True, closed_loss=True, diagnose_wired=True)
            assert result["diagnostic_only"] and not result["passed"] and result["health_issues"] == [receiver]
            assert result["frag_intervals_observed"] == dict.fromkeys(PROFILES, 576)
            loss, = result["probes"]["wired_losses"]
            assert loss["round"] == 5759 and loss["board"] == "waveshare"
            for board, counts in loss["interval_frag_timeouts"].items():
                assert counts == dict(request=int(board == receiver and kind == "r"),
                                      reply=int(board == receiver and kind == "p"))
            assert "beef0000abcd" not in json.dumps(result)
        print("PASS  synthetic 48-hour request and reply timeouts across 577 polls per board")
    finally:
        for path, original in saved.items():
            path.write_text(original)


def replay(root, builds, images):
    fixture = run_path(str(HERE / "soak_shortfall.py"))
    spinel = " rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
    extended = {}
    routers = {}
    outcomes = {}
    queues = {}

    def attempts(board, n, missing=None, reverse=False, status="q"):
        if not outcomes[board]:
            return ""
        count = n * 10 if board in ("mp10", "p4") else 0
        skip = count > LOSS and status == "q" and ((board == "mp10" and missing == "request")
                                                   or (board == "p4" and reverse))
        ids = [j for j in range(max(0, count - 17), count) if not skip or j != LOSS][-16:]
        log = "".join(f"{j:04x}" + (status if j == LOSS else "q")
                      for j in ids) or "-"
        return f" echo32_attempts={count - int(skip)} echo32_outcomes={log}"

    def changes(board, n, start):
        if not routers[board]:
            return ""
        if board != "p4" or n < 2:
            return " router_events=0 router_log=-"
        peer = list(HOST_LINKS).index("mp10") + 1
        tick = (start*1000 + 30000*LOSS + 9600) % (1 << 32)
        return f" router_events=2 router_log=-{peer:02x}{tick-1000:08x}+{peer:02x}{tick+43:08x}"

    def stage(folder, mode, *, initial=0, gap_s=0, delay=0):
        span, interval = MODES[mode]
        final = initial + span // interval
        # Allow two fixed 1.3 s console waits after the last wired reply.
        fixture["fixture"](folder, folder, mode=mode, initial=initial, offset=initial * interval + gap_s,
                           delay=delay, probe_lag=11)
        for number, board in enumerate(PROFILES, 1):
            image = builds / build_directory(board, True) / "open_br_ping.elf"
            data = image.read_bytes()
            extended[board] = extended_mac(data)
            routers[board] = router_history(data)
            outcomes[board] = echo_outcome_layout(data)
            queues[board] = all(marker in data for marker in QUEUE_MARKERS)
            path = folder / (board + ".log")
            start = START + number
            lines = []
            n = initial
            for line in path.read_text().splitlines():
                t = start + n * 300 + 4 + gap_s + (delay if n == final else 0)
                if line.startswith("app_elf_sha256="):
                    line = "app_elf_sha256=" + images[board]
                elif line.startswith("thread_router "):
                    line += f"\n{field(board)}={number:016x}"
                elif line.startswith("health uptime_s="):
                    clock = f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m{t%60:02}s"
                    line = f"health uptime_s={t} uptime={clock} reset=poweron reset_code=1"
                elif line.startswith("heap_internal ") and board == "p4":
                    line += (" usb_ready=1 usb_fault=0 usb_halted=0 usb_disconnects=0 usb_errors=0 usb_overflows=0"
                             " usb_tx_failures=0 usb_attempts=0 usb_reopens=0 usb_restore_requests=0")
                elif line.startswith("ot_counters "):
                    line = re.sub(r"ip_(tx|rx)_ok=\d+", lambda m: f"ip_{m[1]}_ok={n*80}", line)
                    mac = counters(n, True) if extended[board] else " mac_counters=unavailable"
                    line = (line.partition(" sample_s=")[0] + mac + spinel + histories(n, board, start, gap_s=gap_s)
                            + changes(board, n, start) + attempts(board, n) + f" sample_s={t}")
                    n += 1
                lines.append(line)
            assert n == final + 1
            path.write_text("\n".join(lines) + "\n")

    stage(root, "soak")
    timeline = root / "timeline.jsonl"
    events = list(map(json.loads, timeline.read_text().splitlines()))
    clean = report(root, builds, "soak", btmf=True)
    assert clean["passed"] and clean["rcp_coverage_complete"] and clean["p4_usb_intervals_observed"] == 576
    assert clean["echo32_intervals_observed"] == dict.fromkeys(PROFILES, 576)
    assert clean["mac_intervals_observed"] == {k: 576 if v else 0 for k, v in extended.items()}
    assert clean["probes"]["mesh_replies"] == 11520 and clean["probes"]["wired_replies"] == 23040
    # Carry the same boot, counters, and echo rings across a quiet handoff.
    soak, week = root / "soak", root / "week"
    soak.mkdir()
    week.mkdir()
    # Opening and final polls both take four seconds. The terminal read
    # starts twelve seconds beyond the first completion plus the span.
    second = 1_000_000_000
    for folder, mode, initial, gap in ((soak, "soak", 0, 0), (week, "endurance", 576, 60)):
        span, interval = MODES[mode]
        begin = terminal_poll_ns(mode, start_ns=0, first_complete_ns=4 * second,
                                 previous_start_ns=(span - interval) * second,
                                 now_ns=span * second, read_budget_ns=4 * second)
        assert begin == (span + 16) * second
        stage(folder, mode, initial=initial, gap_s=gap, delay=begin // second - span)
    pair = inspect(soak, builds, "soak", followup=week, btmf=True)
    assert pair["passed"] and all(pair["boot_id_coverage"].values())
    assert pair["mesh_sequences_continuous"] and pair["unobserved_gap_s"] == 44
    for mode, periods in (("soak", 576), ("endurance", 2016)):
        result = pair[mode]
        assert result["rcp_coverage_complete"] and result["p4_usb_intervals_observed"] == periods
        assert result["echo32_intervals_observed"] == dict.fromkeys(PROFILES, periods)
        assert result["probes"]["mesh_replies"] == periods * 20
        assert result["probes"]["wired_replies"] == periods * 40
    print("PASS  synthetic four-board 48-hour and seven-day pair, 44 s gap, 51840 mesh and 103680 wired replies")
    check_fragments(root, builds)
    check_outcomes(root, builds, outcomes)

    path = root / "p4.log"
    original = path.read_text()
    start = START + list(PROFILES).index("p4") + 1
    sample = histories(3, "p4", start)
    legacy = re.sub(r" echo32_attempts=\S+ echo32_outcomes=\S+", "", original)
    broken = re.sub(r" req_ms=\S+ reply_ms=\S+( router_events=\S+ router_log=\S+)?", "", legacy)
    # ID 14 is retained from the previous poll. Alter exactly one tick.
    tick = sample.split("req_ms=")[1][:8]
    altered = original.replace(sample, sample.replace(tick, f"{int(tick, 16) + 1:08x}", 1))
    # Replay a file handoff. Each leg alone has a consistent history,
    # but its first poll must preserve entries retained across the gap.
    def boundary(text):
        lines = text.splitlines(keepends=True)
        opening = [i for i, line in enumerate(lines) if line.startswith("app_elf_sha256=")]
        cut = opening[6]  # Two status headers per poll, through sample 2.
        left, right = lines[:cut], lines[cut:]
        for leg in (left, right):
            assert not summarize(leg, 1, 330)["issues"]
        return summarize(chain(left, right), 1, 330)

    assert not boundary(original)["issues"]
    try:
        boundary(altered)
    except ValueError as error:
        assert "echo timestamps changed" in str(error)
    else:
        raise AssertionError("accepted altered tick across the stream boundary")
    for bad, reason in ((broken, "echo history disagrees"), (altered, "echo timestamps changed")):
        assert bad != original
        path.write_text(bad)
        try:
            report(root, builds, "soak", btmf=True)
        except ValueError as error:
            assert reason in str(error), error
            continue
        raise AssertionError("accepted missing or inconsistent ticks")

    if routers["p4"]:
        path.write_text(re.sub(r" router_events=\S+ router_log=\S+", "", legacy))
        try:
            report(root, builds, "soak", btmf=True)
        except ValueError as error:
            assert "router events disagree with image" in str(error), error
        else:
            raise AssertionError("accepted stripped router history")

    # Modify every snapshot retaining the delayed echo, without changing totals.
    late = original
    for n in range(1, 578):
        if not n*10 - 16 <= LOSS < n*10:
            continue
        late = late.replace(histories(n, "p4", start), histories(n, "p4", start, late=True))
    assert late != original
    if extended["p4"]:
        # The interval contains ten probes. An error elsewhere in it
        # must not erase a positive callback match for the late reply.
        key = " mac_unknown=0 mac_sec=0"
        parts = late.split(key, LOSS // 10 + 2)
        parts[-1] = parts[-1].replace(key, " mac_unknown=1 mac_sec=2")
        late = key.join(parts[:-1]) + " mac_unknown=1 mac_sec=2" + parts[-1]
    path.write_text(late)
    probe, = [e for e in events if e.get("probes") == LOSS]
    probe["results"]["p"] = False
    events[-1]["probe_anomalies"] = 1
    timeline.write_text("".join(json.dumps(e) + "\n" for e in events))
    radio = root / "mesh.txt"
    timeout = ("ot ping fd33::2 32 1 1 64 1\n1 packets transmitted, 0 packets received. "
               "Packet loss = 100.0%.\nDone\nopen-br> ")
    radio.write_text(radio.read_text().replace(mesh("fd33::2", LOSS), timeout))
    try:
        report(root, builds, "soak", btmf=True)
    except ValueError as error:
        assert "unsuccessful probe" in str(error), error
    else:
        raise AssertionError("timeout credited as a successful soak")
    event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
    assert event["direction"] == "p4_to_mp10" and event["timing"]["return_excess_ms"] == 1200
    assert event["retry_pattern"] is None
    assert event["callback_gap"] is None
    assert event["no_direct_expirations"] is (True if extended["mp10"] and extended["p4"] else None)
    assert event["peer_router_events"]["mp10"] == ([] if routers["mp10"] else None)
    expected = [dict(change="removed", offset_ms=124600), dict(change="added", offset_ms=125643)]
    assert event["peer_router_events"]["p4"] == (expected if routers["p4"] else None)
    assert event["direct_expirations"] == {k: 0 if extended[k] else None for k in ("mp10", "p4")}
    if extended["p4"]:
        result = report(root, builds, "soak", btmf=True, progress=True, diagnose_loss=True)
        loss, = result["probes"]["mesh_losses"]
        mac = loss["interval_mac"]["p4"]
        assert mac["mac_unknown"] == 1 and mac["mac_sec"] == 2
    # Rebuild both rings from the clean stream for each loss, including
    # the retained slots and cumulative totals long after the loss.
    clean_logs = {"p4": original, "mp10": (root / "mp10.log").read_text()}

    def rebuild(missing, transmitter, *, reverse_request_lost=False, status="q", reverse_status="q",
                late_reply=False):
        for board, text in clean_logs.items():
            start = START + list(PROFILES).index(board) + 1
            lines = text.splitlines()
            n = 0
            for i, line in enumerate(lines):
                if line.startswith("ot_counters "):
                    expired = int(board == transmitter and n*10 > LOSS)
                    mac = counters(n, extended[board], expired)
                    lines[i] = (line.partition(" mac_")[0] + mac + spinel
                                + histories(n, board, start, missing=missing, late=late_reply,
                                            reverse_request_lost=reverse_request_lost)
                                + changes(board, n, start)
                                + attempts(board, n, missing, reverse_request_lost,
                                           reverse_status if board == "p4" else status)
                                + " sample_s=" + line.partition(" sample_s=")[2])
                    n += 1
            (root / (board + ".log")).write_text("\n".join(lines) + "\n")

    if all(queues[board] for board in clean_logs):
        def queued(stages, *, late=False, expired=False, lead=0, wrong_seq=False, status="s",
                   delay_ms=1200, missing_report=False):
            rebuild(None if late else "reply", "mp10" if expired else None, status=status, late_reply=late)
            for board in clean_logs:
                path = root / (board + ".log")
                image = builds / build_directory(board, True) / "open_br_ping.elf"
                sampler = QueueSampler(board, image.read_bytes())
                start = START + list(PROFILES).index(board) + 1
                offset = 9600 if board == "mp10" else 8200
                # Keep FIFO order when injecting a submit beyond the next
                # round. Let OT answer that intervening request directly.
                direct = LOSS + 1 if board == "mp10" and delay_ms > 30000 else None
                entries, lines = [], []
                n = 0
                for line in path.read_text().splitlines():
                    if line.startswith("app_elf_sha256="):
                        opening = line
                    if line.startswith("health uptime_s="):
                        header = len(lines)
                    if not line.startswith("ot_counters "):
                        lines.append(line)
                        continue
                    # Both non-locator endpoints answer through the host stack.
                    # Preserve the actual OT outcome in every retained loss slot.
                    ids = range(max(0, n*10 - 16), n*10)
                    log = "".join(f"{i:04x}" + (status if board == "mp10" and i == LOSS
                                                else "q" if i == direct else "s")
                                  for i in ids) or "-"
                    lines.append(re.sub(r" echo32_outcomes=\S+", " echo32_outcomes=" + log, line))
                    for i in range(max(0, (n-1)*10), n*10):
                        if i == direct:
                            continue
                        target = board == "mp10" and i == LOSS
                        tick = start*1000 + 30000*i + offset + (lead if target else 0)
                        seq = 0xfffe if target and wrong_seq else i
                        for j, stage in enumerate(stages if target else "eq"):
                            stamp = (tick + j*(delay_ms if target and late else 3)) % (1 << 32)
                            entries.append(f"{seq:04x}{stamp:08x}{stage}")
                    report_line = f"echo_queue total={len(entries)} entries={''.join(entries[-32:]) or '-'}"
                    missing = missing_report and board == "mp10" and n == LOSS // 10 + 1

                    def read(command, timeout):
                        if command == "lab health":
                            return health
                        assert command == "lab echoqueue" and timeout > 0
                        return "" if missing else report_line

                    health = "\n".join(lines[header:])
                    collected = sampler.poll(opening, read)
                    if missing:
                        assert sampler.error and collected == health
                    else:
                        assert not sampler.error and collected == health + "\n" + report_line
                    lines[header:] = [collected]
                    n += 1
                assert n == 577
                path.write_text("\n".join(lines) + "\n")
            event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
            assert event["target_iid"] == "non_locator" and event["request"] == "current"
            assert event["reply"] == ("current" if late else "not_observed")
            assert event["direct_expirations"]["mp10"] == int(expired)
            return event

        try:
            queued("wq", late=True, missing_report=True)
        except ValueError as error:
            assert "echo_queue" in str(error), error
        else:
            raise AssertionError("accepted a missing console queue report")
        event = queued("wq", late=True)
        assert event["host_queue"] == dict(stages="wq", submission_ms=1200), event
        assert event["reply_submission"] == "skipped" and event["timing"]["return_excess_ms"] == 1200
        assert event["retry_pattern"] is None
        event = queued("wq", late=True, delay_ms=45000)
        assert event["timing"]["return_excess_ms"] == 1200 and event["host_queue"] is None, event
        event = queued("f", expired=True)
        assert event["host_queue"] == dict(stages="f", submission_ms=None), event
        assert event["callback_gap"] == "reply" and event["retry_pattern"] is None
        event = queued("eq", expired=True)
        assert event["host_queue"] == dict(stages="eq", submission_ms=3), event
        assert event["callback_gap"] == "reply" and event["retry_pattern"] == "reply"
        # An unrelated expiration cannot rescue contradictory or ambiguous evidence.
        for stages, options in (("eqeq", {}), ("eq", dict(wrong_seq=True)),
                                ("eq", dict(lead=-1)), ("eq", dict(status="q"))):
            event = queued(stages, expired=True, **options)
            assert event["host_queue"] is None and event["retry_pattern"] is None, event

    for missing, transmitter in (("request", "p4"), ("reply", "mp10")):
        rebuild(missing, transmitter)
        event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
        assert event["round"] == LOSS and event["direction"] == "p4_to_mp10"
        assert event["request"] == ("not_observed" if missing == "request" else "current")
        assert event["reply"] == "not_observed" and event["timing"] is None
        assert event["direct_expirations"] == {k: int(k == transmitter) for k in clean_logs}
        assert event["reply_submission"] == (("absent" if missing == "request" else "queued")
                                             if outcomes["mp10"] else "unknown")
        assert event["callback_gap"] == missing
        assert event["no_direct_expirations"] is False
        assert event["retry_pattern"] == missing

    if outcomes["mp10"]:
        # A late host response can still reach P4 when OT skipped its own reply.
        rebuild(None, None, status="s", late_reply=True)
        event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
        assert event["reply_submission"] == "skipped" and event["reply"] == "current"
        assert event["timing"]["return_excess_ms"] == 1200
        assert event["callback_gap"] is None and event["retry_pattern"] is None
        for status, label in (("a", "allocation_failed"), ("s", "skipped"),
                              ("p", "preparation_failed"), ("f", "submission_failed")):
            rebuild("request" if status in "pf" else "reply", None, status=status)
            event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
            assert event["reply_submission"] == label, event
            assert event["retry_pattern"] is None and event["no_direct_expirations"] is True
            transmitter = "p4" if status in "pf" else "mp10"
            rebuild("request" if status in "pf" else "reply", transmitter, status=status)
            event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
            assert event["reply_submission"] == label
            assert event["direct_expirations"][transmitter] == 1
            assert event["retry_pattern"] == ("reply" if status == "s" else None)

    # The same isolated reply gap is visible without any direct expiration.
    rebuild("reply", None)
    event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
    assert event["callback_gap"] == "reply" and event["retry_pattern"] is None
    assert event["no_direct_expirations"] is True

    # Replace the preceding request while preserving totals and sequence 14.
    # Sequence 13 has fallen out of the ring by the next poll.
    mp = root / "mp10.log"
    changed, n = re.subn(r"( req_seq=\S*)000d000e000f", r"\g<1>002a000e000f", mp.read_text())
    assert n == 1
    mp.write_text(changed)
    event, = analyze(root, builds, "soak", btmf=True)["timeouts"]
    assert event["request"] == "current" and event["reply"] == "not_observed"
    assert event["callback_gap"] is None and event["retry_pattern"] is None
    assert event["no_direct_expirations"] is True

    # Both directions use sequence 14. P4 observes neither the request
    # nor the reply from MP10. One expiration could fit either gap.
    probe["results"]["m"] = False
    timeline.write_text("".join(json.dumps(e) + "\n" for e in events))
    radio.write_text(radio.read_text().replace(mesh("fd33::1", LOSS), timeout.replace("fd33::2", "fd33::1")))
    rebuild("reply", "mp10", reverse_request_lost=True)
    losses = analyze(root, builds, "soak", btmf=True)["timeouts"]
    assert len(losses) == 2
    requests = {e["direction"]: e["request"] for e in losses}
    assert requests == {"mp10_to_p4": "not_observed", "p4_to_mp10": "current"}
    for loss in losses:
        assert loss["round"] == LOSS and loss["sequence_inferred"]
        assert loss["reply"] == "not_observed" and loss["timing"] is None
        assert loss["direct_expirations"] == {"mp10": 1, "p4": 0}
        assert loss["retry_pattern"] is None
        assert loss["callback_gap"] is None and loss["no_direct_expirations"] is False
    expected = {"mp10_to_p4": "absent" if outcomes["p4"] else "unknown",
                "p4_to_mp10": "queued" if outcomes["mp10"] else "unknown"}
    assert {e["direction"]: e["reply_submission"] for e in losses} == expected
    if outcomes["p4"]:
        # The two directions reuse sequence 14. A local P4 failure must
        # change only the MP10-originated diagnosis, even with no callback.
        rebuild("reply", "mp10", reverse_request_lost=True, reverse_status="f")
        losses = analyze(root, builds, "soak", btmf=True)["timeouts"]
        expected["mp10_to_p4"] = "submission_failed"
        assert {e["direction"]: e["reply_submission"] for e in losses} == expected
    # Both clocks wrap inside the three-probe bracket.
    for board in ("p4", "mp10"):
        start = START + list(PROFILES).index(board) + 1
        assert start*1000 + 30000*(LOSS - 1) + 9600 < 2**32 < start*1000 + 30000*(LOSS + 1)
    print("PASS  synthetic 48-hour fleet, alarm wrap, altered tick rejection, delayed and missing echoes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--fleet", type=Path)
    source.add_argument("--local-builds", action="store_true",
                        help="verify and replay this checkout's incremental BTMF images without qualifying them")
    parser.add_argument("--report-sha256")
    args = parser.parse_args()
    if (args.fleet is None) != (args.report_sha256 is None):
        parser.error("--fleet and --report-sha256 must be supplied together")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if args.fleet:
            builds = args.fleet.resolve()
            images = qualified_candidate(builds, args.report_sha256)["app_elf_sha256"]
        elif args.local_builds:
            from btmf_fleet import check_p4_stage, verify_fleet
            builds = HERE.parent
            check_p4_stage(builds)
            images = verify_fleet(builds)
            for board in PROFILES:
                folder = builds / build_directory(board, True)
                for name in ("open_br_ping.elf", "open_br_ping.bin"):
                    if not echo_outcome_layout((folder / name).read_bytes()):
                        raise ValueError(f"{board} missing echo outcomes in {name}")
        else:
            builds = root
            images = {}
            for board in PROFILES:
                folder = builds / build_directory(board, True)
                folder.mkdir()
                marker = P4_BOOT_FORMAT if board == "p4" else UART_BOOT_FORMAT
                data = board.encode() + marker + b"req_seq\0reply_seq\0req_ms\0reply_ms\0"
                data += b" mac_unknown=%lu mac_sec=%lu"
                data += b" router_events=%lu router_log= echo32_attempts=%lu echo32_outcomes="
                data += b"".join(QUEUE_MARKERS)
                data += b"\0fragtimeouts\0frag_timeouts total=%lu entries=%s\n\0"
                (folder / "open_br_ping.elf").write_bytes(data)
                images[board] = sha256(data).hexdigest()
        replay(root, builds, images)
