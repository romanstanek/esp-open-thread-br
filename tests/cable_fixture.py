"""Synthetic Ethernet cable-loss pcap and host ping fixture."""
from pathlib import Path
from runpy import run_path

HERE = Path(__file__).resolve().parent
_routes = run_path(str(HERE / "power_routes.py"))
_cut = _routes["fixture"]
HOST, PEER, A, B, MACS, BASE, S, MS, pcap, RA, RB, advertisement = (
    _routes[k] for k in ("HOST", "PEER", "A", "B", "MACS", "BASE", "S", "MS", "pcap",
                         "RA", "RB", "advertisement"))
timeline, ping_log = _cut["timeline"], _cut["ping"]

COUNT = 40
REQUESTS = "A" * 12 + "B" * 18 + "A" * 10
REPLIES = "A" * 10 + "--" + "B" * 18 + "A" * 10
SWAP = str.maketrans("AB", "BA")
DOWN_NS = BASE + 9500 * MS
UP_NS = BASE + 24500 * MS
RETURN_RA_NS = BASE + 26500 * MS


def fixture(size=8, reverse=False, *, return_to_a=True, asymmetric=False, missing_survivor=False,
            return_ra_ns=RETURN_RA_NS, timing=None):
    """Build a 40-probe 1 Hz cable-loss capture (A down at +9.5 s, up at +24.5 s)."""
    if type(size) is not int or size not in (8, 1232):
        raise ValueError("unsupported probe payload size")
    if type(reverse) is not bool:
        raise ValueError("reverse must be bool")
    requests = REQUESTS.translate(SWAP) if reverse else REQUESTS
    replies = REPLIES.translate(SWAP) if reverse else REPLIES
    down_mac, surv_mac = (B, A) if reverse else (A, B)
    macs = (MACS[0], MACS[2], MACS[1]) if reverse else MACS
    routers = (RB, RA) if reverse else (RA, RB)

    if not return_to_a:
        requests = requests[:30] + requests[29] * 10
    if not return_to_a or asymmetric:
        replies = replies[:30] + replies[29] * 10
    if missing_survivor:
        # The request enters the survivor after the host has already
        # switched gateways. Keep the same tap in every loss scenario.
        replies = replies[:15] + "-" + replies[16:]
    rows = timeline(requests, replies, size=size)
    rows["ra_a_init"] = BASE - 2 * S, advertisement(down_mac)
    rows["ra_b_init"] = BASE - S, advertisement(surv_mac)
    rows["ra_a_up"] = return_ra_ns, advertisement(down_mac)

    delays = [None if r == "-" else 25 for r in replies]
    for seq, (tap_ms, host_ms) in (timing or {}).items():
        rows[seq, 1] = BASE + seq * S + round(tap_ms * MS), rows[seq, 1][1]
        delays[seq] = host_ms
    return dict(
        raw=pcap(rows),
        ping=ping_log(size, delays),
        host=HOST,
        peer=PEER,
        macs=macs,
        routers=routers,
        count=COUNT,
        size=size,
        down_ns=DOWN_NS,
        up_ns=UP_NS,
    )
