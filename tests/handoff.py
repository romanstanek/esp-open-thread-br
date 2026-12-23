"""Offline gateway and survivor-counter correlation, no network or hardware."""
from decimal import Decimal
from itertools import permutations, product
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

TOOL = Path(__file__).resolve().parents[1] / "tools/handoff.py"
tool = runpy.run_path(str(TOOL))
analyze = tool["analyze"]
OLD_FIELDS = ("direction", "reset_to_gateway_s", "gateway_to_request_s", "request_to_reply_s",
              "reset_to_reply_s", "requests_before_reply_sample", "denied", "max_sample_gap_s")


def sample(t, gateway, requests, replies, denied=3, role="router", ready=1):
    return f"{t} {gateway} {role} {ready} requests={requests} replies={replies} denied={denied}"


def dense(a, b, switch=24, reply=4, tail=()):
    """About 1 s polling with jitter: 30 s baseline, reset at 30.8, one probe per second."""
    rows, t = [], Decimal("0.03")
    for i in range(30 + switch + reply + 1):
        if i == 31:
            rows.append("reset 30.8")
        since = i - 30 - switch
        rows.append(sample(t, b if since >= 0 else a, 40 + max(since, 0), 30 + (since >= reply),
                           3 + (since >= reply)))
        t += Decimal("1.02") if i % 3 else Decimal("0.97")
    return rows + list(tail)


# Request and return paths can differ before the reset. Require evidence
# of prior return traffic and a quiescent old gateway before rebasing.
asym = [sample(1, "w", 0, 50), sample(2, "w", 0, 51), "reset 3",
        sample(4, "w", 0, 53), sample(5, "w", 0, 53),
        sample(6, "m", 1, 53), sample(7, "m", 2, 54)]
result = analyze(asym, asymmetric=True)
assert result["pre_switch_return_replies"] == 3 and result["reset_to_reply_s"] == 4
assert result["requests_before_reply_sample"] == 1
for invalid in (asym[:1] + asym[2:], asym[:4] + asym[5:], asym[:-1],
                asym[:4] + [sample(5, "w", 0, 54)] + asym[5:],
                asym[:4] + [sample(5, "w", 1, 53)] + asym[5:],
                asym[:4] + [sample(5, "w", 0, 53, 4)] + asym[5:],
                asym[:5] + [sample(6, "m", 0, 54)],
                asym + [sample(8, "m", 2, 56)]):
    try:
        analyze(invalid, asymmetric=True)
    except ValueError:
        continue
    raise AssertionError(invalid)
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "asymmetric.log"
    path.write_text("\n".join(asym))
    for args, code in (([], 2), (["--asymmetric"], 0)):
        run = subprocess.run([sys.executable, str(TOOL), *args, path], text=True, capture_output=True)
        assert run.returncode == code
        if not code:
            assert "pre_switch_return_replies=3" in run.stdout


for a, b in permutations("swpm", 2):
    baseline = [sample("29.0", a, 40, 30), "reset 30.8"]
    rows = [*baseline, sample(31, a, 40, 30), sample("53.5", b, 40, 30),
            sample("54.5", b, 41, 30), sample("57.6", b, 44, 30),
            sample("58.6", b, 45, 31, 4), "EVENT 158.5 takeover"]
    sparse = analyze(rows)
    assert sparse == dict(direction=f"{a}->{b}", reset_to_gateway_s=Decimal("22.7"),
                          gateway_to_request_s=1, request_to_reply_s=Decimal("4.1"),
                          reset_to_reply_s=Decimal("27.8"), requests_before_reply_sample=4,
                          denied=1, max_sample_gap_s=Decimal("22.5"),
                          reset_to_gateway_min_s=Decimal("0.2"), gateway_to_request_min_s=0,
                          gateway_to_request_max_s=Decimal("23.5"),
                          request_to_reply_min_s=Decimal("3.1"), request_to_reply_max_s=Decimal("5.1"),
                          reset_to_reply_min_s=Decimal("26.8"))
    assert tuple(sparse)[:len(OLD_FIELDS)] == OLD_FIELDS
    # Everything in one sample after an unobserved stretch: bounds span back to the marker.
    together = analyze([*baseline, sample(32, b, 41, 31)])
    assert together["requests_before_reply_sample"] == together["request_to_reply_s"] == 0
    assert together["reset_to_gateway_min_s"] == together["reset_to_reply_min_s"] == 0
    assert together["gateway_to_request_min_s"] == together["request_to_reply_min_s"] == 0
    assert together["gateway_to_request_max_s"] == together["request_to_reply_max_s"] == Decimal("1.2")
    # A simultaneous switch and reply needs confirmation if more polls
    # follow. A later return is fine once confirmed, but no third router is.
    for tail in product("swpm-x", repeat=3):
        valid = tail[0] == b and set(tail) <= {a, b}
        polls = [sample(t, gw, 41, 31) for t, gw in enumerate(tail, 33)]
        try:
            result = analyze([*baseline, sample(32, b, 41, 31), *polls])
        except ValueError:
            assert not valid, (a, b, tail)
        else:
            assert valid and result == together, (a, b, tail)
    # Dense polling: switch seen with no request yet, reply three probes after the first request.
    tight = analyze(dense(a, b, tail=["64 packets transmitted, 60 packets received"]))
    assert tight == dict(direction=f"{a}->{b}", reset_to_gateway_s=Decimal("23.41"),
                         gateway_to_request_s=Decimal("0.97"), request_to_reply_s=Decimal("3.01"),
                         reset_to_reply_s=Decimal("27.39"), requests_before_reply_sample=3,
                         denied=1, max_sample_gap_s=Decimal("1.02"),
                         reset_to_gateway_min_s=Decimal("22.39"), gateway_to_request_min_s=0,
                         gateway_to_request_max_s=Decimal("1.99"),
                         request_to_reply_min_s=Decimal("2.04"), request_to_reply_max_s=Decimal("3.98"),
                         reset_to_reply_min_s=Decimal("26.42"))
    for low, seen, high in (("reset_to_gateway_min_s", "reset_to_gateway_s", "reset_to_gateway_s"),
                            ("gateway_to_request_min_s", "gateway_to_request_s", "gateway_to_request_max_s"),
                            ("request_to_reply_min_s", "request_to_reply_s", "request_to_reply_max_s"),
                            ("reset_to_reply_min_s", "reset_to_reply_s", "reset_to_reply_s")):
        for result in (sparse, together, tight):
            assert 0 <= result[low] <= result[seen] <= result[high]
        assert tight[high] - tight[low] <= 2 * tight["max_sample_gap_s"]
    # A switch in the first sample after the marker is bounded by the marker, not the baseline.
    assert analyze(dense(a, b, switch=1))["reset_to_gateway_min_s"] == 0
    third = ({"s", "w", "p", "m"} - {a, b}).pop()
    for late in range(1, 4):
        mixed = dense(a, b)
        mixed[-late] = mixed[-late].replace(f" {b} ", f" {third} ")
        try:
            analyze(mixed)
        except ValueError as error:
            assert "third gateway" in str(error)
        else:
            raise AssertionError(mixed)

for bad in (rows + ["92.0 route en1 fe80::1"], rows + ["gateway: fe80::2"], [], rows[1:], rows[:-2], rows + ["reset 99"], rows[:1] + rows[2:],
            [*baseline, "reset 31"], [*baseline, "EVENT 31 takeover"],
            [*baseline, sample(31, "-", 40, 30)], [*baseline, sample(31, a, 41, 30)],
            [*baseline, sample(31, b, 40, 31)], [*baseline, sample(31, b, 39, 30)],
            [*baseline, sample(31, b, 1 << 32, 31)], [*baseline, sample(30, b, 41, 31)],
            [*baseline, sample(31, b, 41, 30), sample(32, a, 42, 31)],
            [*baseline, sample(31, "x", 41, 31)], [*baseline, sample(31, "sp", 41, 31)],
            [sample("29.0", a, 40, 30), sample("29.5", "p" if a != "p" else "s", 40, 30), *rows[1:]],
            dense(a, b)[:-1], dense(a, b)[:31] + dense(a, b)[32:],
            [*baseline, sample(31, b, 41, 31) + " " * tool["MAX_LINE"]],
            [*baseline, sample(31, b, 41, 31).replace("router 1", "router 0")],
            [*baseline, sample(31, b, 41, 31).replace("router", "leader")],
            [sample("29.0", a, 40, 30, role="leader"), "reset 30.8",
             sample(32, b, 41, 31, role="router")],
            [sample("29.0", a, 40, 30, role="leader"), "reset 30.8",
             sample(31, a, 40, 30, role="leader"), sample(32, b, 41, 31, role="router")],
            [sample("29.0", a, 40, 30), "reset 30.8",
             sample(31, a, 40, 30, role="leader"), sample(32, b, 41, 31)],
            [sample("29.0", a, 40, 30, role="leader"), "reset 30.8",
             sample(32, b, 41, 31, role="leader", ready=0)]):
    try:
        analyze(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(bad)

# A survivor that is already a ready leader may stay leader through the first reply.
leader_base = [sample("29.0", a, 40, 30, role="leader"), "reset 30.8"]
leader_rows = [*leader_base, sample(31, a, 40, 30, role="leader"),
               sample("53.5", b, 40, 30, role="leader"),
               sample("54.5", b, 41, 30, role="leader"),
               sample("57.6", b, 44, 30, role="leader"),
               sample("58.6", b, 45, 31, 4, role="leader"), "EVENT 158.5 takeover"]
assert analyze(leader_rows) == sparse
assert analyze([*leader_base, sample(32, b, 41, 31, role="leader")]) == together
assert analyze([*leader_base, sample(32, b, 41, 31, role="leader"),
                sample(33, b, 42, 32, role="leader")])["direction"] == f"{a}->{b}"
# After the first reply a later router sample is a separate phase.
assert analyze([*leader_base, sample(31, a, 40, 30, role="leader"),
                sample(32, b, 40, 30, role="leader"), sample(33, b, 41, 30, role="leader"),
                sample(34, b, 42, 31, role="leader"),
                sample(40, b, 43, 32)])["direction"] == f"{a}->{b}"
for changed in (
        [*leader_base, sample(31, a, 40, 30, role="router"), sample(32, b, 41, 31, role="leader")],
        [sample("29.0", a, 40, 30), "reset 30.8", sample(31, a, 40, 30),
         sample(32, b, 40, 30), sample(33, b, 41, 31, role="leader")]):
    try:
        analyze(changed)
    except ValueError as error:
        assert "role changed" in str(error), (changed, error)
    else:
        raise AssertionError(changed)

# A trailer is not a second observation. One concluding sample may stand alone.
alone = analyze([*baseline, sample(32, b, 41, 31), "EVENT 33 takeover"])
assert alone["direction"] == f"{a}->{b}" and alone["request_to_reply_s"] == 0
# The next poll can confirm it without moving the first-reply bounds or the gap.
confirmed = analyze([*baseline, sample(32, b, 41, 31), sample(33, b, 42, 32)])
assert confirmed["request_to_reply_s"] == alone["request_to_reply_s"] == 0
assert confirmed == alone
# Confirmation on the first post-reply poll closes the ambiguity window,
# including when the survivor promotes to a ready leader.
assert analyze([*baseline, sample(32, b, 41, 31), "EVENT 32.5 takeover",
                sample(33, b, 42, 32), sample(90, a, 43, 33)]) == alone
assert analyze([*baseline, sample(32, b, 41, 31),
                sample(33, b, 42, 32, role="leader", ready=1),
                sample(90, a, 43, 33)]) == alone
# An unready or ineligible survivor on the confirming poll cannot confirm a
# single-sample gateway change, even if a ready poll or return follows.
for role, ready in product(("router", "leader", "child", "detached", "disabled"), (0, 1)):
    expected_ok = role in ("router", "leader") and ready == 1
    expected_err = ("ineligible survivor role" if ready == 1 and role not in ("router", "leader")
                    else "single-sample")
    for followup in ((), (sample(34, b, 42, 32),), (sample(34, a, 41, 31),)):
        trial = [*baseline, sample(32, b, 41, 31),
                 sample(33, b, 41, 31, role=role, ready=ready), *followup]
        try:
            result = analyze(trial)
        except ValueError as error:
            assert not expected_ok and expected_err in str(error), (role, ready, followup, error)
        else:
            assert expected_ok and result == alone, (role, ready, followup)
# Once the new gateway was sampled before the reply, a later return is another phase.
held = [sample("29.0", a, 40, 30), "reset 30.8", sample(31, a, 40, 30), sample(32, b, 40, 30),
        sample(33, b, 41, 30), sample(34, b, 42, 31), sample(40, a, 43, 32)]
assert analyze(held)["direction"] == f"{a}->{b}" and analyze(held)["requests_before_reply_sample"] == 1
# Later election or teardown states after a confirmed handoff are separate
# experiments as long as ineligible roles never report ready routes.
third = ({"s", "w", "p", "m"} - {a, b}).pop()
for role, ready in (("leader", 1), ("leader", 0), ("router", 0),
                    ("child", 0), ("detached", 0), ("disabled", 0)):
    continued = analyze(rows[:-1] + [sample("90.0", b, 46, 32, 4, role=role, ready=ready),
                                     "election_event at_ms=3070 event=promotion",
                                     "note: reset_reason=poweron, promoted to leader after 120s"])
    assert continued["max_sample_gap_s"] == sparse["max_sample_gap_s"] == Decimal("22.5")
    assert continued["reset_to_reply_min_s"] == sparse["reset_to_reply_min_s"]
for contradicted, text in (
        ([*baseline, sample(32, b, 41, 31), sample(33, a, 41, 31)], "single-sample"),
        ([*baseline, sample(32, b, 41, 31), sample(33, b, 41, 31, role="router", ready=0)], "single-sample"),
        ([*baseline, sample(32, b, 41, 31), sample(33, b, 41, 31, role="leader", ready=0)], "single-sample"),
        ([*baseline, sample(32, b, 41, 31), sample(33, b, 41, 31, role="detached", ready=0)], "single-sample"),
        ([*baseline, sample(32, b, 41, 31), sample(33, third, 41, 31)], "third gateway"),
        (rows[:-1] + [sample("90.0", "-", 46, 32, 4)], "known gateway"),
        (rows[:-1] + [sample("90.0", b, 46, 32, 4, role="child", ready=1)], "ineligible survivor role"),
        (rows[:-1] + [sample("90.0", b, 46, 32, 4, role="detached", ready=1)], "ineligible survivor role"),
        (rows[:-1] + [sample("90.0", b, 46, 32, 4, role="disabled", ready=1)], "ineligible survivor role"),
        (rows[:-1] + [sample("90.0", b, 44, 31, 4)], "counter reset"),
        (rows[:-1] + [sample("90.0", b, 45, 36, 4)], "unmatched replies"),
        (rows + [sample(90, "x", 46, 32, 4)], "ambiguous sample"),
        (rows + [sample(90, "sp", 46, 32, 4)], "ambiguous sample"),
        (rows + [sample("bad-time", b, 46, 32, 4)], "ambiguous sample"),
        (rows + ["reset invalid"], "ambiguous sample"),
        (rows + ["[monitor] reset 90.0"], "ambiguous sample"),
        (rows + ["158.5 reset 160.0"], "ambiguous sample"),
        (rows + ["EVENT 158.5 takeover reset 160.0"], "ambiguous sample"),
        (rows + [f"[monitor] 90.0 {third} router 1"], "ambiguous sample"),
        (rows + [f"EVENT 158.5 takeover 90.0 {a} router 1"], "ambiguous sample"),
        (rows + [f"-1.0 {b} router 1"], "ambiguous sample"),
        (rows + [f"bad-time {third} router 1"], "ambiguous sample"),
        (rows + ["EVENT 158.5\x00takeover"], "ambiguous sample"),
        (rows + [f"EVENT 158.5\r90.0 {a} router 1"], "ambiguous sample"),
        (rows + [f"EVENT 158.5\n90.0 {a} router 1"], "ambiguous sample"),
        ([*baseline, sample(32, b, 41, 31) + "\x00"], "invalid sample"),
        (rows + [sample(90, b, 46, 32, 4).replace(" ", "\t")], "ambiguous sample"),
        (rows[:-1] + [f"90.0 {b} router 1 requests=46 replies=32"], "ambiguous sample")):
    try:
        analyze(contradicted)
    except ValueError as error:
        assert text in str(error)
    else:
        raise AssertionError(contradicted)

# The original invocation and leading fields still work; one long line is refused.
with tempfile.TemporaryDirectory() as folder:
    logs = []
    for name, pair in (("reset-s.log", "sw"), ("reset-w.log", "wp")):
        logs.append(Path(folder, name))
        logs[-1].write_text("\n".join(dense(*pair)) + "\n")
    done = subprocess.run([sys.executable, str(TOOL), *logs], capture_output=True, text=True, check=True)
    first, second = done.stdout.splitlines()
    assert first.startswith("trial=1 direction=s->w reset_to_gateway_s=23.41 gateway_to_request_s=0.97 "
                            "request_to_reply_s=3.01 reset_to_reply_s=27.39 requests_before_reply_sample=3 "
                            "denied=1 max_sample_gap_s=1.02 reset_to_gateway_min_s=22.39 ")
    assert second.startswith("trial=2 direction=w->p ") and second.endswith(" reset_to_reply_min_s=26.42")
    logs[1].write_text("\n".join(dense("w", "p")[:40]) + "\n" + "x" * 3 * tool["MAX_LINE"] + "\n")
    failed = subprocess.run([sys.executable, str(TOOL), *logs], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 2: log too long at line 41" in failed.stderr
    # Universal newline translation must not hide an embedded carriage return.
    valid = ("\r\n".join(dense("s", "w")) + "\r\n").encode()
    logs[0].write_bytes(valid)
    done = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == first
    for damaged, reason in ((valid + b"note\rcontinued\n", "ambiguous"),
                            (valid[:-2] + b"\r\r\n", "invalid"),
                            (valid[:-2] + b"\r", "invalid")):
        logs[0].write_bytes(damaged)
        failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
        assert failed.returncode == 2 and f"trial 1: {reason} sample" in failed.stderr
    ambiguous = dense("s", "w")
    ambiguous[-1] = ambiguous[-1].replace(" w ", " p ")
    logs[0].write_text("\n".join(ambiguous) + "\n")
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1: ambiguous third gateway" in failed.stderr
    flicker = "\n".join((sample("29.0", "s", 0, 0, 0), "reset 30.8", sample(32, "w", 1, 1, 0),
                         sample(33, "s", 1, 1, 0))) + "\n"
    logs[0].write_text(flicker)
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1: ambiguous single-sample gateway change" in failed.stderr
    unready_confirm = "\n".join((sample("29.0", "s", 0, 0, 0), "reset 30.8", sample(32, "w", 1, 1, 0),
                                 sample(33, "w", 1, 1, 0, role="router", ready=0))) + "\n"
    logs[0].write_text(unready_confirm)
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1: ambiguous single-sample gateway change" in failed.stderr
    contradictory = dense("s", "w") + [sample(90, "w", 46, 32, 4, role="detached", ready=1)]
    logs[0].write_text("\n".join(contradictory) + "\n")
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1: ineligible survivor role with ready routes" in failed.stderr
    prefixed_reset = dense("s", "w") + ["[monitor] reset 90.0"]
    logs[0].write_text("\n".join(prefixed_reset) + "\n")
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1: ambiguous sample" in failed.stderr
    logs[0].write_bytes(("\n".join(dense("s", "w")) + "\n").encode("utf-8") + b"\xff\xfe\n")
    failed = subprocess.run([sys.executable, str(TOOL), logs[0]], capture_output=True, text=True)
    assert failed.returncode == 2 and "trial 1:" in failed.stderr
print("PASS  handoff timing and observation bounds across s, w, p and m, simultaneous observations, "
      "stable ready leader through first reply, survivor readiness confirmation, ineligible ready "
      "routes, third gateways, prefixed/corrupted records, stale, oversized and incomplete survivor "
      "logs, contradicted replies")
