"""Describe one 1 Hz echo stream across a two-gateway withdrawal.

Use a full Ethernet tap capture with MACs ordered host, departing, survivor.
Supply an optional withdrawal timestamp in Unix nanoseconds on the tap clock.
Use --withdraw-router LINK_LOCAL to identify the departing router's first
zero-lifetime advertisement of the peer /64 in the same capture. The
last positive RIO before request zero must still be live then. If both
are provided, --withdraw-ns marks the start of the stop command and must
precede the wire event. Neither timestamp establishes host processing.
unanswered_before lists observed pre-advertisement requests by ingress with
no reply anywhere on this tap, excluding replies that crossed the event.
Missing means unobserved in this capture. No result certifies delivery to the
application, the cause of loss, or that it is safe to turn off a router.

With --ping, require matching reply hop limits and check interim
notices against observed requests on the same timeline as the replies.
A missing echo has no measured RTT, so only check whether a notice
impossibly precedes its request.

Use --diagnose-gaps --ping LOG only to investigate missing interior
requests. The host and tap must agree on all replies. A sequence absent
from both may reflect host-side loss or tap drops. Its path and timing
remain unknown. Diagnostic reports count observed requests separately
from host_transmitted, show only adjacent observed changes and the first
observed new request, and never claim sustained handoff.

Use --peer-trace FILE for a single matching "peer_trace=end ..." line
from the independent Thread peer (1–64 probes). Its identifier and payload
length alone cannot prove trial identity. Keep the trace window isolated.
Local output acceptance does not establish radio transmission or delivery.

Use --admit-trace FILE for the survivor's armed/end lines. Put the
measured peer first and keep the second peer idle for this single stream.
An admission is a policy decision before output, not a delivery receipt.

Use --return-trace FILE with --return-router old|new for the active
gateway's armed/end reply trace. Keep the gateway active throughout
the train. A trace needs all requests and enough elapsed time to cover
the capture's echo traffic. Confirm alignment independently. A missing
reply marked not_seen may have taken another path.

Use --frag-snapshots BEFORE AFTER for an isolated full-size pair with
a missing first reply. Supply the same traces as --diagnose-peer-error.
Verify the same board and boot independently. Use peer snapshots for
a request timeout and gateway snapshots for a reply timeout. A partial
header cannot establish packet authenticity or the cause of expiry.

Use --diagnose-peer-error only for two 1232-byte probes through the
active new gateway with --ping and peer, admission and return traces.
Require a timeout notice, then both replies in order despite a local
output error for the first. This cannot identify the cause of the error.

Use --drop-trace FILE with --withdraw-router for the departing gateway's
two-line armed/end record of disabled reply drops (at most 64 probes).
Requests can enter either gateway. first_us is a gateway-local delay.
No alignment to tap timestamps is inferred. An empty mask does not
identify a stream.
"""
from collections import Counter
from datetime import datetime
from ipaddress import IPv6Address
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from frag_timeouts import decode, delta
from handoff_preflight import scan
from leader_wire import switched_packets
from matter_ports import PrivateParser
from withdrawal_wire import withdrawal_ns


def parse_peer(text, size, count):
    if count > 64 or not isinstance(text, str):
        raise ValueError("expected a peer trace for at most 64 probes")
    match = re.fullmatch(
        rf"peer_trace=end id=(0|[1-9][0-9]{{0,4}}) payload={size} "
        r"rx=([0-9a-f]{16}) ok=([0-9a-f]{16}) err=([0-9a-f]{16}) conflict=0(?:\r?\n)?", text)
    if not match:
        raise ValueError("invalid or mismatched peer trace")
    identifier = int(match[1])
    rx, ok, err = (int(value, 16) for value in match.groups()[1:])
    # With no received request the peer never learned the stream identity.
    if identifier > 65535 or not rx or rx >> count or ok & err or (ok | err) & ~rx:
        raise ValueError("inconsistent peer observations")
    return identifier, rx, ok, err


def compare_peer(text, identifier, size, probes):
    observed_id, rx, ok, err = parse_peer(text, size, len(probes))
    if observed_id != identifier:
        raise ValueError("peer identifier differs from tap")
    missing = {stage: [] for stage in ("not_seen", "arrived_no_output", "output_error", "output_accepted_locally")}
    ambiguous = []
    for probe in probes:
        seq = probe["seq"]
        bit = 1 << seq
        if probe["reply"] is not None and not ok & bit:
            raise ValueError("observed reply lacks a matching peer output")
        if ok & bit:
            stage = "output_accepted_locally"
        elif err & bit:
            stage = "output_error"
        elif rx & bit:
            stage = "arrived_no_output"
        else:
            stage = "not_seen"
        probe["peer_stage"] = stage
        if probe["request"] is None:  # Only possible in explicit gap diagnostics.
            ambiguous.append(seq)
        elif probe["reply"] is None:
            missing[stage].append(seq)
    return dict(missing_by_stage=missing, ambiguous_requests=ambiguous)


def parse_admissions(text, count, staged, size=8):
    """Validate private console evidence before matching IDs to tap packets."""
    if not isinstance(text, str) or not 1 <= count <= 64:
        raise ValueError("invalid survivor admission trace")
    match = re.fullmatch(
        r"admit_trace=armed\r?\nadmit_trace=end x_id=(0|[1-9][0-9]{0,4}) x_payload=(0|8|1232) "
        r"x=([0-9a-f]{16}) y_id=(0|[1-9][0-9]{0,4}) y_payload=(0|8|1232) y=([0-9a-f]{16}) "
        r"elapsed_us=([1-9][0-9]{0,7}) conflict=0\r?\n", text)
    if not match:
        raise ValueError("invalid survivor admission trace")
    x, length, mask, y, other, secondary, elapsed = match.groups()
    x, y, bits, extra, elapsed = int(x), int(y), int(mask, 16), int(secondary, 16), int(elapsed)
    if (bits >> count or x > 65535 or y > 65535 or extra != (15 if staged else 0)
            or int(length) != (size if bits else 0) or (not bits and x)
            or int(other) != (8 if staged else 0) or (not staged and y)
            or not (count - 1) * 900000 <= elapsed <= 90000000):
        raise ValueError("inconsistent admission identity, span or sequence")
    return (x, bits), (y, extra), elapsed


def compare_admissions(text, identifier, size, probes, rejected, *, secondary=None):
    if any(p["request"] is None for p in probes):
        raise ValueError("admission comparison requires fully observed requests")
    primary, other, elapsed = parse_admissions(text, len(probes), secondary is not None, size)
    # Each peer has its own identifier and sequence space. Neither identifier
    # is suitable for publication in the campaign report.
    if secondary is not None:
        other_id, other_probes = secondary
        if len(other_probes) != 4 or any(p["request"] != p["reply"] or p["request"] != "new"
                                         for p in other_probes):
            raise ValueError("secondary admission requires survivor traffic")
        compare_stream(other, other_id, other_probes, ())
    if probes[-1]["sent_ns"] > elapsed * 1000:
        raise ValueError("admission trace shorter than the request train")
    return compare_stream(primary, identifier, probes, rejected)


def compare_stream(stream, identifier, probes, rejected):
    ident, bits = stream
    if bits and ident != identifier:
        raise ValueError("survivor admission identifier differs from tap")
    admitted, unconfirmed = [], []
    for probe in probes:
        seq = probe["seq"]
        if bits & (1 << seq):
            if probe["request"] != "new":
                raise ValueError("survivor admission contradicts tap ingress")
            admitted.append(seq)
        elif probe["request"] == "new":
            if (probe["reply"] is not None or probe.get("peer_stage", "not_seen") != "not_seen" or
                    seq in rejected):
                raise ValueError("downstream observation without survivor admission")
            unconfirmed.append(seq)
    return dict(admitted=admitted, unconfirmed=unconfirmed)


def parse_returns(text, identifier, size, count):
    """Active gateway observation. Output acceptance alone cannot prove delivery."""
    if not isinstance(text, str) or not 1 <= count <= 64:
        raise ValueError("expected a return trace for 1 to 64 probes")
    match = re.fullmatch(
        r"return_trace=armed\r?\nreturn_trace=end id=(0|[1-9][0-9]{0,4}) payload=(0|8|1232) "
        r"seen=([0-9a-f]{16}) admitted=([0-9a-f]{16}) accepted=([0-9a-f]{16}) "
        r"failed=([0-9a-f]{16}) elapsed_us=([1-9][0-9]{0,7}) conflict=0\r?\n", text)
    if not match:
        raise ValueError("invalid return trace")
    ident, payload, *bits, elapsed = match.groups()
    seen, admitted, accepted, failed = (int(field, 16) for field in bits)
    expected = (identifier, size) if seen else (0, 0)
    if (int(ident) > 65535 or (int(ident), int(payload)) != expected or
            (seen and size not in (8, 1232)) or seen >> count or admitted & ~seen or
            (accepted | failed) & ~admitted or accepted & failed or int(elapsed) > 90_000_000):
        raise ValueError("inconsistent return trace")
    return seen, admitted, accepted, failed, int(elapsed)


def compare_returns(text, router, identifier, size, result):
    probes = result["probes"]
    seen, admitted, accepted, failed, elapsed = parse_returns(text, identifier, size, len(probes))
    if max(p["sent_ns"] + (p["rtt_ns"] or 0) for p in probes) > elapsed * 1000:
        raise ValueError("return trace shorter than echo train")
    dropped = result.get("drop_trace", {}).get("rejected", ())
    unconfirmed = result.get("admit_trace", {}).get("unconfirmed", ())
    missing = {stage: [] for stage in ("not_seen", "rejected_before_admission", "admitted_no_output",
                                        "output_error", "output_accepted_locally")}
    for probe in probes:
        seq = probe["seq"]
        bit = 1 << seq
        if probe["reply"] == router and not accepted & bit:
            raise ValueError("tap reply without matching gateway output")
        if seen & bit:
            if probe["reply"] not in (None, router) or seq in dropped:
                raise ValueError("return trace contradicts other gateway")
            if seq in unconfirmed or ("peer_stage" in probe and probe["peer_stage"] != "output_accepted_locally"):
                raise ValueError("return trace contradicts admission or peer output")
        if accepted & bit:
            stage = "output_accepted_locally"
        elif failed & bit:
            stage = "output_error"
        elif admitted & bit:
            stage = "admitted_no_output"
        elif seen & bit:
            stage = "rejected_before_admission"
        else:
            stage = "not_seen"
        probe["return_stage"] = stage
        if probe["reply"] is None:
            missing[stage].append(seq)
    return dict(router=router, missing_by_stage=missing,
                **{name: [p["seq"] for p in probes if bits & (1 << p["seq"])]
                   for name, bits in (("seen", seen), ("admitted", admitted),
                                      ("accepted", accepted), ("failed", failed))})


def parse_drops(text, identifier, size, count):
    if count > 64 or not isinstance(text, str):
        raise ValueError("expected a drop trace for at most 64 probes")
    match = re.fullmatch(
        r"drop_trace=armed\r?\ndrop_trace=end id=(0|[1-9][0-9]{0,4}) payload=(0|8|1232) "
        r"rejected=([0-9a-f]{16}) first_seq=(0|[1-9][0-9]?) first_us=(0|[1-9][0-9]{0,9}) "
        r"conflict=0\r?\n", text)
    if not match:
        raise ValueError("invalid or repeated drop trace")
    ident, payload, mask, first, micros = match.groups()
    rejected = int(mask, 16)
    first, micros = int(first), int(micros)
    if not rejected:
        if any((int(ident), int(payload), first, micros)):
            raise ValueError("unexpected identity or timing for an empty drop trace")
    elif ((int(ident), int(payload)) != (identifier, size) or rejected >> count
          or not rejected & (1 << first) or micros >= 2**32):
        raise ValueError("inconsistent drop identity, mask or timing")
    return rejected, first, micros


def compare_drops(text, identifier, size, probes):
    rejected, first, micros = parse_drops(text, identifier, size, len(probes))
    # Replies may arrive out of sequence. The first local rejection need
    # only be a member of the mask. Do not compare device and tap clocks.
    sequences = []
    for probe in probes:
        if rejected & (1 << probe["seq"]):
            if (probe["request"] is None or probe["reply"] is not None or
                    ("peer_stage" in probe and probe["peer_stage"] != "output_accepted_locally")):
                raise ValueError("drop trace contradicts tap or peer evidence")
            sequences.append(probe["seq"])
    return dict(rejected=sequences, first_seq=first, first_us=micros)


def check_path_traces(stem, count, staged):
    """Check local records without assuming that Ethernet chose a particular gateway."""
    def read(suffix):
        path = stem.with_suffix(suffix)
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("missing or linked path evidence")
        return path.read_bytes().decode("ascii")

    def peer(suffix, length):
        armed, separator, end = read(suffix).partition("\n")
        if armed not in ("peer_trace=armed", "peer_trace=armed\r") or not separator or not end.endswith("\n"):
            raise ValueError("invalid peer trace window")
        ident, _, accepted, _ = parse_peer(end, 8, length)
        return end, ident, accepted

    admission = read(".admit")
    primary, secondary, elapsed = parse_admissions(admission, count, staged)
    end, ident, accepted = peer(".peer", count)
    drop = read(".drop")
    rejected, _, first_us = parse_drops(drop, ident, 8, count)
    # The admission trace encloses the entire drop trace. Compare only
    # durations, with slack for the independent gateway clocks.
    if first_us > elapsed + 100_000:
        raise ValueError("rejection outside survivor trace")
    train = scan(read(".ping"), 8)
    replies = sum(1 << seq for seq in train.rtts_ms)
    if (train.sent != count or (primary[1] and primary[0] != ident) or
            (replies | rejected) & ~accepted or replies & rejected):
        raise ValueError("primary peer, gateway and host evidence disagree")
    active = stem.with_suffix(".return")
    if active.exists() or active.is_symlink():
        seen, _, forwarded, _, duration = parse_returns(read(".return"), ident, 8, count)
        # Both survivor traces use the same clock. The departing router
        # measures its first rejection on a different clock.
        if (duration > elapsed or first_us > duration + 100_000 or duration < (count - 1) * 900_000 or
                0 not in train.sends_us or train.stamps_us[-1] - train.sends_us[0] > duration):
            raise ValueError("inconsistent return trace window")
        # A request can enter either router. Only the tap identifies
        # ingress. A host receipt alone cannot establish the return path.
        if seen & (~accepted | rejected) or seen & replies & ~forwarded:
            raise ValueError("survivor return contradicts peer, drop or host evidence")
    other = None
    if staged:
        other, other_id, outputs = peer(".second", 4)
        if (other_id, outputs) != secondary:
            raise ValueError("secondary peer and admission evidence disagree")
    elif stem.with_suffix(".second").exists() or stem.with_suffix(".second").is_symlink():
        raise ValueError("unexpected secondary peer trace")
    return end, other, drop, admission, elapsed


def subsecond(probe):
    """Clock agreement alone cannot show that both RTTs met a strict deadline."""
    return (probe["rtt_ns"] is not None and probe["rtt_ns"] < 1_000_000_000
            and probe["host_rtt_us"] < 1_000_000)


def compare_host(log, host, peer, sent, replies, size, zone, *, hop_limits=None, late_pair=False,
                 attach_to=None):
    trial = scan(log, size)
    if late_pair and (trial.timeouts_us.keys() != {0} or list(trial.rtts_ms) != [0, 1]
                      or trial.rtts_ms[0] < 1000 or trial.rtts_ms[1] >= 1000
                      or abs(trial.timeouts_us[0] - trial.sends_us[1]) > 5000
                      or not 1_000_000 <= trial.timeouts_us[0] - trial.sends_us[0] <= 1_100_000):
        raise ValueError("expected timeout followed by late first and timely second replies")
    if trial.pair != (host, peer) or trial.sent != len(sent) or trial.rtts_ms.keys() != replies.keys():
        raise ValueError("host and tap endpoints, counts or missing sequences disagree")
    if hop_limits is not None and trial.hop_limits != hop_limits:
        raise ValueError("host and tap reply hop limits disagree")
    # Require synchronized clocks. ping6's --apple-time lacks a date.
    timezone = ZoneInfo(zone)
    arrival_limit, rtt_limit = 100_000, 20_000

    def local_us(stamp):
        local = datetime.fromtimestamp(stamp // 1_000_000_000, timezone)
        seconds = ((local.toordinal() * 24 + local.hour) * 60 + local.minute) * 60 + local.second
        return seconds * 1_000_000 + stamp % 1_000_000_000 // 1000

    # Pick the nearest date just once, using the first common reply. The
    # host parser already unwraps subsequent midnight crossings.
    day = 86_400_000_000
    first = next(iter(replies.values()))[0]
    origin = (local_us(first) - trial.first_reply_us + day // 2) // day * day
    errors = []
    for seq, (arrival, _) in replies.items():
        host_us = trial.sends_us[seq] + round(trial.rtts_ms[seq] * 1000)
        offset = origin + host_us - local_us(arrival)
        rtt_diff = round(trial.rtts_ms[seq] * 1000) - (arrival - sent[seq][0]) // 1000
        errors.append((abs(offset), abs(rtt_diff)))
    arrival_error, rtt_error = map(max, zip(*errors))
    if arrival_error > arrival_limit or rtt_error > rtt_limit:
        raise ValueError("host and tap timings disagree")
    for seq, notice in trial.timeouts_us.items():
        # Bound send-clock uncertainty by the sum of the arrival and
        # RTT tolerances. Never interpolate an unobserved request.
        request = sent[seq][0]
        if request is not None and origin + notice + arrival_limit + rtt_limit < local_us(request):
            raise ValueError("host timeout precedes tap request")
    if attach_to is not None:
        for probe in attach_to:
            ms = trial.rtts_ms.get(probe["seq"])
            probe["host_rtt_us"] = None if ms is None else round(ms * 1000)
    return dict(max_arrival_difference_us=arrival_error, max_rtt_difference_us=rtt_error)


def compare_withdrawal(ra, marker, sent, replies):
    """Keep command, wire and echo timing distinct, including staged switches."""
    if not sent[0][0] < ra < sent[-1][0] or (marker is not None and marker >= ra):
        raise ValueError("withdrawal advertisement outside the stop window")
    if any(stamp == ra for stamp, _ in sent) or any(stamp == ra for stamp, _ in replies.values()):
        raise ValueError("ambiguous advertisement and probe ordering")
    unanswered = {"old": [], "new": []}
    for seq, (stamp, path) in enumerate(sent):
        if stamp is not None and stamp < ra and seq not in replies:
            unanswered[path].append(seq)
    after = [i for i, (stamp, _) in enumerate(sent) if stamp is not None and stamp > ra]
    old = [i for i in after if sent[i][1] == "old"]
    new = [i for i in after if sent[i][1] == "new"]
    return dict(
        observed_ns=ra - sent[0][0],
        command_to_ra_ns=None if marker is None else ra - marker,
        requests_between=None if marker is None else [
            i for i, (stamp, _) in enumerate(sent) if stamp is not None and marker < stamp < ra],
        unanswered_before=unanswered,
        old_requests_after=old,
        old_replies_after=sorted(i for i, (arrival, path) in replies.items() if path == "old" and arrival > ra),
        replies_crossing=sorted(i for i, (arrival, _) in replies.items() if sent[i][0] < ra < arrival),
        missing_old_after=[i for i in old if i not in replies],
        missing_new_after=[i for i in new if i not in replies],
        first_new_after_ns=sent[new[0]][0] - ra if new else None,
    )


def match_fragment(snapshots, identifier, ping, result):
    if (not isinstance(snapshots, (tuple, list)) or len(snapshots) != 2
            or not all(isinstance(line, str) for line in snapshots)):
        raise ValueError("expected two fragment timeout snapshots")
    events = delta(*(decode(line) for line in snapshots))
    if len(events) != 1 or events[0].identifier != identifier or events[0].seq != 0:
        raise ValueError("expected one new timeout for the first echo")
    event = events[0]
    train = scan(ping, 1232)
    first, second = result["probes"]
    expected = "not_seen" if event.kind == "r" else "output_accepted_locally"
    if (train.timeouts_us.keys() != {0} or train.rtts_ms.keys() != {1}
            or abs(train.timeouts_us[0] - train.sends_us[1]) > 5000 or train.timeouts_us[0] >= train.first_reply_us
            or first["reply"] is not None or second["reply"] != "new"
            or result["admit_trace"]["admitted"] != [0, 1] or result["return_trace"]["seen"] != [1]
            or first["peer_stage"] != expected):
        raise ValueError("fragment timeout inconsistent with host or forwarding evidence")
    return dict(direction="request" if event.kind == "r" else "reply", seq=0, offset=event.offset)


def analyze(stream, host, peer, macs, count, size, *, withdraw_ns=None, ping=None, zone="UTC",
            diagnose_gaps=False, peer_trace=None, withdraw_router=None, drop_trace=None, campaign_window=None,
            mixed_sizes=False, admit_trace=None, return_trace=None, return_router=None,
            diagnose_peer_error=False, frag_snapshots=None, include_host_rtt=False):
    if include_host_rtt and ping is None:
        raise ValueError("host RTTs require a host log")
    if type(count) is not int or not 1 <= count <= 65536 or type(size) is not int or size not in (8, 1232):
        raise ValueError("invalid probe specification")
    if type(diagnose_peer_error) is not bool:
        raise ValueError("expected boolean peer diagnostics")
    if diagnose_peer_error and frag_snapshots is not None:
        raise ValueError("choose one pair diagnostic")
    if diagnose_peer_error or frag_snapshots is not None:
        if (size != 1232 or count != 2 or diagnose_gaps or mixed_sizes or return_router != "new"
                or None in (peer_trace, admit_trace, return_trace, ping)
                or any(value is not None for value in (withdraw_ns, withdraw_router, drop_trace, campaign_window))):
            raise ValueError("expected a standalone full-size pair with host and all three traces")
    if withdraw_ns is not None and (type(withdraw_ns) is not int or withdraw_ns <= 0):
        raise ValueError("invalid withdrawal time")
    if type(diagnose_gaps) is not bool or (diagnose_gaps and ping is None):
        raise ValueError("gap diagnostics require a host log")
    if drop_trace is not None and withdraw_router is None:
        raise ValueError("drop evidence requires an observed withdrawal advertisement")
    if (return_trace is None) != (return_router is None) or return_router not in (None, "old", "new"):
        raise ValueError("provide both return trace and router")
    if return_trace is not None and diagnose_gaps:
        raise ValueError("return trace requires fully observed requests")
    if return_router == "old" and (withdraw_ns is not None or withdraw_router is not None):
        raise ValueError("active return trace cannot span that router's withdrawal")
    if withdraw_router is not None:
        start = stream.tell()
    sent, replies, unobserved = [], {}, []
    hops = {} if ping is not None else None
    for stamp, request, gateway, identifier, seq, payload in switched_packets(
            stream, host, peer, macs, allow_gaps=diagnose_gaps,
            train_size=size if mixed_sizes else None, hop_limits=hops, capture_info=campaign_window):
        if len(payload) != size or stamp == withdraw_ns:
            raise ValueError("unexpected payload size or ambiguous event timing")
        path = "old" if gateway == "B" else "new"
        if request:
            gap = seq - len(sent)
            if seq >= count or gap < 0 or (gap and (not diagnose_gaps or not sent)):
                raise ValueError("unexpected request sequence")
            intervals = gap + 1
            if sent and not 900_000_000 * intervals <= stamp - sent[-1][0] <= 1_100_000_000 * intervals:
                raise ValueError("expected a continuous 1 Hz stream")
            if gap:
                unobserved.extend(range(len(sent), seq))
                sent.extend([(None, None)] * gap)
            sent.append((stamp, path))
        else:
            replies[seq] = stamp, path
    if len(sent) != count:
        raise ValueError("incomplete request stream")
    if withdraw_ns is not None and not sent[0][0] < withdraw_ns < sent[-1][0]:
        raise ValueError("withdrawal must fall between requests")

    changes = [i for i in range(1, count) if sent[i][1] and sent[i-1][1] and sent[i][1] != sent[i-1][1]]
    first = next((i for i, (_, ingress) in enumerate(sent) if ingress == "new"), None)
    paths = Counter()
    missing = {"old": [], "new": []}
    probes = []
    for seq, (stamp, ingress) in enumerate(sent):
        if ingress is None:
            probe = dict(seq=seq, request=None, reply=None, sent_ns=None, rtt_ns=None)
            if withdraw_ns is not None:
                probe.update(sent_before_withdrawal=None, crossed_withdrawal=None)
            probes.append(probe)
            continue
        arrival, egress = replies.get(seq, (None, None))
        if arrival is None:
            missing[ingress].append(seq)
        else:
            paths[f"{ingress}->{egress}"] += 1
        probe = dict(seq=seq, request=ingress, reply=egress, sent_ns=stamp - sent[0][0],
                     rtt_ns=None if arrival is None else arrival - stamp)
        if withdraw_ns is not None:
            probe.update(sent_before_withdrawal=stamp < withdraw_ns,
                         crossed_withdrawal=arrival is not None and stamp < withdraw_ns < arrival)
        probes.append(probe)
    sustained = (not diagnose_gaps and first is not None and 0 < first <= count - 2 and changes == [first]
                 and all(p["reply"] == "new" for p in probes[-2:]))
    comparison = None if ping is None else compare_host(
        ping, host, peer, sent, replies, size, zone, hop_limits=hops, late_pair=diagnose_peer_error,
        attach_to=probes if include_host_rtt else None)
    result = dict(first_new_request=first, changes=changes, missing_old=missing["old"], host_comparison=comparison,
                  missing_new=missing["new"], paths=dict(paths), sustained=sustained,
                  requests=count - len(unobserved), replies=len(replies), payload_bytes=size, probes=probes)
    if campaign_window is not None:
        # Keep absolute times private. Only report relative times.
        last_reply = max((arrival for arrival, _ in replies.values()), default=0)
        campaign_window.update(first=sent[0][0], last=max(sent[-1][0], last_reply), identifier=identifier)
    if diagnose_gaps:
        result.update(diagnostic=True, host_transmitted=count, unobserved_requests=unobserved)
    if withdraw_router is not None:
        stream.seek(start)
        adverts = [] if campaign_window is not None else None
        ra = withdrawal_ns(stream, host, peer, macs, withdraw_router, first_request_ns=sent[0][0],
                           advertisements=adverts)
        if campaign_window is not None:
            campaign_window["advertisements"] = adverts
        result["withdrawal_ra"] = compare_withdrawal(ra, withdraw_ns, sent, replies)
    if peer_trace is not None and not diagnose_peer_error:
        result["peer_trace"] = compare_peer(peer_trace, identifier, size, probes)
    if drop_trace is not None:
        result["drop_trace"] = compare_drops(drop_trace, identifier, size, probes)
    if admit_trace is not None:
        rejected = result.get("drop_trace", {}).get("rejected", [])
        result["admit_trace"] = compare_admissions(admit_trace, identifier, size, probes, rejected)
    if return_trace is not None:
        result["return_trace"] = compare_returns(return_trace, return_router, identifier, size, result)
    if frag_snapshots is not None:
        matched = match_fragment(frag_snapshots, identifier, ping, result)
        result.update(diagnostic=True, sustained=False, fragment_timeout=matched)
    if diagnose_peer_error:
        # An ESP wake failure can leave an enqueued packet despite an error
        # at lwIP. Keep the error visible and verify both actual deliveries.
        if (parse_peer(peer_trace, size, count) != (identifier, 3, 2, 1)
                or paths != {"new->new": 2} or result["admit_trace"]["admitted"] != [0, 1]
                or result["return_trace"]["accepted"] != [0, 1]
                or not sent[1][0] <= replies[0][0] < replies[1][0]
                or probes[0]["rtt_ns"] < 1_000_000_000 or probes[1]["rtt_ns"] >= 1_000_000_000):
            raise ValueError("inconsistent late reply after peer output error")
        probes[0]["peer_stage"] = "output_error"
        probes[1]["peer_stage"] = "output_accepted_locally"
        result.update(diagnostic=True, sustained=False, delivered_after_peer_error=[0])
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("host", type=IPv6Address)
    parser.add_argument("peer", type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST", "OLD", "NEW"))
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--size", type=int, choices=(8, 1232), default=8)
    parser.add_argument("--withdraw-ns", type=int)
    parser.add_argument("--withdraw-router", type=IPv6Address, metavar="LINK_LOCAL",
                        help="match positive then zero RIO from the old gateway in this tap")
    parser.add_argument("--ping", help="optional numeric ping6 --apple-time host log")
    parser.add_argument("--peer-trace", help="single peer_trace=end line from the independent Thread peer")
    parser.add_argument("--drop-trace", help="departing gateway armed/end reply drop log (requires --withdraw-router)")
    parser.add_argument("--admit-trace", help="survivor armed/end admission log with idle second peer")
    parser.add_argument("--return-trace", help="active gateway armed/end reply log (requires --return-router)")
    parser.add_argument("--return-router", choices=("old", "new"), help="active gateway for --return-trace")
    parser.add_argument("--frag-snapshots", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="two lab fragtimeouts reports bracketing a missing first full-size reply")
    parser.add_argument("--diagnose-peer-error", action="store_true",
                        help="diagnose a late first reply despite peer output error in an isolated full-size pair")
    parser.add_argument("--diagnose-gaps", action="store_true",
                        help="report unobserved interior requests without inferring their gateway (requires --ping)")
    parser.add_argument("--zone", default="UTC", help="host log time zone (default UTC)")
    args = vars(parser.parse_args())
    try:
        if args["ping"] is not None:
            with open(args["ping"]) as log:
                args["ping"] = log.read()
        for name in ("peer_trace", "drop_trace", "admit_trace", "return_trace"):
            if args[name] is not None:
                with open(args[name], encoding="ascii", newline="") as trace:
                    args[name] = trace.read()
        if args["frag_snapshots"] is not None:
            snapshots = []
            for path in args["frag_snapshots"]:
                with open(path, "rb") as log:
                    snapshots.append(log.read(256).decode("ascii"))
            args["frag_snapshots"] = snapshots
        with open(args.pop("capture"), "rb") as stream:
            result = analyze(stream, **args)
    except (OSError, ValueError, ZoneInfoNotFoundError):
        parser.exit(2, "Cannot verify handoff capture or arguments\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
