"""Exercise paired group evidence using real IPC commands and synthetic gateway counts."""
from copy import deepcopy
from ipaddress import IPv6Address
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from matter_group_wire import verify_handoff


before, second = json.load(sys.stdin)
roles = ("always_on", "sleepy")
directions = ("outbound", "inbound")
for evidence in (before, second):
    paths = evidence["result"]["gateways"]
    for role in roles:
        assert paths["a"][role]["outbound"] > 0 and paths["b"][role]["outbound"] == 0
        assert paths["b"][role]["inbound"] > 0 and paths["a"][role]["inbound"] == 0


def reroute(evidence, survivor, departed):
    # Preserve the real per-light datagram totals and both original split records.
    copied = deepcopy(evidence)
    paths = copied["result"]["gateways"]
    for role in roles:
        for direction in directions:
            paths[survivor][role][direction] += paths[departed][role][direction]
            paths[departed][role][direction] = 0
    return copied


def reject(left, right, survivor):
    try:
        verify_handoff(left, right, survivor)
    except ValueError:
        return
    raise AssertionError("inconsistent group handoff accepted")


def different_hex(text):
    return ("0" if text[0] != "0" else "1") + text[1:]


for survivor, departed in (("a", "b"), ("b", "a")):
    after = reroute(second, survivor, departed)
    verify_handoff(before, after, survivor)
    reject(before, second, survivor)
    reject(before, after, departed)
    reject(before, after, "unknown")
    reject(reroute(before, survivor, departed), after, survivor)
    for role in roles:
        for direction in directions:
            # An otherwise empty departed path needs just one observed packet before.
            sparse = reroute(before, survivor, departed)
            paths = sparse["result"]["gateways"]
            paths[survivor][role][direction] -= 1
            paths[departed][role][direction] = 1
            verify_handoff(sparse, after, survivor)
            # The survivor must carry both directions for both peers after.
            missing = deepcopy(after)
            missing["result"]["gateways"][survivor][role][direction] = 0
            reject(before, missing, survivor)
            leaked = deepcopy(after)
            leaked["result"]["gateways"][departed][role][direction] = 1
            reject(before, leaked, survivor)

    first, last = before["row"], after["row"]
    for field, value in (("binding", different_hex(last["binding"])),
                         ("fabric", different_hex(last["fabric"])),
                         ("port", 5551 if last["port"] != 5551 else 5552),
                         ("group", str(IPv6Address(int(IPv6Address(last["group"])) ^ (1 << 32)))),
                         ("group_sha256", first["group_sha256"]), ("transport", "node-udp6"),
                         ("action", first["action"])):
        changed = deepcopy(after)
        changed["row"][field] = value
        if field in ("action", "transport"):
            changed["result"][field] = value
        if field == "action":
            changed["row"]["states"] = deepcopy(first["states"])
        reject(before, changed, survivor)
    changed = deepcopy(after)
    changed["result"]["vlan_sha256"] = different_hex(after["result"]["vlan_sha256"])
    reject(before, changed, survivor)

    # Shift the entire window so all internal timing remains consistent.
    for gap in (-1, 0, 1):
        shifted = deepcopy(after)
        window = shifted["row"]
        delta = first["completed_ms"] + gap - last["started_ms"]
        for field in ("started_ms", "invoked_ms", "completed_ms"):
            window[field] += delta
        window["changed_ms"] = [t + delta for t in window["changed_ms"]]
        if gap > 0:
            verify_handoff(before, shifted, survivor)
        else:
            reject(before, shifted, survivor)

print("PASS  paired IPC group commands with synthetic handoff to either sole survivor")
