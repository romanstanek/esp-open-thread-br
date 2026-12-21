"""Offline gateway and survivor-counter correlation, no network or hardware."""
from decimal import Decimal
from pathlib import Path
import runpy

analyze = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/handoff.py"))["analyze"]


def sample(t, gateway, requests, replies, denied=3):
    return f"{t} {gateway} router 1 requests={requests} replies={replies} denied={denied}"


for a, b in (("s", "w"), ("w", "s")):
    baseline = [sample("29.0", a, 40, 30), "reset 30.8"]
    rows = [*baseline, sample(31, a, 40, 30), sample("53.5", b, 40, 30),
            sample("54.5", b, 41, 30), sample("57.6", b, 44, 30),
            sample("58.6", b, 45, 31, 4), "EVENT 158.5 takeover"]
    assert analyze(rows) == dict(direction=f"{a}->{b}", reset_to_gateway_s=Decimal("22.7"),
                                 gateway_to_request_s=1, request_to_reply_s=Decimal("4.1"),
                                 reset_to_reply_s=Decimal("27.8"), requests_before_reply_sample=4,
                                 denied=1, max_sample_gap_s=Decimal("22.5"))
    together = analyze([*baseline, sample(32, b, 41, 31)])
    assert together["requests_before_reply_sample"] == together["request_to_reply_s"] == 0

for bad in ([], rows[1:], rows[:-2], rows + ["reset 99"], rows[:1] + rows[2:],
            [*baseline, "reset 31"], [*baseline, "EVENT 31 takeover"],
            [*baseline, sample(31, "-", 40, 30)], [*baseline, sample(31, a, 41, 30)],
            [*baseline, sample(31, b, 40, 31)], [*baseline, sample(31, b, 39, 30)],
            [*baseline, sample(31, b, 1 << 32, 31)], [*baseline, sample(30, b, 41, 31)],
            [*baseline, sample(31, b, 41, 30), sample(32, a, 42, 31)],
            [*baseline, sample(31, b, 41, 31).replace("router 1", "router 0")],
            [*baseline, sample(31, b, 41, 31).replace("router", "leader")]):
    try:
        analyze(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(bad)
print("PASS  handoff timing, simultaneous observations, stale and incomplete survivor logs")
