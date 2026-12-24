"""Classify passive Darwin route observations around a validated cold-start tap.

Samples record netstat completion, events record socket receipt. Neither
is a kernel commit timestamp. A matching add is evidence consistent with
RIO learning, not proof of which input caused the kernel to add a route.
"""
from ipaddress import IPv6Address
from math import ceil, ulp
from pathlib import Path
from runpy import run_path

from route_events import summarize

validate_samples = run_path(str(Path(__file__).with_name("route-expiry.py")))["validate_samples"]
S = 10**9
# Darwin net/route.h: DYNAMIC and MODIFIED describe ICMP redirects.
# Exclude those, REJECT, LLINFO, STATIC, BLACKHOLE, WASCLONED, LOCAL,
# BROADCAST, MULTICAST, CONDEMNED and DEAD.
UNSUITABLE = 0x8 | 0x10 | 0x20 | 0x400 | 0x800 | 0x1000 | 0x20000 | 0xe00000 | 0x02000000 | 0x20000000


def require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent cold-start route observations")


def bounds(row):
    # Unix timestamps were recorded as floating-point seconds. Include
    # rounding of the source, the scale conversion and the final integer.
    value = row["at"]
    stamp = round(value * S)
    margin = ceil(ulp(value) * S / 2 + ulp(value * S) / 2) + 1
    return stamp - margin, stamp + margin


def analyze(samples, events, peer, router, *, cut_ns, return_ns, rio_lower_ns, rio_upper_ns,
            ping_start_ns, ping_end_ns):
    """Use absolute UTC nanoseconds for edges and the tap's bounded first RIO."""
    require(all(type(t) is int for t in (cut_ns, return_ns, rio_lower_ns, rio_upper_ns,
                                          ping_start_ns, ping_end_ns)) and
            0 < cut_ns < return_ns < rio_lower_ns <= rio_upper_ns < ping_start_ns < ping_end_ns)
    require(isinstance(peer, IPv6Address) and peer.scope_id is None and peer.packed[0] == 0xfd
            and any(peer.packed[8:]) and isinstance(router, IPv6Address) and router.scope_id is None
            and router.packed[:8] == IPv6Address("fe80::").packed[:8] and any(router.packed[8:]))
    require(isinstance(samples, list) and isinstance(events, list))
    try:
        prefix = validate_samples(samples, require_index=True)
        require(peer in prefix and samples[0]["interface"] == "en0")
        summary = summarize(events, samples)
        require(summary["ended"] and summary["interface_index_verified"])
        offsets = [row["at"] - row["elapsed"] for row in events]
        require(max(offsets) - min(offsets) <= 0.1)
        times = [bounds(row) for row in samples]
        reads = [bounds(row) for row in events]
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
        raise ValueError("invalid indexed route or event stream") from None

    require(max(times[0][1], reads[0][1]) < cut_ns and min(times[-1][0], reads[-1][0]) > ping_end_ns)
    left = max(i for i, (_, hi) in enumerate(times) if hi < cut_ns)
    right = next(i for i, (lo, _) in enumerate(times) if lo > ping_end_ns)
    expected = [str(router)]
    require(samples[left]["gateways"] == expected)
    window = range(left, right + 1)
    empty = [i for i in window if not samples[i]["gateways"]]
    result = dict(diagnostic_only=True, state="inconclusive", samples=len(window), empty_samples=len(empty),
                  add_after_rio_lower_ns=None, add_after_rio_upper_ns=None, add_to_ping_ns=None)
    if any(samples[i]["gateways"] not in ([], expected) for i in window):
        return result

    additions, deletions, gets = [], [], []
    for row, (lo, hi) in zip(events[1:-1], reads[1:-1]):
        kind = row["kind"]
        if kind == "heartbeat" or lo > times[right][1]:
            continue
        # Host cache entries for another peer are immaterial to this trial.
        if row["target"] == "host" and row["destination"] != str(peer):
            continue
        # A pre-existing host override can persist invisibly across the
        # whole trial. Prefix snapshots cannot rule out such entries.
        if row["target"] == "host" or (row["target"] == "lookup" and row["destination"] == str(peer)):
            return result
        if hi < times[left][0]:
            continue
        if (row["target"] != "prefix" or row["error"] or not row["interface_match"] or
                row["gateway"] != expected[0] or row["flags"] & UNSUITABLE):
            return result
        if kind == "delete":
            # RTM_DELETE can already have cleared RTF_UP.
            deletions.append((lo, hi))
        elif kind in ("get", "add") and row["flags"] & 3 == 3:
            (gets if kind == "get" else additions).append((lo, hi))
        else:
            return result

    if not empty:
        if not additions and not deletions:
            result["state"] = "retained"
        return result
    # Need one observed disappearance after the cut, including an
    # absence before the earliest RIO. Require a positive snapshot
    # strictly after ADD and before ping, then no further disappearance.
    first, last = empty[0], empty[-1]
    if (len(additions) != 1 or len(deletions) > 1 or last == right or last-first+1 != len(empty)
            or times[first][0] <= cut_ns or times[first][1] >= rio_lower_ns):
        return result
    lo, hi = additions[0]
    if not (max(times[last][1], rio_upper_ns) < lo and hi < times[last+1][0]
            and times[last+1][1] < ping_start_ns):
        return result
    if deletions and not (max(cut_ns, times[first-1][1]) < deletions[0][0]
                          and deletions[0][1] < times[first][0]):
        return result
    absent = deletions[0][0] if deletions else times[first][0]
    if any(start <= hi and end >= absent for start, end in gets):
        return result
    result.update(state="relearned", add_after_rio_lower_ns=lo - rio_upper_ns,
                  add_after_rio_upper_ns=hi - rio_lower_ns, add_to_ping_ns=ping_start_ns - hi)
    return result
