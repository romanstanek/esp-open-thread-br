"""Synthetic paired survivor, peer MAC and ping captures."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from peer_retries import correlate

PING = "PING6(56=40+8+8 bytes) fd00::1 --> fd01::2"
LOG = """1 w router 1 requests=9 replies=6 denied=0
reset 2
3 m router 1 requests=9 replies=6 denied=0
4 m router 1 requests=10 replies=6 denied=0
5 m router 1 requests=11 replies=6 denied=0
6 m router 1 requests=12 replies=7 denied=0
"""
FAILURE = """open-br> I(3001) OPENTHREAD:[N] MeshForwarder-: Failed to send IPv6 ICMP6 msg, len:56, chksum:1234, ecn:no, to:0x4000, sec:yes, error:NoAck, prio:normal
I(3002) OPENTHREAD:[N] MeshForwarder-:     src:[fd01:0:0:0:0:0:0:2]
I(3002) OPENTHREAD:[N] MeshForwarder-:     dst:[fd00::1]

"""


def poll(t, value):
    return f"{t}.001 ot counters mac\nTxDirectMaxRetryExpiry: {value}\nDone\n"


PEER = poll(1, 6) + poll(3, 6) + FAILURE + poll(4, 7) + FAILURE + poll(5, 8) + poll(6, 8)


def check(peer=PEER, log=LOG, ping=PING):
    return correlate(log.splitlines(), peer.splitlines(), ping)


assert check() == dict(direction="w->m", requests_before_reply_sample=2,
                       direct_retry_expiries=2, matching_icmp6_noacks=2, next_hop="0x4000")
for change in (
    dict(peer=PEER.replace("4.001", "4.080")),
    dict(peer=PEER.replace("4.001", "3.999")),
    dict(peer=PEER.replace(poll(4, 7), "")),
    dict(peer=PEER.replace(poll(4, 7), poll(4, 0))),
    dict(peer=PEER.replace(poll(6, 8), poll(6, 9))),
    dict(peer=PEER.replace("Done", "", 1)),
    dict(peer=PEER.replace("Done", "TxDirectMaxRetryExpiry: 6\nDone", 1)),
    dict(peer=PEER.replace("0x4000", "0x8000", 1)),
    dict(peer=PEER.replace("len:56", "len:64")),
    dict(peer=PEER.replace("NoAck", "Abort")),
    dict(peer=PEER.replace(FAILURE, "", 1)),
    dict(peer=PEER.replace(FAILURE, FAILURE * 2, 1)),
    dict(peer=PEER.replace("fd00::1", "fd00::9")),
    dict(peer=PEER.replace(poll(6, 8), FAILURE + poll(6, 8))),
    dict(log=LOG.replace("requests=10", "requests=11")),
    dict(log=LOG.replace("replies=7 denied=0", "replies=7 denied=1")),
    dict(ping=PING.replace("fd01::2", "fd01::9")),
    dict(ping=PING.replace("8+8", "8+9")),
):
    try:
        check(**change)
    except ValueError:
        continue
    raise AssertionError("accepted ambiguous trace")
print("PASS  paired peer retry deltas and ICMP6 NoAck next hops match reverse ping endpoints")


def detailed(t, expiry, tx, ack):
    counters = (f"TxTotal: {tx+4}\nTxAckRequested: {tx}\nTxAcked: {ack}\nTxRetry: 0\n"
                "TxErrBusyChannel: 0\nTxErrAbort: 0\nTxIndirectMaxRetryExpiry: 0\nTxErrCca: 0\n")
    return poll(t, expiry).replace("Done", counters + "Done")


baseline = detailed(3, 6, 10, 10)
first = detailed(4, 7, 11, 10)
last = detailed(6, 8, 14, 12)
trace = baseline + FAILURE + first + FAILURE + detailed(5, 8, 13, 11) + last
verified = correlate(LOG.splitlines(), trace.splitlines(), PING, require_mac=True)
assert verified == dict(check(), ack_requested=4, acked=2, ack_gap=2)
for bad in [PEER, trace.replace(first, detailed(4, 7, 11, 11)),
            trace.replace(last, detailed(6, 8, 13, 11)),
            trace.replace("TxTotal: 14", "TxTotal: 7"),
            trace.replace("TxAckRequested: 11", "TxAckRequested: 8"),
            *(trace.replace(last, last.replace(k + ": 0", k + ": 1"))
              for k in ("TxErrCca", "TxErrBusyChannel", "TxErrAbort", "TxIndirectMaxRetryExpiry"))]:
    try:
        correlate(LOG.splitlines(), bad.splitlines(), PING, require_mac=True)
    except ValueError:
        continue
    raise AssertionError("accepted inconsistent MAC evidence")
print("PASS  ACK gaps corroborate direct NoAck events even when offloaded TxRetry stays zero")
