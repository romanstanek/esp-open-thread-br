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

With --cancelled, use preflight, stale peer at timeout, restored baseline
and at least two survivor probe intervals. Supply automatic, commands and
per-sample peer_ms, gateway_ms, views and rioprf as in FAILOVER-PLAN.md.
This mode checks cancellation only. A new attempt needs new preflight.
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


def cancellation_commands(trial, old, deadline):
    automatic = trial["automatic"]
    settings = {"routeprf", "rioprf"}
    require(isinstance(automatic, dict) and set(automatic) == settings and all(v is True for v in automatic.values()),
            "both original preferences must be known automatic")
    commands = trial["commands"]
    require(isinstance(commands, list) and len(commands) == 4, "expected two demotions and two clears")
    previous = -1
    for index, command in enumerate(commands):
        require(isinstance(command, dict) and set(command) == {"board", "command", "start_ms", "done_ms", "result"}
                and isinstance(command["command"], str) and command["board"] == old and command["result"] == "Done",
                "unconfirmed preference command")
        start, done = uint(command["start_ms"], 64), uint(command["done_ms"], 64)
        require(previous < start < done, "unordered preference commands")
        if index < 2:
            require(done < deadline, "late demotion")
        previous = done
    for start, value in ((0, "low"), (2, "clear")):
        expected = {f"ot br {name} {value}" for name in settings}
        require({cmd["command"] for cmd in commands[start:start + 2]} == expected,
                "missing or unexpected preference command")


def cancelled_sample(trial, i, previous, now):
    # The peer lookup and the host route observation must both be new.
    # A late snapshot timestamp alone cannot establish this.
    old, new = trial["departing"], trial["survivor"]
    commands, samples = trial["commands"], trial["samples"]
    row = samples[i]
    earliest = previous
    if i in (0, 1):
        require(now < commands[2 * i]["start_ms"], "preference change before observation completed")
    if i == 1:
        earliest = trial["deadline_ms"] - 1
    elif i == 2:
        earliest = commands[3]["done_ms"]
    for key in ("peer_ms", "gateway_ms"):
        require(earliest < uint(row[key], 64) <= now, "stale peer or gateway evidence")
    views = row["views"]
    require(isinstance(views, dict) and set(views) == {old, new, "peer"}, "missing Network Data views")
    pref = "low" if i == 1 else "med"
    require(row["rioprf"] == pref, "inconsistent RIO preference")
    for name, view in views.items():
        require(isinstance(view, list) and len(view) == 2 and view[1] == ("med" if name == "peer" else pref),
                "inconsistent departing route preference")
        uint(view[0], 8)
    version = views[old][0]
    require(views[new][0] == version, "gateway Network Data mismatch")
    if i:
        prior = samples[i - 1]["views"][old][0]
        if i in (1, 2):
            require(0 < (version - prior) % 256 < 128, "missing Network Data update")
        else:
            require(version == prior, "unstable Network Data after cancellation")
    expected = samples[0]["views"][old][0] if i == 1 else version
    require(views["peer"][0] == expected, "unexpected peer Network Data")
    if i == 2:
        # The peer missed the intermediate update. Two individually
        # forward gateway steps can span half the serial space or more.
        stale = samples[1]["views"]["peer"][0]
        require(0 < (version - stale) % 256 < 128, "ambiguous or backward peer Network Data update")


def check(trial, *, cancelled=False):
    fields = {"departing", "survivor", "deadline_ms", "samples"}
    if cancelled:
        fields.update(("automatic", "commands"))
    require(isinstance(trial, dict) and set(trial) == fields, "invalid trial fields")
    old, new = trial["departing"], trial["survivor"]
    require(all(isinstance(b, str) and b in BOARDS for b in (old, new)) and old != new, "invalid pair")
    deadline = uint(trial["deadline_ms"], 64)
    samples = trial["samples"]
    baseline = 2 if cancelled else 1
    require(isinstance(samples, list) and len(samples) >= baseline + 3, "need baseline and two probe intervals")
    if cancelled:
        cancellation_commands(trial, old, deadline)
    row_fields = FIELDS | ({"peer_ms", "gateway_ms", "views", "rioprf"} if cancelled else set())
    previous = -1
    sequence = None
    for i, row in enumerate(samples):
        expected = row_fields if i <= baseline else row_fields | {"probe"}
        require(isinstance(row, dict) and set(row) == expected, "invalid sample fields")
        now = uint(row["at_ms"], 64)
        require(previous < now and (cancelled or now < deadline), "unordered or expired sample")
        if cancelled:
            cancelled_sample(trial, i, previous, now)
        nodes = row["nodes"]
        identities(nodes, {old, new})
        if cancelled:
            require(nodes["peer"][0] == "router", "the stale peer cannot be the Network Data leader")
        require(nodes == samples[0]["nodes"] and uint(row["elections"]) == 0, "identity change or election")
        departing, survivor = nodes[old][1], nodes[new][1]
        routes = {departing: "low" if i and not cancelled else "med", survivor: "med"}
        require(row["routes"] == routes, "incorrect peer route preferences")
        expected_gateway = new if i >= baseline else old
        require(row["selected"] == (survivor if i >= baseline else departing)
                and (row["gateway"] == expected_gateway or (cancelled and i == 1 and row["gateway"] == new)),
                "unexpected peer or gateway selection")
        counters = tuple(uint(row[key]) for key in COUNTERS)
        if i:
            req, rep, denied, retries = (x - y for x, y in zip(counters, last))
            require(req >= 0 and rep >= 0 and denied == retries == 0, "reset, denial or retry expiry")
        if 0 < i <= baseline:
            require(req == rep == 0, "unexpected survivor traffic before first probe")
        if i > baseline:
            require(req == rep == 1, "need one survivor request and reply")
            probe = row["probe"]
            require(isinstance(probe, dict) and set(probe) == {"seq", "sent_ms", "reply_seq", "received_ms"},
                    "missing independent probe evidence")
            seq = uint(probe["seq"], 16)
            require(seq == uint(probe["reply_seq"], 16) and (sequence is None or seq == sequence + 1),
                    "missing, repeated or unmatched reply")
            require(previous < uint(probe["sent_ms"], 64) < uint(probe["received_ms"], 64) <= now,
                    "probe outside interval")
            if cancelled:
                require(probe["received_ms"] < min(row["peer_ms"], row["gateway_ms"]),
                        "missing peer or gateway observation after probe")
            sequence = seq
        previous, last = now, counters
    result = {"departing": old, "survivor": new, "verified_intervals": len(samples) - baseline - 1,
              "elapsed_ms": previous - samples[0]["at_ms"]}
    if cancelled:
        result.update(cancelled=True, timeout_observed_ms=samples[1]["at_ms"], cleared_ms=trial["commands"][3]["done_ms"],
                      recovered_ms=samples[2]["at_ms"])
    return result


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate field")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cancelled", action="store_true", help="verify a timed-out demotion and recovery")
    parser.add_argument("trial", type=Path)
    args = parser.parse_args()
    try:
        result = check(json.loads(args.trial.read_text(), object_pairs_hook=unique), cancelled=args.cancelled)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
