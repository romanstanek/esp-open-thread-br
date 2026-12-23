"""Offline whole-second sampling and terminal padding diagnostics."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from soak_fixtures import record

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from fleet_endurance import HOST_LINKS
from soak_clocks import cadence, inspect, rate_bounds, MODES, PROFILES


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("invalid clock evidence accepted")


samples = [4.2, 304.3, 604.1, 904.2]
ticks = {"a": [10, 309, 610, 910], "b": [500, 800, 1100, 1399]}
summary = cadence(samples, ticks, *MODES["soak"], 3)
assert summary["diagnostic_only"] and not summary["final_sample_observed"]
assert summary["first_lag_s"] == 4.2 and summary["final_lag_for_full_offset_s"] == 14.2
assert summary["slow_clock_budget_ppm"] == 17.361
assert cadence(samples, ticks, *MODES["endurance"], 3)["slow_clock_budget_ppm"] == 4.96
assert summary["boards"]["a"]["interval_counts_s"] == {299: 1, 300: 1, 301: 1}
assert summary["boards"]["a"]["last_non_nominal_index"] == 2
assert summary["boards"]["a"]["min_offset_s"] == -1.1
assert summary["boards"]["b"]["uptime_minus_utc_s"] == -1
assert summary["boards"]["b"]["uptime_margin_s"] == 899 - MODES["soak"][0]
for bad in ([10, 310, 610], [10, 310, 310, 910], [10, 310, 9, 309]):
    reject(cadence, samples, {"a": bad}, *MODES["soak"], 3)
reject(cadence, samples, ticks, *MODES["soak"], 30)

# Even a final UTC margin of three seconds need not suffice for a board.
short = cadence([4, 34, 67], {"a": [10, 40, 69]}, *MODES["smoke"], 3)
assert short["final_sample_observed"] and short["utc_margin_s"] == 3
assert short["boards"]["a"]["uptime_margin_s"] == -1
assert short["boards"]["a"]["interval_counts_s"] == {30: 1}
assert short["max_lag_s"] == 4

# A board losing two seconds in 100,000 has a 10–30 ppm slow-rate
# envelope with whole-second clocks and a fixed polling offset.
model = rate_bounds([0, 100000], [7, 100005], 0, 100000, 0)
assert model == dict(compatible=True, rate_ppm=[-30, -10], modeled_margin_s=[-3, -1])
lo, hi = rate_bounds([0, 100000], [7, 100005], 500, 100000, 0)["rate_ppm"]
assert lo < -30 and hi > -10
# Endpoints alone mask an incompatible intermediate observation.
assert rate_bounds([0, 300, 600], [10, 311, 610], 0, 600, 0) == dict(compatible=False)
assert rate_bounds([0, 300, 600], [10, 311, 610], 100, 600, 0)["compatible"]
reject(rate_bounds, [0, 300], [1, 2], -1, 300, 3)
reject(rate_bounds, [0, 1], [1, 2], 1000, 300, 3)

# At a strict truncation boundary, neither the next integer above
# nor the one below the feasible interval is attainable.
exact = rate_bounds([0, 100000], [7, 100005], 0, 200000, 0, interval=100000)
assert exact["endpoint"]["uptime_margin_s"] == [-5, -3]
assert exact["endpoint"]["timing_fit"] == "none"
assert exact["endpoint"]["allowed_margin_s"] is None
assert rate_bounds([0, 300, 600], [10, 311, 610], 0, 900, 3, interval=300) == dict(compatible=False)

# The prior narrows the rate but contributes no ticks to the target.
# A negative continuous upper margin can still permit an exact whole
# second finish. The same rates cannot fit a new seven-day offset.
prior_model = rate_bounds([-100000, 0, 100000], [0, 99997, 199995], 250, 200000, 3,
                          first=1, interval=100000)
assert prior_model["modeled_margin_s"][1] == -0.75
assert prior_model["endpoint"] == dict(assumed_final_lag_s=3, slot_open=True, uptime_margin_s=[-3, 0],
                                       allowed_margin_s=[0, 0], final_interval_s=[99999, 100002],
                                       timing_fit="some")
assert prior_model["seven_day"] == dict(utc_span_s=604800, uptime_minus_utc_s=[-20, -11], offset_fit="none")
for ticks, offsets, fit in ((99997, [-26, -10], "some"), (100000, [-8, 8], "all"),
                            (100004, [16, 33], "none")):
    model = rate_bounds([0, 100000], [0, ticks], 250, 200000, 3, interval=100000)
    assert model["seven_day"] == dict(utc_span_s=604800, uptime_minus_utc_s=offsets, offset_fit=fit)

# A penultimate reading is necessary to apply the final gap limit.
early = rate_bounds([0, 300], [0, 300], 1000, 900, 29, interval=300)["endpoint"]
assert early["final_interval_s"] is None and early["timing_fit"] == "all"
late = rate_bounds([0, 300], [0, 300], 1000, 600, 29, interval=300)["endpoint"]
assert late["final_interval_s"] == [325, 333] and late["allowed_margin_s"] == [25, 30]
assert late["timing_fit"] == "some"
for start_lag, valid in ((26.999999, True), (27, False)):
    slot = rate_bounds([start_lag, start_lag+300], [0, 300], 0, 600, 3, interval=300)["endpoint"]
    assert slot["slot_open"] == valid and (slot["allowed_margin_s"] is not None) == valid
# Reaching the duration alone cannot compensate for >10 s of offset.
fast = rate_bounds([0, 300], [0, 304], 0, 1200, 12, interval=300)["endpoint"]
assert fast["uptime_margin_s"][0] > 0 and fast["timing_fit"] == "none"

with TemporaryDirectory() as temp:
    root = Path(temp)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def event(seconds, **fields):
        return json.dumps(dict(utc=(start + timedelta(seconds=seconds)).isoformat(), **fields)) + "\n"

    events = (event(0, mode="smoke", span=60, interval=30) + event(4, sample=0) +
              event(10, probes=0, results=dict(m=True, p=True, s1232=True, w8=True)) + event(34, sample=1))
    (root / "timeline.jsonl").write_text(events)
    for i, board in enumerate(PROFILES, 1):
        gateway = board in ("mp10", "p4")
        routes = "routes ready ethernet=fd11::/64 thread=fd22::/64\n" if gateway else ""
        status = (f"app_elf_sha256={'0'*64}\n{HOST_LINKS[board]} role=router channel=20 rcp=fixture\n"
                  f"thread_router rloc16={i << 10:04x} partition=123\n{routes}Route update failures=0\n"
                  f"lab enabled={int(gateway)} requests=0 replies=0 denied=0\n")
        text = "".join(status + record(board, j, 30).replace("00m00s", f"00m{j*30:02}s") + status
                       for j in range(2))
        path = root / (board + ".log")
        path.write_text(text)
    clocks = inspect(root, "smoke")
    assert len(clocks["boards"]) == 4 and clocks["samples"] == 2
    assert all(row["last_non_nominal_index"] is None for row in clocks["boards"].values())
    prior = root / "prior"
    prior.mkdir()
    (prior / "timeline.jsonl").write_text(events)
    start += timedelta(seconds=120)
    (root / "timeline.jsonl").write_text(event(0, mode="smoke", span=60, interval=30) + event(4, sample=0) +
        event(10, probes=0, results=dict(m=True, p=True, s1232=True, w8=True)) + event(34, sample=1))
    for board in PROFILES:
        path = root / (board + ".log")
        text = path.read_text()
        (prior / path.name).write_text(text)
        for j in (0, 30):
            for key in ("uptime_s=", "sample_s="):
                text = text.replace(key + str(j), key + str(j + 120))
        text = text.replace("00h00m", "00h02m")
        path.write_text(text)
    measured = inspect(root, "smoke", skew_ms=100, prior=prior)
    assert measured["rate_model"]["ordinary_samples"] == 4
    assert all(row["compatible"] for row in measured["rate_model"]["boards"].values())
    for row in measured["rate_model"]["boards"].values():
        assert row["endpoint"]["assumed_final_lag_s"] == 7
        assert row["endpoint"]["final_interval_s"] == [32, 34]
        assert row["endpoint"]["timing_fit"] == "all"
    del measured["rate_model"]
    assert measured == clocks
    for other in (root, prior):
        if other == prior:
            f = other / path.name
            f.write_text(f.read_text().replace("0" * 64, "1" * 64))
        reject(lambda: inspect(root, "smoke", skew_ms=100, prior=other))
    path.write_text(text.replace("sample_s=150", "sample_s=149"))
    reject(inspect, root, "smoke")

print("PASS  isolated clock diagnostics distinguish sampling jitter, final padding and board shortfall")
