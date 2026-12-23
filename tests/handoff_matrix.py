"""Exercise directed pair coverage and evidence reuse with synthetic trials."""
from itertools import permutations
import os
import runpy
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from handoff_matrix import matrix


def capture(root, name, a, b, *, immediate=False, loss=False, late=False):
    log = root / f"{name}.log"
    event = "withdraw" if immediate else "steer"
    rows = [f"0.1 {a} 0 0 0", f"1 {event} {a}", f"1.1 {a} 0 0 0",
            f"2.1 {b} 1 1 0", f"3.1 {b} 2 2 0"]
    if not immediate:
        rows.append(f"4 withdraw {a}")
    rows.append(f"4.1 {b} 3 3 0")
    log.write_text("\n".join(rows))
    ping = [f"00:00:0{i}.20 16 bytes from fd00::1, icmp_seq={i} hlim=254 time={1000 if late and i==3 else 20} ms"
            for i in range(5) if not (loss and i == 2)]
    ping.append(f"5 packets transmitted, {len(ping)} packets received")
    log.with_suffix(".ping").write_text("\n".join(ping))
    return log


def reject(*paths, preflight=False):
    try:
        matrix(paths, preflight=preflight)
    except ValueError:
        return
    raise AssertionError("invalid or reused evidence accepted")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    staged = [capture(root, a+b, a, b) for a, b in permutations("swmp", 2)]
    immediate = capture(root, "control", "s", "w", immediate=True, loss=True)
    slow = capture(root, "repeat", "s", "w", late=True)
    report = matrix([*staged, immediate, slow])
    assert not report["staged"]["missing"] and len(report["staged"]["pairs"]) == 12
    assert report["staged"]["totals"]["timely_trials"] == 12
    repeated = report["staged"]["pairs"]["s->w"]
    assert repeated["trials"] == repeated["lossless_trials"] == 2
    assert repeated["timely_trials"] == repeated["late_1hz"] == 1
    assert repeated["gateway_vs_withdrawal"]["before"] == 2
    assert report["staged"]["pairs"]["w->s"]["trials"] == 1
    control = report["immediate"]
    assert len(control["missing"]) == 11 and "w->s" in control["missing"]
    assert control["totals"] == control["pairs"]["s->w"]
    assert control["totals"]["lost"] == control["totals"]["trials_with_loss"] == 1
    assert control["totals"]["received"] == 4 and control["totals"]["max_reply_gap_s"] == 2
    assert control["totals"]["gateway_vs_withdrawal"]["after"] == 1
    assert control["totals"]["loss_by_first_new_poll"] == {
        "2": dict(trials=1, trials_with_loss=1, missing_sequences={"2": 1})}
    assert len(matrix([immediate])["staged"]["missing"]) == 12
    delayed = capture(root, "delayed", "m", "p", immediate=True)
    delayed.write_text(delayed.read_text().replace("1 withdraw m", "0.5 steer m\n1 withdraw m"))
    classified = matrix([delayed])
    assert classified["staged"]["totals"]["gateway_vs_withdrawal"]["after"] == 1
    assert classified["immediate"]["totals"]["trials"] == 0
    assert classified["immediate"]["totals"]["counter_timing"]["request_minus_reply_s"] is None
    assert repeated["counter_timing"]["order"]["same_poll"] == 2
    assert repeated["counter_timing"]["request_minus_reply_bounds_s"] == [-1, 1]
    for name, replacement in (("early", "0 1"), ("late", "1 0"), ("none", "0 0")):
        path = capture(root, name, "s", "w")
        text = path.read_text().replace("1.1 s 0 0", "1.1 s " + replacement)
        if name == "none":
            text = text.replace("1 1 0", "1 0 0").replace("2 2 0", "2 0 0").replace("3 3 0", "3 0 0")
        path.write_text(text)
    mixed = matrix([slow, *(root / (name + ".log") for name in ("early", "late", "none"))])
    summary = mixed["staged"]["totals"]["counter_timing"]
    assert summary["order"] == dict(reply_first=1, request_first=1, same_poll=1, incomplete=1)
    assert summary["request_minus_reply_s"] == [-1, 1] and summary["request_minus_reply_bounds_s"] == [-2, 2]
    assert summary["request_minus_gateway_s"] == [-1, 0]
    assert summary["requests_before_reply"] == summary["replies_before_request"] == {"0": 2, "1": 1}
    reject(immediate, immediate)
    reject(immediate.with_suffix(".ping"))
    alias = root / "alias.log"
    alias.symlink_to(immediate)
    alias.with_suffix(".ping").write_text(immediate.with_suffix(".ping").read_text())
    reject(immediate, alias)
    alias.with_suffix(".ping").unlink()
    alias.unlink()
    alias.write_text(immediate.read_text())
    reject(alias)
    os.link(immediate.with_suffix(".ping"), alias.with_suffix(".ping"))
    reject(immediate, alias)
    alias.write_text("malformed")
    reject(alias)

    probes = runpy.run_path(str(Path(__file__).with_name("handoff_preflight.py")))["capture"]

    def trial(name, a, b, start, peer):
        log = capture(root, name, a, b)
        for suffix, size, offset, rtts in ((".large", 1232, 0, [410, 420, 430]),
                                           (".ping", 8, 3, [40] * 5)):
            log.with_suffix(suffix).write_text(probes(size, start + offset, rtts).replace("fd02::2", peer))
        return log

    reject(immediate, preflight=True)
    first = trial("first", "s", "w", 0, "fd02::3")
    opposite = trial("opposite", "w", "s", 30, "fd02::3")
    third = trial("third", "m", "p", 60, "fd02::4")
    paired = matrix([first, opposite, third], preflight=True)
    assert paired["staged"]["totals"]["preflight_1232"] == dict(
        replies=9, min_ms=410, max_ms=430, late_1hz=0)
    assert paired["immediate"]["totals"]["preflight_1232"]["min_ms"] is None
    assert paired["staged"]["pairs"]["w->s"]["preflight_1232"]["replies"] == 3
    reject(first, trial("copy", "s", "w", 0, "fd02::3"), preflight=True)
    reject(first, trial("changed", "w", "s", 90, "fd02::5"), preflight=True)
    reject(first, trial("shared", "p", "m", 120, "fd02::3"), preflight=True)
    third.with_suffix(".large").unlink()
    os.link(first.with_suffix(".large"), third.with_suffix(".large"))
    reject(first, third, preflight=True)
print("PASS  separate staged and immediate handoff coverage, repeated trials and duplicate evidence")
