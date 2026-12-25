"""Compare CLI mesh timeouts with bounded local receive histories. Offline only."""
import argparse
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path

from endurance import (ECHO, ECHO_DEPTH, ECHO_TIMES, HISTORY, ROUTER_DEPTH, echo_marker, echo_outcome_layout,
                       interval_delta, snapshots)
from fleet_endurance import build_directory
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_boot import boot_identity
from soak_probes import mesh_echo
from soak_queue import queue_intervals
from soak_report import MODES, report, require

DIRECTIONS = {"m": ("mp10", "p4"), "p": ("p4", "mp10")}
SUBMISSION = {"s": "skipped", "a": "allocation_failed", "p": "preparation_failed",
              "f": "submission_failed", "q": "queued"}


def sequences(raw, rounds, missed, *, target_kinds=None):
    """Infer a lost sequence only when successful replies bracket the gap."""
    previous = dict.fromkeys(DIRECTIONS)
    pending = {key: {} for key in DIRECTIONS}
    confirmed = {}
    with TextIOWrapper(BytesIO(raw), encoding="ascii") as stream:
        for i in range(rounds):
            for key in DIRECTIONS:
                lost = (i, key) in missed
                target, seq, _ = mesh_echo(stream, previous[key], lost=lost)
                if target_kinds is not None:
                    # Match OpenThread InterfaceIdentifier::IsLocator without
                    # exposing the target address in the diagnostic report.
                    kind = "locator" if target.packed[8:14] == bytes.fromhex("000000fffe00") else "non_locator"
                    require(target_kinds.setdefault(key, kind) == kind, "changed mesh target kind")
                previous[key] = seq
                if lost:
                    if seq is not None:
                        pending[key][i, key] = seq
                else:
                    confirmed.update(pending[key])
                    pending[key].clear()
    return confirmed


def poll_ticks(ticks, start_s, end_s):
    # The ESP alarm and uptime share esp_timer. Allow a second for uptime
    # truncation and another for snapshot collection (500 ms OT lock wait).
    offsets = [(tick - start_s * 1000) % (1 << 32) for tick in ticks]
    return offsets == sorted(offsets) and all(t < (end_s - start_s + 2) * 1000 for t in offsets)


def observations(rows, key, index, seq, max_gap, *, trace=None):
    if seq is None:
        return "unanchored"
    if "echo_history" not in rows[index]:
        return "unavailable"
    counter = "echo32_req" if key == "req_seq" else "echo32_reply"
    hits = []
    clock = key.replace("_seq", "_ms")
    valid = True
    if trace is not None:
        initial = rows[index]
        # The preceding success may be in the opening snapshot. Ignore
        # older, unrelated entries when checking its possible clock range.
        for number, tick in zip(initial["echo_history"][key], initial["echo_times"][clock]):
            if number == (seq - 1) % 65536:
                valid &= poll_ticks([tick], max(0, initial["t"] - max_gap), initial["t"])
            trace.append((number, tick))
    for offset in (0, 1):
        i = index + offset
        if i + 1 == len(rows):
            return "current_pending" if hits else "pending"
        before, after = rows[i:i+2]
        changes = interval_delta(before, after, max_gap, "echo", ECHO)
        if changes is None or "echo_history" not in after:
            return "discontinuous"
        n = changes[counter]
        if n > ECHO_DEPTH:
            return "overwritten"
        old, new = before["echo_history"][key], after["echo_history"][key]
        retained = len(new) - n
        require(retained >= 0 and (not retained or old[-retained:] == new[:retained]),
                "inconsistent retained echo history")
        if trace is not None:
            left, right = before["echo_times"][clock], after["echo_times"][clock]
            require(not retained or left[-retained:] == right[:retained], "inconsistent retained echo times")
            valid &= poll_ticks(right[retained:], before["t"], after["t"])
            trace.extend(zip(new[retained:], right[retained:]))
        hits.extend([offset] * new[retained:].count(seq))
        if len(hits) > 1:
            return "ambiguous"
    if trace is not None and not valid:
        trace.clear()
    return ("following" if hits[0] else "current") if hits else "not_observed"


def bracket(trace, seq, max_gap):
    """Elapsed local ticks only. Reject duplicates and out-of-order anchors."""
    indices = []
    for wanted in ((seq - 1) % 65536, seq, (seq + 1) % 65536):
        matches = [i for i, (number, _) in enumerate(trace) if number == wanted]
        if len(matches) != 1:
            return None
        indices.append(matches[0])
    a, b, c = indices
    if not a < b < c:
        return None
    start, middle, end = (trace[i][1] for i in indices)
    elapsed = (middle - start) % (1 << 32)
    span = (end - start) % (1 << 32)
    if 0 < elapsed < span <= max_gap * 1000:
        return elapsed, span
    return None


def relative_delay(request, reply, seq, max_gap):
    """Interpolate reply time between adjacent successes on independent clocks."""
    remote = bracket(request, seq, max_gap)
    local = bracket(reply, seq, max_gap)
    if remote is None or local is None:
        return None
    elapsed, span = remote
    received, duration = local
    # The successful rounds on either side occupy 30 s slots starting
    # 60 s apart. Their two measured spans can differ by at most one
    # successful CLI RTT (1.3 s), apart from clock error. Allow two
    # seconds of slack as in poll_ticks. Never scale arbitrary spans.
    if not (28000 <= span <= 92000 and 28000 <= duration <= 92000
            and abs(span - duration) <= 3300):
        return None
    return dict(request_offset_ms=elapsed, request_span_ms=span,
                reply_offset_ms=received, reply_span_ms=duration,
                return_excess_ms=round(received - elapsed * duration / span, 1))


def anchors_in_rounds(rows, field, seq, index, per_sample):
    """A successful CLI round must see both callbacks before its next poll."""
    counter = "echo32_req" if field == "req_seq" else "echo32_reply"
    for step in (-1, 1):
        poll = (index + step) // per_sample
        before, after = rows[poll:poll+2]
        count = after["echo"][counter] - before["echo"][counter]
        if count <= 0 or (seq + step) % 65536 not in after["echo_history"][field][-count:]:
            return False
    return True


def mac_context(mac, boot, index, samples):
    """Show both callback windows without attributing aggregate errors to the probe."""
    def window(i):
        if i + 1 >= samples:
            return None
        context = {"sample_bounds": [i, i + 1]}
        for board in ("mp10", "p4"):
            delta = mac[board][i] if boot[board] else None
            context[board] = None if delta is None else {
                key: delta.get(key) for key in ("mac_direct_exp", "mac_unknown", "mac_sec")}
        return context

    return dict(current=window(index), following=window(index + 1))


def gap_candidate(loss, sender, receiver, incoming, outgoing):
    """Locate one missing callback stream before checking its sequence history."""
    streams = loss["interval_mesh"]
    forward = streams[f"{sender}_to_{receiver}"]
    reverse = streams[f"{receiver}_to_{sender}"]
    count = forward["cli_sent"]
    # A second timeout, a late callback or unrelated echo traffic can
    # produce the same aggregate changes. Require matching totals too.
    if (outgoing != "not_observed" or forward["cli_received"] != count - 1
            or forward["replies_observed"] != count - 1
            or any(v != count for v in reverse.values())):
        return None
    if incoming == "not_observed" and forward["requests_observed"] == count - 1:
        return "request"
    if incoming == "current" and forward["requests_observed"] == count:
        return "reply"
    return None


def retry_evidence(loss, boot, sender, receiver, gap, outcome=None):
    """Compare interval-wide retry exhaustion with an isolated callback gap."""
    retries = {}
    for board in (sender, receiver):
        delta = loss["interval_mac"][board]
        retries[board] = delta["mac_direct_exp"] if boot[board] and delta is not None else None
    # A local handler error proves the request reached the destination
    # even when OT skipped the receive callback on that error path.
    # With RLOC_ALOC_ONLY the host stack can still reply when OpenThread
    # skips automatic handling. The skip does establish request arrival.
    # None denotes legacy firmware. Unknown on a capable image can hide
    # a local error when the following interval overwrites the ring.
    if outcome in ("unknown", "ambiguous", "allocation_failed", "preparation_failed", "submission_failed") or (
            outcome == "skipped" and gap != "reply"):
        return retries, None
    if gap is not None:
        expired = sender if gap == "request" else receiver
        if all(v == int(board == expired) for board, v in retries.items()):
            return retries, gap
    return retries, None


def matching_sequences(requests, replies, seq, position, count, pattern):
    """Verify the entire affected stream, even when unrelated traffic preserves totals."""
    expected = [(seq - position + j) % 65536 for j in range(count)]
    successful = expected[:position] + expected[position+1:]
    incoming = expected if pattern == "reply" else successful
    # A single-probe interval may have no new callbacks. Its retained
    # history still contains previous polls, so avoid a [-0:] slice.
    return ((not incoming or list(requests[-len(incoming):]) == incoming)
            and (not successful or list(replies[-len(successful):]) == successful))


def peer_events(rows, index, peer, max_gap):
    """Return only changes involving the opposite router in this poll interval."""
    before, after = rows[index:index+2]
    if "router_log" not in before or "router_log" not in after or peer is None:
        return None
    count = after["router_events"] - before["router_events"]
    if (not 0 <= count <= ROUTER_DEPTH or not 0 < after["t"] - before["t"] <= max_gap
            or before["code"] != after["code"]):
        return None
    entries = after["router_log"][-count:] if count else []
    ticks = [int(item[3:], 16) for item in entries]
    if not poll_ticks(ticks, before["t"], after["t"]):
        return None
    return [dict(change="added" if item[0] == "+" else "removed",
                 offset_ms=(tick - before["t"] * 1000) % (1 << 32))
            for item, tick in zip(entries, ticks) if int(item[1:3], 16) == peer]


def submission(rows, boot, i, per_sample, seq, incoming, outgoing, *, adjacent_success):
    """Classify one receiver's local IPv6 submission, never radio delivery."""
    index = i // per_sample
    if not boot or seq is None or index + 2 >= len(rows):
        return "unknown"
    attempts = []
    for poll in (index, index + 1):
        before, after = rows[poll:poll+2]
        if ("echo32_outcomes" not in before or "echo32_outcomes" not in after
                or before["code"] != after["code"]
                or not 0 < after["t"] - before["t"] <= per_sample * 30 + 30):
            return "unknown"
        n = after["echo32_attempts"] - before["echo32_attempts"]
        if not 0 <= n <= ECHO_DEPTH:
            return "unknown"
        if n:
            attempts.extend((poll, entry) for entry in after["echo32_outcomes"][-n:])
    if "ambiguous" in (incoming, outgoing):
        return "ambiguous"
    observed = ("current", "following", "not_observed")
    if incoming not in observed or outgoing not in observed:
        return "unknown"
    hits = [(poll, entry[4]) for poll, entry in attempts if int(entry[:4], 16) == seq]
    if not hits:
        return "absent" if incoming == outgoing == "not_observed" else "ambiguous"
    if len(hits) != 1:
        return "ambiguous"
    poll, status = hits[0]
    if outgoing != "not_observed" and (status not in ("q", "s") or poll > index + (outgoing == "following")):
        return "ambiguous"
    if incoming == "not_observed":
        # Preparation and submission errors can bypass the request callback.
        # Require the entire CLI interval, bounded by adjacent successes,
        # before trusting a sequence number without that callback.
        if status not in ("p", "f") or poll != index or not adjacent_success:
            return "ambiguous"
        first = i - i % per_sample
        expected = [f"{(seq + j - i) % 65536:04x}{status if j == i else 'q'}"
                    for j in range(first, first + per_sample)]
        if [entry for k, entry in attempts if k == index] != expected:
            return "ambiguous"
        if i == first and rows[index]["echo32_outcomes"][-1:] != [f"{(seq-1) % 65536:04x}q"]:
            return "ambiguous"
        if i == first + per_sample - 1:
            following = [entry for k, entry in attempts if k == index + 1]
            if following[:1] != [f"{(seq+1) % 65536:04x}q"]:
                return "ambiguous"
    elif status in ("p", "f") or poll != index + (incoming == "following"):
        return "ambiguous"
    return SUBMISSION[status]


def host_evidence(windows, index, seq, request, incoming, outgoing, outcome, target, max_gap, pattern,
                  timing=None):
    """Return a receiver-local queue observation and the remaining possible retry pattern."""
    if windows is None:
        return None, pattern
    # With queue coverage, a gap in the sender's reply callback only
    # supports a radio retry match after confirmed local submission.
    if seq is None or index + 1 >= len(windows) or None in windows[index:index+2]:
        return None, None
    events = [(offset, tick, stage) for offset, window in enumerate(windows[index:index+2])
              for number, tick, stage in window if number == seq]
    if not events:
        return None, pattern if pattern == "request" else None
    # A matching sequence alone cannot identify the sender. Require the
    # receiver's timed OT callback and an explicit skip of automatic echo.
    ticks = [tick for number, tick in request if number == seq]
    if (target != "non_locator" or outcome != "skipped" or len(ticks) != 1 or
            incoming not in ("current", "following") or events[0][0] < int(incoming == "following")):
        return None, None
    stages = "".join(stage for _, _, stage in events)
    if stages not in ("e", "w", "u", "a", "p", "f", "eq", "wq", "ed", "wd", "ex", "wx"):
        return None, None
    # Use only the receiver clock. Unsigned differences allow an alarm
    # rollover, while bounding both events to the observed poll windows.
    offsets = [(tick - ticks[0]) % 2**32 for _, tick, _ in events]
    if offsets != sorted(offsets) or offsets[-1] > 2 * max_gap * 1000:
        return None, None
    submitted = stages.endswith("q")
    if outgoing in ("current", "following"):
        if not submitted or events[-1][0] > int(outgoing == "following"):
            return None, None
        # Offset origins differ by the preceding successful return trip.
        # Allow its full CLI deadline plus the clock slack in relative_delay.
        if timing is None or offsets[-1] > timing["reply_offset_ms"] - timing["request_offset_ms"] + 3300:
            return None, None
    elif outgoing != "not_observed":
        return None, None
    delay = offsets[1] - offsets[0] if submitted else None
    # Direct-expiration counters belong to the first interval only.
    retry = pattern if pattern == "reply" and submitted and events[-1][0] == 0 else None
    return dict(stages=stages, submission_ms=delay), retry


def analyze(directory, root, mode, *, btmf=False):
    paths = {name: directory / (name + ".log") for name in ("mp10", "p4")}
    logs = {name: path.read_bytes() for name, path in paths.items()}
    mesh = directory / "mesh.txt"
    raw = mesh.read_bytes()
    deltas = {}
    result = report(directory, root, mode, progress=True, btmf=btmf, diagnose_loss=True,
                    interval_deltas=deltas)
    require(not result["health_issues"] and mesh.read_bytes().startswith(raw), "inconsistent capture")
    probes = result["probes"]
    rows, boot, available, timed = {}, {}, {}, {}
    routers, queues = {}, {}
    interval = MODES[mode][1]
    for name, path in paths.items():
        require(path.read_bytes() == logs[name], "sample changed during replay")
        lines = logs[name].decode().splitlines()
        image = (root / build_directory(name, btmf) / "open_br_ping.elf").read_bytes()
        digest = sha256(image).hexdigest()
        require({s for s in lines if s.startswith("app_elf_sha256=")} == {"app_elf_sha256=" + digest},
                "image changed during replay")
        rows[name] = list(snapshots(lines))
        require(len(rows[name]) == result["samples"], "incomplete health records")
        outcomes = echo_outcome_layout(image)
        require(all(("echo32_outcomes" in row) == outcomes for row in rows[name]),
                "echo outcomes disagree with image")
        boot[name] = boot_identity(lines, name, result["samples"]) is not None
        queues[name] = queue_intervals(lines, rows[name], image, interval + 30)
        if queues[name] is not None:
            require(boot[name] and btmf, "queue history requires a verified BTMF boot")
        # The fleet replay validates each router locator. Require a stable
        # peer ID and boot evidence before attributing a local event to it.
        ids = {int(line.split()[1].split("=")[1], 16) >> 10 for line in lines
               if line.startswith("thread_router rloc16=")}
        routers[name] = ids.pop() if len(ids) == 1 and boot[name] else None
        available[name] = all("echo_history" in row for row in rows[name])
        timed[name] = all("echo_times" in row for row in rows[name])
        for stamp in ECHO_TIMES:
            require(echo_marker(image, stamp) == timed[name], "echo times disagree with image")
        marker = P4_BOOT_FORMAT if name == "p4" else UART_BOOT_FORMAT
        require(boot[name] == (marker in image), "boot ID disagrees with image")
        for field in HISTORY:
            require(echo_marker(image, field) == available[name], "history disagrees with image")
    losses = probes.get("mesh_losses", [])
    missed = {(event["round"], event["direction"]) for event in losses}
    target_kinds = {}
    anchored = sequences(raw, probes["rounds"], missed, target_kinds=target_kinds)
    events = []
    for loss in losses:
        i, key = loss["round"], loss["direction"]
        sender, receiver = DIRECTIONS[key]
        count = interval // 30
        index, position = divmod(i, count)
        seq = anchored.get((i, key))
        request, reply = [], []

        def match(board, field, trace):
            if available[board] and not boot[board]:
                return "boot_unconfirmed"
            return observations(rows[board], field, index, seq, interval + 30,
                                trace=trace if timed[board] else None)

        incoming = match(receiver, "req_seq", request)
        outgoing = match(sender, "reply_seq", reply)
        timing = None
        observed = {"current", "following"}
        # Polls are not simultaneous. A reply in an earlier poll than
        # the request leaves their causal order uncertain.
        if (incoming in observed and outgoing in observed and request and reply
                and (incoming, outgoing) != ("following", "current")
                and (i - 1, key) not in missed and (i + 1, key) not in missed
                and anchors_in_rounds(rows[receiver], "req_seq", seq, i, interval // 30)
                and anchors_in_rounds(rows[sender], "reply_seq", seq, i, interval // 30)):
            timing = relative_delay(request, reply, seq, interval + 30)
        gap = gap_candidate(loss, sender, receiver, incoming, outgoing)
        if gap and not matching_sequences(rows[receiver][index+1]["echo_history"]["req_seq"],
                                          rows[sender][index+1]["echo_history"]["reply_seq"],
                                          seq, position, count, gap):
            gap = None
        outcome = submission(rows[receiver], boot[receiver], i, count, seq, incoming, outgoing,
                             adjacent_success=(i - 1, key) not in missed and (i + 1, key) not in missed)
        retries, pattern = retry_evidence(loss, boot, sender, receiver, gap,
                                          outcome if "echo32_outcomes" in rows[receiver][index] else None)
        host, pattern = host_evidence(queues[receiver], index, seq, request, incoming, outgoing,
                                      outcome, target_kinds[key], interval + 30, pattern, timing)
        # These are interval totals. No expirations does not rule out retries.
        no_expirations = None if None in retries.values() else not any(retries.values())
        changes = {board: peer_events(rows[board], index, routers[peer], interval + 30) if boot[board] else None
                   for board, peer in ((sender, receiver), (receiver, sender))}
        events.append(dict(round=i, direction=f"{sender}_to_{receiver}", sequence_inferred=seq is not None,
                           peer_router_events=changes,
                           reply_submission=outcome, target_iid=target_kinds[key], host_queue=host,
                           callback_gap=gap, no_direct_expirations=no_expirations,
                           direct_expirations=retries, retry_pattern=pattern,
                           mac_context=mac_context(deltas["mac"], boot, index, result["samples"]),
                           sample_bounds=[index, index+1], request=incoming, reply=outgoing, timing=timing))
    return dict(diagnostic_only=True, rounds=probes["rounds"], history_available=available,
                queue_available={board: records is not None for board, records in queues.items()},
                boot_id_observed=boot, timing_available=timed, timeouts=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf)
    except (OSError, ValueError, KeyError, OverflowError, RecursionError):
        parser.error("check the completed sample intervals and build evidence")
    print(json.dumps(summary, indent=2))
