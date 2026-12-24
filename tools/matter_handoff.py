#!/usr/bin/env python3
"""Replay a two-peer Matter UDP handoff on one controller-side Ethernet tap.

python3 tools/matter_handoff.py CAPTURE CONTROLLER ALWAYS_ON SLEEPY
    --macs CONTROLLER_MAC A_MAC B_MAC --cut-ns CUT --restore-ns RESTORE
    [--path-mode split|symmetric] [--require-retries] [--watch-log WATCH_LOG]
    [--control-log CONTROL_LOG]
    [--paired-commands INITIAL_LOG --paired-capture INITIAL_PCAP --paired-path a b]

Use a continuous, full classic Ethernet pcap after checksum offload. Supply
independently verified MACs in colon notation and event times in Unix
nanoseconds on the tap clock. In split mode all outbound traffic uses A.
In symmetric mode outbound traffic follows the same path as inbound. Inbound
traffic must use B before the cut, A until restoration and B afterwards.
Matching packets tied with an event are ambiguous and rejected.

first_inbound_ns measures event to next inbound datagram. inbound_gap_ns
measures the interval between inbound datagrams straddling each event.
These include any quiet time. A report can arrive without a request.
Retries count one-to-one exact UDP payload repeats across the cut within
30 seconds per peer. --require-retries needs one or more for each peer.
Opaque bytes cannot establish encryption, application delivery, the reason
for a repeat, or whether any device re-paired.

For --watch-log, save both JSON lines from a single "both watch" on the
same clock as the tap. The CLI requires transport=node-udp6 on both records.
This excludes the IPC harness but cannot authenticate the devices or tap.
Both records must agree on per-light endpoint numbers and include matching
started_ms and ready_ms less than 180 seconds apart. For each peer require encrypted unicast
outbound then inbound strictly between those milliseconds and again after
restoration. Neither direction of the restored exchange can rely solely on
copies of earlier UDP payloads, including echoes or copies from the other
peer. Each peer needs fresh encrypted outbound traffic through the
survivor before the watch completion millisecond, using an outbound
session ID seen before a setup reply from that peer. A survivor inbound
must match a setup inbound session ID before the observed change. Inbound payloads already
seen through the readiness millisecond cannot establish a later change
or a watch retry. Count only repeats in that session from after readiness
until the change. Reject PBKDF from watch start onward. Require no reported
interruptions and completion before restoration. change_after_cut_ns uses the
start of the reported millisecond.
Timing correlates observations without identifying which datagram carried
an application report. Keep the original log and capture private.

With --control-log, supply four direct command JSON lines after the
watch. Change each light once through the survivor, then change each
back after restoration. Either role can go first in each phase. The
two commands in each phase must account for all matching traffic from
the start of the first command through completion of the second.
Keep frames before the watch and after the last completion millisecond.
Check tap drop counters separately. Classic pcap cannot verify them.

The three --paired options require a watch log. Recheck six earlier
pair/on/off commands on their independent path, the fabric prefix, ordered
address binding, per-light endpoints, controller port, time order and VLAN stack. Reject fresh
pairing exchanges throughout the second capture. Earlier encrypted payloads
cannot establish the watch. Neither capture covers an unrecorded gap.
"""
from argparse import RawDescriptionHelpFormatter
from collections import defaultdict, deque
from contextlib import ExitStack
from hashlib import sha256
from ipaddress import IPv6Address
import json
import re

from matter_commands import _commands, _header, _match, command_traffic, handoff_commands
from mdns_pcap import ipv6_vlan
from matter_ports import PrivateParser, verify as verify_ports


RETRY_NS = 30 * 10**9
PHASES = ("before", "survivor", "restored")
PEERS = ("always_on", "sleepy")
MS = 1_000_000


def require(condition):
    if not condition:
        raise ValueError("invalid or inconsistent watch evidence")


def _records(text, expected_transport):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs))
        return obj

    require(isinstance(text, str) and expected_transport in ("node-udp6", "ipc"))
    try:
        lines = text.removesuffix("\n").split("\n")
        ready, done = (json.loads(line, object_pairs_hook=unique) for line in lines)
    except (ValueError, RecursionError):
        raise ValueError("expected two watch JSON records") from None

    for row in (ready, done):
        require(isinstance(row, dict) and row.get("transport") == expected_transport)
        require(type(row.get("started_ms")) is int and type(row.get("ready_ms")) is int)
        require(row["started_ms"] > 0 and 0 < row["ready_ms"] - row["started_ms"] < 180_000)
    require(ready["started_ms"] == done["started_ms"] and ready["ready_ms"] == done["ready_ms"])
    return ready, done


def _watch(records, endpoints, cut_ns, restore_ns):
    ready, done = records
    common = {"transport", "role", "states", "fabric", "port", "binding", "started_ms", "ready_ms"}
    # Match the direct-address controller's admissible interfaces and socket.
    port = ready.get("port")
    require(all(ip.packed[0] == 0xfd for ip in endpoints) and type(port) is int
            and 1024 <= port <= 65535 and port not in (5353, 5540))
    binding = sha256(b"".join(ip.packed for ip in endpoints) + port.to_bytes(2, "big")).hexdigest()
    for row, extra in ((ready, {"waitingForChange"}), (done, {"action", "subscribed", "completed_ms"})):
        require(row.keys() == common | extra)
        require(row["role"] == "both" and isinstance(row["states"], list) and len(row["states"]) == 2)
        require(type(row["port"]) is int and row["port"] == port and row["binding"] == binding)
        require(isinstance(row["fabric"], str) and re.fullmatch("[0-9a-f]{16}", row["fabric"]))
    require(ready["waitingForChange"] is True and done["action"] == "watch" and done["subscribed"] is True)
    require(ready["fabric"] == done["fabric"])
    # Each controller timestamp denotes a whole millisecond. Reject a marker
    # or packet inside that interval, where ordering cannot be established.
    require((ready["ready_ms"] + 1) * MS <= cut_ns)
    require(type(done["completed_ms"]) is int and (done["completed_ms"] + 1) * MS <= restore_ns)
    require(0 < done["completed_ms"] - ready["ready_ms"] <= 90_000)

    changes = {}
    for role, initial, final in zip(PEERS, ready["states"], done["states"]):
        fields = {"role", "endpoint", "before", "interruptions"}
        require(isinstance(initial, dict) and initial.keys() == fields)
        require(isinstance(final, dict) and final.keys() == fields | {"on", "changed_ms"})
        for state in (initial, final):
            require(state["role"] == role and type(state["before"]) is bool)
            require(type(state["endpoint"]) is int and 1 <= state["endpoint"] <= 65534)
            require(type(state["interruptions"]) is int and state["interruptions"] == 0)
        require(initial["endpoint"] == final["endpoint"])
        require(initial["before"] is final["before"] and final["on"] is (not initial["before"]))
        changed = final["changed_ms"]
        require(type(changed) is int and changed <= done["completed_ms"])
        require(cut_ns < changed * MS)
        changes[role] = {"change_after_cut_ns": changed * MS - cut_ns}
    return changes


def verify(stream, controller, always_on, sleepy, macs, cut_ns, restore_ns, *, require_retries=False,
           watch_log=None, expected_transport="node-udp6", path_mode="split",
           paired_commands=None, paired_capture=None, paired_path=None, control_log=None):
    """Check a single capture and return counts and relative timing without addresses."""
    if type(cut_ns) is not int or type(restore_ns) is not int or not 0 < cut_ns < restore_ns:
        raise ValueError("expected increasing cut and restoration timestamps")
    if not isinstance(macs, (tuple, list)) or len(macs) != 3:
        raise ValueError("expected controller and two gateway MAC addresses")
    if not all(isinstance(ip, IPv6Address) for ip in (controller, always_on, sleepy)):
        raise ValueError("expected IPv6 endpoints")

    if path_mode not in ("split", "symmetric"):
        raise ValueError("unknown handoff path mode")
    counts = {phase: {peer: dict(inbound=0, outbound=0) for peer in PEERS} for phase in PHASES}
    first, last = {}, {}
    records = _records(watch_log, expected_transport) if watch_log is not None else None
    if records:
        changes = _watch(records, (controller, always_on, sleepy), cut_ns, restore_ns)
        start, ready = records[0]["started_ms"] * MS, records[0]["ready_ms"] * MS
    # Keep the earlier capture separate. Command replay validates the
    # initial fabric, setup traffic, control transitions and both digests.
    endpoints = controller, always_on, sleepy
    paired_payloads = set()
    initial = None
    if any(value is not None for value in (paired_commands, paired_capture, paired_path)):
        require(records and paired_capture is not None and isinstance(paired_path, (list, tuple)))
        initial = _commands(paired_commands, endpoints, expected_transport)
        require(initial[0]["fabric"] == records[0]["fabric"] and
                initial[0]["binding"] == records[0]["binding"] and
                initial[0]["port"] == records[0]["port"] and initial[-1]["completed_ms"] * MS < start)
        commissioned = {row["role"]: row["endpoint"] for row in initial}
        require(all(state["endpoint"] == commissioned[state["role"]] for state in records[0]["states"]))
        _, paired_vlan = _match(paired_capture, endpoints, macs, paired_path, initial, paired_payloads)

    controls = None
    if control_log is not None:
        require(records is not None)
        controls = handoff_commands(control_log, endpoints, records[1], initial)
        require((controls[1]["completed_ms"] + 1) * MS <= restore_ns < controls[2]["started_ms"] * MS)
        add_control, finish_controls = command_traffic(controls)

    bracket = controls is not None and expected_transport == "node-udp6"
    before_watch = after_controls = False

    def check_frame(stamp, frame, observed):
        nonlocal before_watch, after_controls
        # The IPC simulator only records exchanged datagrams. A physical
        # tap can also show that recording extended past quiet endpoints.
        if bracket:
            before_watch |= stamp < start
            after_controls |= stamp // MS > controls[-1]["completed_ms"]
        if paired_capture is not None and observed is not None:
            require(stamp // MS > initial[-1]["completed_ms"] and ipv6_vlan(frame) == paired_vlan)

    requests, sessions = {}, set()
    setup_sent, setup_last_reply = {}, {}
    survivor, survivor_out, restored = set(), set(), set()
    prior_payloads, setup_inbound = {}, set()
    retries = dict.fromkeys(PEERS, 0)
    pending = defaultdict(deque)

    def observe(stamp, peer, direction, gateway, data):
        if stamp in (cut_ns, restore_ns) or not data:
            raise ValueError("ambiguous handoff timestamp or empty UDP payload")
        phase = "before" if stamp < cut_ns else "survivor" if stamp < restore_ns else "restored"
        counts[phase][peer][direction] += 1
        use_a = phase == "survivor" or (direction == "outbound" and path_mode == "split")
        if gateway != ("a" if use_a else "b"):
            raise ValueError(f"unexpected {direction} gateway")
        if direction == "inbound":
            first.setdefault((phase, peer), stamp)
            last[phase, peer] = stamp

        if records:
            # A retry can legitimately cross restoration, but cannot
            # establish that the follow-up status exchange occurred.
            fingerprint = sha256(data).digest()
            fresh = fingerprint not in prior_payloads
            # Allow genuine repeats across gateways, but a reflected
            # request or another light's payload cannot stand in for one.
            source = peer, direction
            owner = prior_payloads.setdefault(fingerprint, source)
            if direction == "inbound" and stamp < ready + MS:
                setup_inbound.add(fingerprint)
            if stamp < start and paired_capture is None:
                return  # Standalone watches may include earlier commissioning.
            encrypted, pairing = _header(data, direction)
            require(pairing is None)
            # Watch teardown can continue past completed_ms. Keep those
            # packets in freshness history, then check each pair in full.
            if controls:
                i = 0 if phase == "survivor" else 2
                if controls[i]["started_ms"] <= stamp // MS <= controls[i+1]["completed_ms"]:
                    add_control(stamp, peer, direction, data, pairing,
                                encrypted and fresh and fingerprint not in paired_payloads)
            if not encrypted or stamp < start + MS or fingerprint in paired_payloads or owner != source:
                return
            if (stamp < ready or phase == "restored") and not fresh:
                return
            # Session IDs are directional and scoped to a peer. Compare
            # each direction only within the watch, never across a restart.
            session = peer, data[1:3]
            if phase == "survivor" and direction == "outbound":
                # A delayed setup retry or later controller invocation
                # cannot establish outbound progress during the watch.
                if (fresh and stamp < records[1]["completed_ms"] * MS
                        and session in setup_sent and setup_sent[session] < setup_last_reply.get(peer, 0)):
                    survivor_out.add(peer)
                return
            if stamp < ready or phase == "restored":
                key = phase, peer
                if direction == "outbound":
                    requests.setdefault(key, stamp)
                    if phase == "before":
                        setup_sent.setdefault(session, stamp)
                elif key in requests and requests[key] < stamp:
                    if phase == "restored":
                        restored.add(peer)
                    else:
                        setup_last_reply[peer] = stamp
                        sessions.add(session)
                return
            # A late retry of subscription setup can traverse both gateways
            # without any post-readiness report from the device.
            if (direction != "inbound" or fingerprint in setup_inbound or session not in sessions
                    or stamp >= cut_ns + changes[peer]["change_after_cut_ns"]):
                return
            if phase == "survivor":
                survivor.add(peer)
        if direction == "outbound":
            return

        # The file is time ordered. Use the oldest still eligible transmission
        # so a second repeat can match a later original, never the same one.
        key = peer, data
        if phase == "before" and stamp >= cut_ns - RETRY_NS:
            pending[key].append(stamp)
        elif phase == "survivor" and key in pending:
            prior = pending[key]
            while prior and stamp - prior[0] > RETRY_NS:
                prior.popleft()
            if prior:
                prior.popleft()
                retries[peer] += 1
            if not prior:
                del pending[key]

    summary = verify_ports(stream, controller, always_on, sleepy, macs=macs,
                           require_return=True, observe=observe, observe_frame=check_frame)
    if bracket and not (before_watch and after_controls):
        raise ValueError("capture must bracket the watch and final control")
    for phase in counts.values():
        if any(not traffic["inbound"] or not traffic["outbound"] for traffic in phase.values()):
            raise ValueError("both peers need bidirectional traffic in each phase")
    if require_retries and not all(retries.values()):
        raise ValueError("missing cross-gateway payload repeat for a peer")

    delays, gaps = {}, {}
    for event, stamp, previous, current in (("cut", cut_ns, "before", "survivor"),
                                             ("restore", restore_ns, "survivor", "restored")):
        delays[event] = {peer: first[current, peer] - stamp for peer in PEERS}
        gaps[event] = {peer: first[current, peer] - last[previous, peer] for peer in PEERS}
    result = dict(path_mode=path_mode, controller_port=summary["controller_port"], peer_port=summary["peer_port"],
                  phases=counts, retries=retries, first_inbound_ns=delays, inbound_gap_ns=gaps)
    if records:
        require(summary["controller_port"] == records[0]["port"] and
                survivor == survivor_out == restored == set(PEERS))
        result["transport"] = records[0]["transport"]
        result["watch"] = changes
        result["paired_capture_verified"] = paired_capture is not None
        if controls:
            result["controls"] = finish_controls()
    return result


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False, formatter_class=RawDescriptionHelpFormatter)
    parser.add_argument("capture")
    for role in ("controller", "always_on", "sleepy"):
        parser.add_argument(role, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("CONTROLLER_MAC", "A_MAC", "B_MAC"))
    parser.add_argument("--cut-ns", type=int, required=True)
    parser.add_argument("--restore-ns", type=int, required=True)
    parser.add_argument("--path-mode", choices=("split", "symmetric"), default="split")
    parser.add_argument("--require-retries", action="store_true")
    parser.add_argument("--watch-log")
    parser.add_argument("--control-log")
    parser.add_argument("--paired-commands")
    parser.add_argument("--paired-capture")
    parser.add_argument("--paired-path", nargs=2, choices=("a", "b"))
    args = vars(parser.parse_args())
    try:
        for name in ("watch_log", "control_log"):
            if args[name] is not None:
                with open(args[name], encoding="utf-8") as log:
                    args[name] = log.read()
        with ExitStack() as stack:
            if args["paired_commands"] is not None:
                with open(args["paired_commands"], encoding="utf-8") as log:
                    args["paired_commands"] = log.read()
            if args["paired_capture"] is not None:
                args["paired_capture"] = stack.enter_context(open(args["paired_capture"], "rb"))
            stream = stack.enter_context(open(args.pop("capture"), "rb"))
            result = verify(stream, **args)
    except (OSError, UnicodeError):
        parser.exit(2, "Cannot read capture or watch log\n")
    except ValueError as error:
        parser.exit(2, f"Handoff check failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
