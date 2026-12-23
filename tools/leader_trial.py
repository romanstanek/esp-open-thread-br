"""Replay one continuous 1 Hz Ethernet capture of replacement-leader loss.

Use the host, survivor B and departing A MACs in that order. Supply steer
write, physical power edge and clear write times in Unix nanoseconds on the
tap clock. Counts and timings describe observed ICMP traffic only. Verify
power, roles, preferences, partitions, capture drops and clock uncertainty
independently. See docs/replacement-leader.md for the complete procedure.
"""
from ipaddress import IPv6Address
import json

from leader_wire import packets
from matter_ports import PrivateParser


def verify(stream, host, peer, macs, steer_ns, cut_ns, clear_ns):
    markers = steer_ns, cut_ns, clear_ns
    if not all(type(t) is int for t in markers) or not 0 < steer_ns < cut_ns < clear_ns:
        raise ValueError("invalid trial marker order")
    # The packet reader validates a single contiguous request sequence and
    # matches data and identifiers. Keep send order even when replies reorder.
    sent, received = {}, {}
    previous = None
    size = None
    first_a = None
    for stamp, kind, _, sequence, payload in packets(stream, host, peer, macs):
        if stamp in markers:
            raise ValueError("ambiguous packet time at a marker")
        if kind == "request":
            if previous is not None and not 750_000_000 <= stamp - previous <= 1_250_000_000:
                raise ValueError("expected uninterrupted one-second sends")
            previous = stamp
            if size is None:
                size = len(payload)
            if len(payload) != size:
                raise ValueError("payload size changed")
            sent[sequence] = stamp
            continue
        if kind == "A":
            if sent[sequence] <= steer_ns or stamp >= cut_ns:
                raise ValueError("A returned a probe outside the steered interval")
            if first_a is None:
                first_a = stamp
        elif first_a is not None and stamp < cut_ns:
            raise ValueError("return path changed back to B before power loss")
        received[sequence] = stamp

    before = [s for s in sent if sent[s] < cut_ns]
    during = [s for s in sent if cut_ns < sent[s] < clear_ns]
    after = [s for s in sent if sent[s] > clear_ns]
    if any(received.get(s, cut_ns) >= cut_ns for s in before):
        raise ValueError("a pre-cut probe was lost or remained outstanding at the cut")
    if sum(received[s] < steer_ns for s in before) < 3 or first_a is None:
        raise ValueError("need three baseline returns and a verified return through A")
    if len(during) < 5:
        raise ValueError("fewer than five probes between power loss and rollback")
    if len(after) < 6 or any(s not in received for s in after[-6:]):
        raise ValueError("capture must end with six successful post-clear probes")

    # Identify the first complete six-request run by send order. Its first
    # reply can arrive after another reply in that run.
    run = 0
    for i, seq in enumerate(after):
        run = run + 1 if seq in received else 0
        if run == 6:
            sustained = received[after[i - 5]]
            break
    return dict(requests=len(sent), replies=len(received), missing=len(sent) - len(received),
                payload_bytes=size, first_a_before_cut_ns=cut_ns - first_a,
                first_b_after_cut_ns=min(received[s] for s in during + after if s in received) - cut_ns,
                sustained_after_cut_ns=sustained - cut_ns, post_cut_before_clear=len(during),
                late_pre_clear_replies=sum(received.get(s, 0) > clear_ns for s in during),
                missing_before_clear=sum(s not in received for s in during),
                missing_after_clear=sum(s not in received for s in after))


def main():
    parser = PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("capture")
    parser.add_argument("host", type=IPv6Address)
    parser.add_argument("peer", type=IPv6Address)
    parser.add_argument("--macs", nargs=3, required=True, metavar=("HOST_MAC", "B_MAC", "A_MAC"))
    for event in ("steer", "cut", "clear"):
        parser.add_argument(f"--{event}-ns", type=int, required=True)
    args = vars(parser.parse_args())
    try:
        with open(args.pop("capture"), "rb") as stream:
            result = verify(stream, **args)
    except OSError:
        parser.exit(2, "Cannot read trial capture\n")
    except ValueError as error:
        parser.exit(2, f"Invalid trial evidence: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
