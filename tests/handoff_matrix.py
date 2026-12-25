"""Exercise directed pair coverage and evidence reuse with synthetic trials."""
from itertools import permutations
import json
import os
import subprocess
import runpy
from pathlib import Path
import sys
import tempfile

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from handoff_matrix import matrix, switch_summary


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


def reject(*paths, preflight=False, peer_map=None):
    try:
        matrix(paths, preflight=preflight, peer_map=peer_map)
    except ValueError:
        return
    raise AssertionError("invalid or reused evidence accepted")


assert switch_summary([
    dict(switch_lower_s=lo, switch_upper_s=hi, missing_ranges=[])
    for lo, hi in [(-0.3, 1), (1, 2), (1.000001, 3)]
]) == {"lossless": dict(trials=3, lower_s=[-0.3, 1.000001], upper_s=[1, 3],
                       by_1s=1, after_1s=1, uncertain_at_1s=1)}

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
    window = "after_switch_and_withdrawal"
    assert control["totals"][window] == dict(observed_trials=1, missing_trials=0,
                                             intervals=2, paired=2, requests=2, replies=2, denied=0)
    assert repeated[window] == dict(observed_trials=0, missing_trials=2,
                                    intervals=None, paired=None, requests=None, replies=None, denied=None)
    observed = capture(root, "observed", "s", "w")
    observed.write_text(observed.read_text().replace("3.1 w 2 2 0\n4 withdraw s", "3 withdraw s\n3.1 w 3 3 0"))
    assert matrix([observed, slow])["staged"]["totals"][window] == dict(
        observed_trials=1, missing_trials=1, intervals=1, paired=0, requests=0, replies=0, denied=0)
    assert control["totals"]["switch_timing"] == {
        "with_loss": dict(trials=1, lower_s=[0, 0], upper_s=[1.1, 1.1],
                          by_1s=0, after_1s=0, uncertain_at_1s=1)}
    assert control["totals"]["loss_by_first_new_poll"] == {
        "2": dict(trials=1, trials_with_loss=1, missing_sequences={"2": 1})}
    assert len(matrix([immediate])["staged"]["missing"]) == 12
    assert control["totals"]["warned_missing"] == repeated["warned_late"] == 0
    warned = capture(root, "warning", "m", "p", immediate=True, loss=True)
    warning_file = warned.with_suffix(".ping")
    warning_file.write_text(warning_file.read_text().replace(
        "00:00:03.20", "00:00:03.18 Request timeout for seq 2\n00:00:03.20"))
    warning_counts = matrix([immediate, warned])["immediate"]["totals"]
    assert warning_counts["warned_missing"] == 1 and warning_counts["lost"] == 2
    delayed = capture(root, "delayed", "m", "p", immediate=True)
    delayed.write_text(delayed.read_text().replace("1 withdraw m", "0.5 steer m\n1 withdraw m"))
    classified = matrix([delayed])
    assert classified["staged"]["totals"]["gateway_vs_withdrawal"]["after"] == 1
    assert classified["immediate"]["totals"]["trials"] == 0
    assert classified["immediate"]["totals"]["switch_timing"] == {}
    assert classified["staged"]["totals"]["switch_timing"]["lossless"]["lower_s"] == [0.5, 0.5]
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

    def trial(name, a, b, start, peer, *, immediate=False):
        log = capture(root, name, a, b, immediate=immediate)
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
    assert "peer_coverage" not in paired["staged"]
    addresses = dict(s="fd02::4", w="fd02::5", m="fd02::3", p="fd02::6")
    mapping = root / "peers.json"
    mapping.write_text(json.dumps(addresses))
    reject(first, peer_map=mapping)
    for invalid in ("fd02::4", "fd02::5", "fd02::7"):
        reject(trial("invalid", "s", "w", 10, invalid), preflight=True, peer_map=mapping)

    trials = [trial(a+b+c, a, b, 200 + i * 10, addresses[c])
              for i, (a, b, c) in enumerate(permutations("swmp", 3))]
    other = trial("other", "s", "w", 500, "fd02::6", immediate=True)
    mapped = matrix([*trials, first, other], preflight=True, peer_map=mapping)
    coverage = mapped["staged"]["peer_coverage"]
    assert not coverage["missing"] and len(coverage["observed"]) == 24
    assert coverage["observed"]["s->w@m"]["trials"] == 2
    assert coverage["observed"]["s->w@p"]["trials"] == 1
    assert mapped["staged"]["pairs"]["s->w"]["trials"] == 3
    assert {k: v["trials"] for k, v in coverage["by_peer"].items()} == dict(s=6, w=6, m=7, p=6)
    control = mapped["immediate"]["peer_coverage"]
    assert set(control["observed"]) == {"s->w@p"}
    assert set(control["missing"]) == set(coverage["observed"]) - {"s->w@p"}
    assert control["by_peer"]["p"]["preflight_1232"]["replies"] == 3
    assert control["by_peer"]["m"]["trials"] == 0

    cli = [sys.executable, str(TOOLS / "handoff_matrix.py"), "--preflight", "--peer-map",
           str(mapping), str(first), str(other)]
    result = subprocess.run(cli, capture_output=True, text=True, check=True)
    assert "fd02" not in result.stdout
    assert json.loads(result.stdout)["immediate"]["peer_coverage"] == control
    for bad in ([], dict(s="fd02::4"), dict(addresses, extra="fd02::7"),
                *(dict(addresses, p=val) for val in ("fd03::6", "fd02::", "fd02::6%en0",
                                                     "fd02:0::3", "invalid", 6, None))):
        mapping.write_text(json.dumps(bad))
        reject(first, preflight=True, peer_map=mapping)
    mapping.write_text(json.dumps({k: v.replace("fd02", "fe80") for k, v in addresses.items()}))
    reject(preflight=True, peer_map=mapping)
    mapping.write_text('{"s":"private-marker",' + json.dumps(addresses)[1:])
    result = subprocess.run(cli, capture_output=True, text=True)
    assert result.returncode == 2 and not result.stdout and "invalid or unreadable peer map" in result.stderr
    assert "private-marker" not in result.stderr and "fd02" not in result.stderr
    mapping.unlink()
    reject(first, preflight=True, peer_map=mapping)

    third.with_suffix(".large").unlink()
    os.link(first.with_suffix(".large"), third.with_suffix(".large"))
    reject(first, third, preflight=True)
print("PASS  separate handoff modes, 24 directed peer triples, repeated trials and duplicate evidence")
