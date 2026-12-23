#!/usr/bin/env python3
"""Replay a two-peer Matter UDP handoff on one controller-side Ethernet tap.

python3 tools/matter_handoff.py CAPTURE CONTROLLER ALWAYS_ON SLEEPY
    --macs CONTROLLER_MAC A_MAC B_MAC --cut-ns CUT --restore-ns RESTORE
    [--require-retries]

Use a continuous, full classic Ethernet pcap after checksum offload. Supply
independently verified MACs in colon notation and event times in Unix
nanoseconds on the tap clock. All outbound traffic must use A. Inbound
traffic must use B before the cut, A until restoration and B afterwards.
Matching packets tied with an event are ambiguous and rejected.

first_inbound_ns measures event to next inbound datagram. inbound_gap_ns
measures the interval between inbound datagrams straddling each event.
These include any quiet time. A report can arrive without a request.
Retries count one-to-one exact UDP payload repeats across the cut within
30 seconds per peer. --require-retries needs one or more for each peer.
Opaque bytes cannot establish encryption, application delivery, the reason
for a repeat, or whether any device re-paired.
"""
from argparse import RawDescriptionHelpFormatter
from collections import defaultdict, deque
from ipaddress import IPv6Address
import json

from matter_ports import PrivateParser, verify as verify_ports


RETRY_NS = 30 * 10**9
PHASES = ("before", "survivor", "restored")


def verify(stream, controller, always_on, sleepy, macs, cut_ns, restore_ns, *, require_retries=False):
    """Check a single capture and return counts and relative timing without addresses."""
    if type(cut_ns) is not int or type(restore_ns) is not int or not 0 < cut_ns < restore_ns:
        raise ValueError("expected increasing cut and restoration timestamps")
    if not isinstance(macs, (tuple, list)) or len(macs) != 3:
        raise ValueError("expected controller and two gateway MAC addresses")
    if not all(isinstance(ip, IPv6Address) for ip in (controller, always_on, sleepy)):
        raise ValueError("expected IPv6 endpoints")

    peers = ("always_on", "sleepy")
    counts = {phase: {peer: dict(inbound=0, outbound=0) for peer in peers} for phase in PHASES}
    first, last = {}, {}
    retries = dict.fromkeys(peers, 0)
    pending = defaultdict(deque)

    def observe(stamp, peer, direction, gateway, data):
        if stamp in (cut_ns, restore_ns) or not data:
            raise ValueError("ambiguous handoff timestamp or empty UDP payload")
        phase = "before" if stamp < cut_ns else "survivor" if stamp < restore_ns else "restored"
        counts[phase][peer][direction] += 1
        if direction == "outbound":
            if gateway != "a":
                raise ValueError("unexpected outbound gateway")
            return
        if gateway != ("a" if phase == "survivor" else "b"):
            raise ValueError("unexpected inbound gateway")
        first.setdefault((phase, peer), stamp)
        last[phase, peer] = stamp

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
                           require_return=True, observe=observe)
    for phase in counts.values():
        if any(not traffic["inbound"] or not traffic["outbound"] for traffic in phase.values()):
            raise ValueError("both peers need bidirectional traffic in each phase")
    if require_retries and not all(retries.values()):
        raise ValueError("missing cross-gateway payload repeat for a peer")

    delays, gaps = {}, {}
    for event, stamp, previous, current in (("cut", cut_ns, "before", "survivor"),
                                             ("restore", restore_ns, "survivor", "restored")):
        delays[event] = {peer: first[current, peer] - stamp for peer in peers}
        gaps[event] = {peer: first[current, peer] - last[previous, peer] for peer in peers}
    return dict(controller_port=summary["controller_port"], peer_port=summary["peer_port"],
                phases=counts, retries=retries, first_inbound_ns=delays, inbound_gap_ns=gaps)


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False, formatter_class=RawDescriptionHelpFormatter)
    parser.add_argument("capture")
    for role in ("controller", "always_on", "sleepy"):
        parser.add_argument(role, type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("CONTROLLER_MAC", "A_MAC", "B_MAC"))
    parser.add_argument("--cut-ns", type=int, required=True)
    parser.add_argument("--restore-ns", type=int, required=True)
    parser.add_argument("--require-retries", action="store_true")
    args = vars(parser.parse_args())
    try:
        with open(args.pop("capture"), "rb") as stream:
            result = verify(stream, **args)
    except OSError:
        parser.exit(2, "Cannot read capture\n")
    except ValueError as error:
        parser.exit(2, f"Handoff check failed: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
