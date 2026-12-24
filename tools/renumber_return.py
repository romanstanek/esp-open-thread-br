"""Replay a separate automatic power-return capture after OLD expired.

Router identities are ordered A (returning), B (survivor). Report only
relative times and labels. Route observations do not prove delivery.
"""
from bisect import bisect_right
from ipaddress import IPv6Network

from renumber_cut import SECOND, check_peer_routes, event_window, ns, require, route_frames, run_cli, sampler


def power_window(events):
    return event_window(events, ["baseline", "power-begin", "power-end", "final-check"])


def analyze(stream, old, new, events, macs, routers, host_mac=None, *, old_peer=None, new_peer=None):
    sampler["validate_pair"](old, new)
    require("interface_index" in old[0], "missing route interface index")
    times = list(map(ns, old))
    begin, end, final = power_window(events)
    require(times[0] < begin < end < final <= times[-1], "unbracketed power window")
    prefixes = [IPv6Network(side[0]["prefix"]) for side in (old, new)]
    checked = check_peer_routes(stream, prefixes, old_peer, new_peer, host_mac, times[0])
    history = {"A": [], "B": []}
    first = last = None
    for stamp, owner, prefix, life in route_frames(
            stream, *prefixes, macs, routers, 0, lambda t: t < begin, host_mac):
        if first is None:
            first = stamp
        last = stamp
        if owner is None:
            continue
        require(prefix == "new" and life > 300, "unexpected retirement or revived OLD")
        if not times[0] <= stamp <= times[-1]:
            continue
        entries = history[owner]
        expires = stamp + life * SECOND
        require(not entries or entries[-1][0] != stamp or entries[-1][1] == expires,
                "conflicting simultaneous lifetimes")
        entries.append((stamp, expires))

    before = [t for t, _ in history["B"] if times[0] < t < begin]
    require(before and any(before[0] < t < begin for t in times), "missing survivor baseline")
    require(first <= times[0] and last >= times[-1], "capture does not span route sampling")
    after = {}
    for owner, entries in history.items():
        post = [t for t, _ in entries if end <= t]
        require(post and post[0] + 10 * SECOND <= final, "missing post-return observation")
        after[owner] = post[0] - begin

    hops = dict(zip(map(str, routers), ("A", "B")))
    failures = {}
    for i, stamp in enumerate(times):
        offset = stamp - begin
        require(all(h in hops for h in old[i]["gateways"] + new[i]["gateways"]), "unexpected next hop")
        if old[i]["gateways"]:
            failures.setdefault("old_present", offset)
        if not new[i]["gateways"]:
            failures.setdefault("new_absent", offset)
        for hop in new[i]["gateways"]:
            owner = hops[hop]
            entries = history[owner]
            require(owner != "A" or entries[0][0] != stamp, "ambiguous first advertisement and selection")
            j = bisect_right(entries, (stamp, float("inf")))
            if not j and owner == "A":
                failures.setdefault("premature_A", offset)
            if j and stamp >= entries[j-1][1]:
                failures.setdefault("expired_" + owner, offset)

    # Advertisements can lapse and resume between polls. A subsequent
    # refresh does not erase an earlier break in the live NEW lifetimes.
    deadlines = {}
    for stamp, name, expiry in sorted((t, name, expiry) for name, entries in history.items()
                                      for t, expiry in entries):
        if deadlines and max(deadlines.values()) < stamp:
            failures.setdefault("new_lapsed", max(deadlines.values()) - begin)
        deadlines[name] = expiry
    if max(deadlines.values()) <= times[-1]:
        failures.setdefault("new_lapsed", max(deadlines.values()) - begin)
    return dict(stale=bool(failures), peer_routes_checked=checked, first_failure_ns=failures, power_window_ns=end - begin,
                first_post_window_new_ns=after, samples=len(times),
                observed_after_both_ns=times[-1] - begin - max(after.values()))


if __name__ == "__main__":
    raise SystemExit(run_cli(analyze, __doc__))
