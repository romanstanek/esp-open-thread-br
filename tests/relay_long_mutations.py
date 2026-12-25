"""Corrupt one verified Nexus reverse handoff at a time, keeping the first leg intact."""
import re


def check(stdout, mode, cut, payload):
    from relay_long import analyze

    analyze(stdout, mode, cut, payload)
    prefix, marker, reverse = stdout.rpartition("\nstream ")
    if not marker:
        raise ValueError("missing reverse stream")
    reverse = "stream " + reverse

    def line(tag):
        row, = [s for s in reverse.splitlines() if s.startswith(tag + " ")]
        return row

    def fields(row):
        return dict(token.split("=", 1) for token in row.split()[1:])

    def reject(reason, before, after):
        if before == after or reverse.count(before) != 1:
            raise ValueError(f"invalid mutation target: {reason}")
        changed = reverse.replace(before, after)
        try:
            analyze(prefix + "\n" + changed, mode, cut, payload)
        except ValueError:
            return
        raise ValueError(f"accepted reverse handoff mutation: {reason}")

    def alter(row, field, value):
        reject(field, row, row.replace(f"{field}={fields(row)[field]}", f"{field}={value}"))

    header = line("stream")
    values = fields(header)
    old, live, peer, relay = (values[k] for k in ("original", "alternate", "peer", "relay"))
    # Swap both RLOCs throughout the second leg. Its traces still agree
    # internally, but the two gateways no longer reverse roles.
    swap = {old: live, live: old}
    reject("unreversed gateways", reverse, re.sub(
        r"((?:original|alternate|selected|dest|prior|next|mac|from|node)=)([0-9a-f]{4})\b",
        lambda m: m[1] + swap.get(m[2], m[2]), reverse))
    alter(header, "payload", 1232 if payload != 1232 else 8)
    alter(header, "start", int(values["start"]) + 1)
    alter(header, "low", int(mode != "low"))
    alter(line("receipt id=43"), "id", 1)
    alter(line("steering stage=recheck"), "ms", 41000)
    # Shortening only the second outage to match the first must fail.
    restore = f"radio ms={(cut+12)*1000} isolated=0"
    reject("short isolation", restore, f"radio ms={(cut+4)*1000} isolated=0")
    reject("missing restoration", restore + "\n", "")
    clear = line("steering stage=send ms=36000")
    alter(clear, "local", -1)
    alter(clear, "low", 0 if mode == "low" else 15)

    # Probe 43 is before demotion, so each relay field is unambiguous.
    leg = line("forward id=43")
    for key, wrong in (("node", peer), ("from", relay), ("dest", live),
                       ("prior", live), ("next", live)):
        alter(leg, key, wrong)
    done = line("finish id=43")
    reject("missing finish", done + "\n", "")
    alter(done, "mac", live)
    last = line("receipt id=84")
    alter(last, "peer_ms", 1000)
    alter(last, "rtt", 1000)
    reject("duplicate recheck receipt", last, last + "\n" + last)

    first = 43 + cut
    receipt = line(f"receipt id={first}")
    finish = line(f"finish id={first}")
    if mode == "equal":
        reject("missing NoAck", finish, finish.replace("result=NoAck", "result=OK"))
    else:
        alter(receipt, "relay_delta", 1)
        reject("lost steered probe", receipt, receipt.replace(
            f"alternate={first}", "alternate=0").replace(f"rtt={fields(receipt)['rtt']}", "rtt=-1"))

    # Synthesize consistent MAC success and receipt via the original
    # gateway beyond the old 4 s boundary, while it is still isolated.
    probe = first + 5
    receipt = line(f"receipt id={probe}")
    traces = [s for s in reverse.splitlines() if s.startswith(
        (f"forward id={probe} ", f"finish id={probe} "))]
    outcome = fields(receipt)
    outcome.update(original=str(probe), alternate="0")
    if outcome["rtt"] == "-1":
        outcome["rtt"] = outcome["peer_ms"]
    forged = [f"forward id={probe} node={relay} from={peer} dest={old} prior={old} next={old} result=OK",
              f"finish id={probe} node={relay} mac={old} result=OK",
              "receipt " + " ".join(f"{k}={v}" for k, v in outcome.items())]
    reject("delivery via isolated gateway", "\n".join(traces + [receipt]), "\n".join(forged))
