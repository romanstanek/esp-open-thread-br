"""Check per-message Nexus forwarding against an uninstrumented relay trial."""
from collections import Counter
import re


def check(stock, traced, restore, routers, rows, *, steering_trial=False, steered=False, managed=False):
    original, alternate, relay = routers
    plain = [line for line in traced.splitlines() if not line.startswith(("forward ", "finish "))]
    if plain != stock.splitlines():
        raise ValueError("instrumentation changed the control observations")
    sources = re.findall(r"^source peer=([0-9a-f]{4})$", stock, re.M)
    if len(sources) != 1 or sources[0] in routers or int(sources[0], 16) not in range(0, 0xfc00, 1024):
        raise ValueError("invalid peer locator")
    peer = sources[0]
    actual = [line for line in traced.splitlines() if line.startswith(
        ("source ", "forward ", "finish ", "relay probe=", "hop ", "restore both "))]
    expected = [f"source peer={peer}"]
    history, outcomes = [], Counter()
    for i, (probe, lookup) in enumerate(rows, 1):
        if i == restore:
            expected.append(f"restore both probe={i}")
        fields = dict(item.split("=") for item in probe.split()[1:])
        dest = alternate if steered else fields["dest"]
        if managed and int(fields["original_reply"]) and dest == alternate and fields["after"] == original:
            dest = original
            outcomes["in_flight_switch"] += 1
        path = lookup.split("=")[-1]
        begin = len(expected)
        # On ingress OpenThread clears a route pointing back to the sender.
        # The reachability check runs immediately after loop resolution.
        ingress = f"forward id={i} node={relay} from={peer} dest={dest}"
        done = f"finish id={i} node={relay}"
        if path == "direct":
            status = "NoAck" if dest == original and i < restore else "OK"
            delivered = int(fields["reply"]) or int(fields["original_reply"])
            if delivered != (i if status == "OK" else 0):
                raise ValueError("direct transmission and gateway receipt disagree")
            expected.extend([f"{ingress} prior={dest} next={dest} result=OK",
                             f"{done} mac={dest} result={status}"])
            outcomes[status] += 1
        elif path == "alternate":
            # After the alternate clears a loop, the relay can send
            # another reply there before learning that route is gone.
            rejection = f"forward id={i} node={alternate} from={relay} dest={dest}"
            absent = f"{rejection} prior=fffe next=fffe result=NoRoute"
            cleared = (managed and steering_trial and i == restore + 1 and outcomes["alternate_loop"]
                       and absent in actual)
            expected.extend([f"{ingress} prior={alternate} next={alternate} result=OK",
                             absent if cleared else f"{rejection} prior={relay} next=fffe result=NoRoute",
                             f"{done} mac={alternate} result=OK"])
            outcomes["alternate_absent" if cleared else "alternate_loop"] += 1
        else:
            prior = peer if path == "peer" else "fffe"
            # A route can appear between the pre-request lookup and relay
            # ingress. Require the actual loop rejection for that transition.
            if (steering_trial and path == "none" and
                    f"{ingress} prior={peer} next=fffe result=NoRoute" in actual):
                prior = peer
                outcomes["route_appeared"] += 1
            expected.append(f"{ingress} prior={prior} next=fffe result=NoRoute")
            outcomes["relay_loop" if prior == peer else "no_route"] += 1
        expected.extend([probe, lookup])
        history.append(expected[begin:])
    if actual != expected:
        index = next((j for j, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                     min(len(actual), len(expected)))
        raise ValueError(f"relay trace mismatch at {index} got {actual[index:index+1]} expected {expected[index:index+1]}")
    return history, outcomes


def negative_controls(stock, traced, restore, routers, rows):
    """Corrupt actual observations while retaining the same gateway counters."""
    first = next(line for line in traced.splitlines() if line.startswith("finish id=1 "))
    for bad in (traced.replace(first, ""),
                traced.replace(first, first + "\n" + first),
                traced.replace(first, first.replace("id=1 ", "id=2 ")),
                traced.replace(first, first.replace("mac=" + routers[0], "mac=" + routers[1])),
                traced.replace(first, first.replace("NoAck", "OK")),
                traced.replace("result=NoRoute", "result=OK"),
                traced.replace(first + "\n", "") + "\n" + first):
        try:
            check(stock, bad, restore, routers, rows)
        except ValueError:
            continue
        raise ValueError("accepted an inconsistent relay trace")
