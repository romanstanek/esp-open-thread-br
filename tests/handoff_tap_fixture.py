"""Synthetic UTC tap for a 1 Hz handoff_trial small ping train."""
from datetime import datetime, timezone
from ipaddress import IPv6Network
from pathlib import Path
from runpy import run_path
from struct import pack

from route_expiry_packets import ra_frame, rio_option
from handoff_preflight import scan


_wire = run_path(str(Path(__file__).with_name("leader_trial.py")))
_midnight = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
INVENTORY = {
    "host": _wire["MACS"][0],
    "routers": {label: {"mac": f"02:00:00:00:00:{i:02x}", "link_local": f"fe80::{i:x}"}
                for i, label in enumerate("swmp", 10)},
}


def make_tap(ping, old, new, *, staged=False, zero_ms=None, large=None, switch_seq=10, preflight_days=0,
             other=None, after=None, updates=((11000, 3),)):
    """Send an optional MTU preflight via old, then switch both small echo paths."""
    trial = scan(ping, 8)
    prefix = IPv6Network((trial.pair[1], 64), strict=False)
    routers = INVENTORY["routers"]
    macs = {k: bytes.fromhex(routers[k]["mac"].replace(":", "")) for k in (old, new)}
    first = min(trial.sends_us)
    start_us = (_midnight - first) * 1_000_000 + trial.sends_us[first]
    if zero_ms is None:
        zero_ms = 22200 if staged else 8200
    rows = {}

    def train(log, size, origin, ident, switch):
        for seq in range(log.sent):
            # Only a missing reply needs a send time inferred from the 1 Hz cadence.
            send = origin + log.sends_us[seq] if seq in log.sends_us else start_us + seq * 1_000_000
            opts = dict(host=log.pair[0], peer=log.pair[1], gateway=macs[old if seq < switch else new],
                        data=pack("!II", *divmod(send, 1_000_000)) + bytes(size - 8), ident=ident)
            rows[ident, seq, False] = send * 1000, _wire["echo"](seq, **opts)
            if seq in log.rtts_ms:
                arrival = send + round(log.rtts_ms[seq] * 1000)
                rows[ident, seq, True] = arrival * 1000, _wire["echo"](seq, True, hops=log.hop_limits[seq], **opts)

    first_us = start_us
    if large is not None:
        full = scan(large, 1232, preflight=True)
        # The preflight may have begun on the preceding UTC date.
        first_us = start_us - (start_us - full.sends_us[0]) % 86_400_000_000
        train(full, 1232, first_us - full.sends_us[0] + preflight_days * 86_400_000_000, _wire["IDENT"] + 1, full.sent)
    train(trial, 8, _midnight * 1_000_000, _wire["IDENT"], switch_seq)
    if other is not None:
        train(scan(other, 8), 8, _midnight * 1_000_000, _wire["IDENT"] + 2, 0)
    if after is not None:
        train(scan(after, 1232, preflight=True), 1232, _midnight * 1_000_000, _wire["IDENT"] + 3, 0)
    for lifetime, stamp in ((1800, first_us - 1_000_000), (0, start_us + zero_ms * 1000)):
        ra = ra_frame(src=routers[old]["link_local"], src_mac=macs[old],
                      options=[rio_option(prefix, lifetime)])
        rows["ra", lifetime] = stamp * 1000, ra
    if staged:
        for index, (ms, prf) in enumerate(updates):
            ra = ra_frame(src=routers[old]["link_local"], src_mac=macs[old],
                          options=[rio_option(prefix, 1800, prf=prf)])
            rows["refresh", index] = (start_us + ms * 1000) * 1000, ra
    return _wire["pcap"](rows)
