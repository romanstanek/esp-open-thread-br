"""Replay one planned handoff offline. A pass never authorizes live shutdown.

Input is a JSON object with departing and survivor board names, an absolute
deadline_ms and samples on one monotonic millisecond clock. Sample zero is
preflight, sample one confirms steering with unchanged counters, and at least two
subsequent samples close one independent probe interval each. Every sample:

  at_ms, nodes (board names and "peer" -> [role, rloc16, partition]),
  elections (cumulative observed election events since preflight),
  routes (exact peer fc00::/7 map of rloc16 -> low or med),
  selected (peer's destination border RLOC16), gateway (host board name),
  requests, replies, denied (survivor counters), expiries (peer direct retries).

Use four lowercase hex digits for router locators. Each probe interval also
has a probe object with seq, sent_ms, reply_seq and received_ms from an
independent host echo trace to this peer. Use one isolated probe stream.
Snapshots cannot authenticate the capture or rule out unobserved changes.
"""
import argparse
import json
from pathlib import Path
import re

BOARDS = {"s3", "waveshare", "mp10", "p4"}
COUNTERS = ("requests", "replies", "denied", "expiries")
FIELDS = {"at_ms", "nodes", "elections", "routes", "selected", "gateway", *COUNTERS}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def uint(value, bits=32):
    require(type(value) is int and 0 <= value < 1 << bits, "invalid unsigned integer")
    return value


def identities(nodes, pair):
    require(isinstance(nodes, dict) and set(nodes) == pair | {"peer"}, "need both routers and peer")
    locators, partitions = set(), set()
    leaders = 0
    for node in nodes.values():
        require(isinstance(node, list) and len(node) == 3, "invalid identity")
        role, locator, partition = node
        require(role in ("router", "leader"), "ineligible role")
        leaders += role == "leader"
        require(isinstance(locator, str) and re.fullmatch("[0-9a-f]{4}", locator)
                and int(locator, 16) < 0xfc00 and not int(locator, 16) & 0x3ff, "invalid router locator")
        locators.add(locator)
        partitions.add(uint(partition))
    require(len(locators) == 3 and len(partitions) == 1 and leaders <= 1, "inconsistent topology")


def check(trial):
    require(isinstance(trial, dict) and set(trial) == {"departing", "survivor", "deadline_ms", "samples"},
            "invalid trial fields")
    old, new = trial["departing"], trial["survivor"]
    require(all(isinstance(b, str) and b in BOARDS for b in (old, new)) and old != new, "invalid pair")
    deadline = uint(trial["deadline_ms"], 64)
    samples = trial["samples"]
    require(isinstance(samples, list) and len(samples) >= 4, "need preflight, steering and two probe intervals")
    previous = -1
    sequence = None
    for i, row in enumerate(samples):
        expected = FIELDS if i < 2 else FIELDS | {"probe"}
        require(isinstance(row, dict) and set(row) == expected, "invalid sample fields")
        now = uint(row["at_ms"], 64)
        require(previous < now < deadline, "unordered or expired sample")
        nodes = row["nodes"]
        identities(nodes, {old, new})
        require(nodes == samples[0]["nodes"] and uint(row["elections"]) == 0, "identity change or election")
        departing, survivor = nodes[old][1], nodes[new][1]
        routes = {departing: "low" if i else "med", survivor: "med"}
        require(row["routes"] == routes, "incorrect peer route preferences")
        require(row["selected"] == (survivor if i else departing)
                and row["gateway"] == (new if i else old), "incomplete peer or gateway handoff")
        counters = tuple(uint(row[key]) for key in COUNTERS)
        if i:
            req, rep, denied, retries = (x - y for x, y in zip(counters, last))
            require(req >= 0 and rep >= 0 and denied == retries == 0, "reset, denial or retry expiry")
        if i == 1:
            require(req == rep == 0, "unexpected survivor traffic before first probe")
        if i >= 2:
            require(req == rep == 1, "need one survivor request and reply")
            probe = row["probe"]
            require(isinstance(probe, dict) and set(probe) == {"seq", "sent_ms", "reply_seq", "received_ms"},
                    "missing independent probe evidence")
            seq = uint(probe["seq"], 16)
            require(seq == uint(probe["reply_seq"], 16) and (sequence is None or seq == sequence + 1),
                    "missing, repeated or unmatched reply")
            require(previous < uint(probe["sent_ms"], 64) < uint(probe["received_ms"], 64) <= now,
                    "probe outside interval")
            sequence = seq
        previous, last = now, counters
    return {"departing": old, "survivor": new, "verified_intervals": len(samples) - 2,
            "elapsed_ms": previous - samples[0]["at_ms"]}


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate field")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("trial", type=Path)
    args = parser.parse_args()
    try:
        result = check(json.loads(args.trial.read_text(), object_pairs_hook=unique))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
