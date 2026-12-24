"""Compare survivor-only Network ID timeouts on matched manager-wire seeds."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from statistics import median
import sys

from manager_sweep import run

TIMEOUTS = (120, 60, 30)
PRECUT = ("initial", "request_us", "ack_us", "observed", "switch_ms", "demote_ms")
TIMINGS = ("promotion_ms", "published_ms", "joined_ms", "neighbor_ms", "selected_ms", "first_reply", "arrival_ms")


def validate(data, label):
    def require(test, reason):
        if not test:
            raise RuntimeError(f"{label}: {reason}")

    initial = re.fullmatch(r"manager initial survivor=([0-9a-f]{4}) failed=([0-9a-f]{4}) selected=\1",
                           data["initial"])
    require(initial and initial[1] != initial[2], "unexpected initial routes")
    require(data["observed"] == 1 and not data["abort"], "expected settled update with stock notifier")
    require(0 < data["local_ms"] < data["promotion_ms"] <= data["published_ms"] <= data["selected_ms"]
            and 0 < data["joined_ms"] <= data["selected_ms"], "inconsistent recovery timeline")
    first = data["first_reply"]
    require(6 <= first <= 295 and len(data["replies"]) == 6, "invalid reply train")
    for i, line in enumerate(data["replies"], first):
        reply = re.fullmatch(r"manager reply=(\d+) sent_ms=(\d+) arrival_ms=(\d+)", line)
        require(reply, "invalid reply row")
        probe, sent, arrival = map(int, reply.groups())
        require(probe == i and sent == (i - 1) * 1000, "unmatched probe")
        # Buffered probes can arrive in the same tick or out of ID order.
        require(max(sent, data["selected_ms"], data["arrival_ms"]) <= arrival <= (first + 5) * 1000
                and (i != first or arrival == data["arrival_ms"]), "unmatched arrival")


def matched(build, out, seed):
    rows = {}
    control = None
    for timeout in TIMEOUTS:
        for suppress in (False, True):
            label = f"seed={seed} timeout={timeout} suppress={int(suppress)}"
            data = run(build, out, seed, 10, suppress, False, network_id_timeout=timeout)
            validate(data, label)
            if control is None:
                control = data
            for key in PRECUT:
                if data[key] != control[key]:
                    raise RuntimeError(f"{label}: unmatched pre-cut {key}")
            rows[timeout, suppress] = data
    return rows


def spread(values):
    return f"{min(values)}/{median(values)}/{max(values)}"


def summarize(trials, suppress, timeout):
    current = [trial[timeout, suppress] for trial in trials]
    label = f"survivor_s={timeout} suppress={int(suppress)}"
    print(f"manager {label} seeds={len(current)} replies={sum(len(r['replies']) for r in current)} "
          + " ".join(f"{key}={spread([r[key] for r in current])}" for key in TIMINGS))
    # Stay within one ACK condition. An earlier selection need not imply an
    # earlier delivery or fewer lost probes at the fixed 1 Hz request rate.
    if timeout == 120:
        return
    for reference in ((120, 60) if timeout == 30 else (120,)):
        compare(current, [trial[reference, suppress] for trial in trials], label, reference)


def compare(current, baseline, label, reference):
    metrics = ("selected_ms", "arrival_ms", "first_reply")
    deltas = [{k: row[k] - base[k] for k in metrics} for row, base in zip(current, baseline)]
    for key in metrics:
        values = [d[key] for d in deltas]
        print(f"  vs_{reference} {key} lower={sum(v < 0 for v in values)} same={values.count(0)} "
              f"higher={sum(v > 0 for v in values)} delta={spread(values)}")
    for seed, delta in enumerate(deltas, 1):
        if max(delta.values()) > 0:
            print(f"  regression {label} vs_{reference} seed={seed} " + " ".join(f"delta_{k}={v}" for k, v in delta.items()))


def main(build):
    out = build / "manager-timeout"
    out.mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda seed: matched(build, out, seed), range(1, 101)))
    print("manager timeout min/median/max, times from cut, delta = trial minus matched 120 s")
    for suppress in (False, True):
        for timeout in TIMEOUTS:
            summarize(trials, suppress, timeout)
    print("PASS  100 matched six-way manager-wire trials with stock notifier and six replies each")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
