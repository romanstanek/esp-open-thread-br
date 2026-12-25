"""Run the same Nexus seeds with no probes, one sender, two senders and live controls."""
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys

from mlr_links import deadline_summary, link_summary, read_links


CADENCES = ((5000, 5000), (5000, 1000), (1000, 1000))


def reservation_age(mode):
    return {"periodic-30": 30000, "periodic-90": 90000, "cadence": 90000}.get(mode, 2000)


def check(log, mode, *, phase=None, cadence=None):
    lines = log.read_text().splitlines()

    def require(ok, reason):
        if not ok:
            raise SystemExit(f"{reason} in {log}")

    def time(prefix):
        values = [int(m[1]) for line in lines if (m := re.fullmatch(prefix + r" by (\d+) ms", line))]
        require(len(values) == 1, f"Missing or duplicate {prefix}")
        return values[0]

    age = reservation_age(mode)
    adaptive = mode == "adaptive-phase"
    require((phase is not None) == (mode in ("periodic-phase", "adaptive-phase")),
            "Missing or unexpected probe phase")
    require((cadence is not None) == (mode == "cadence"), "Missing or unexpected probe cadence")
    if not adaptive:
        require(not any(line.startswith("adaptive ") for line in lines), "Unexpected adaptive probes")
    if cadence is not None:
        require(cadence in CADENCES, "Invalid probe cadence")
        period, retry = cadence
        sent = age // period + 4
        first = age + 500
        last = first + 3 * retry
        expected = (f"cadence period={period} retry={retry} sent={sent},{sent} "
                    f"first_ms={first},{first} last_ms={last},{last} retry_expiries=4,4")
    elif phase is not None:
        age, leader, parent = phase
        require(age in (30000, 60000, 90000) and all(500 <= t <= 4500 and t % 100 == 0
                                                    for t in (leader, parent)), "Invalid probe schedule")
        sent = age // 5000 + 4
        if adaptive:
            # Healthy probes remain five seconds apart. Once unanswered,
            # each sender independently schedules three more at one second.
            leader_first, parent_first = age + leader, age + parent
            expected = (f"adaptive age={age} offsets={leader},{parent} sent={sent},{sent} "
                        f"first_ms={leader_first},{parent_first} "
                        f"last_ms={leader_first+3000},{parent_first+3000} retry_expiries=4,4")
            require(not any(line.startswith("release ") for line in lines), "Unexpected release observations")
        else:
            expected = (f"phase age={age} offsets={leader},{parent} sent={sent},{sent} "
                        "retry_expiries=4,4")
    if phase is not None or cadence is not None:
        headers = ("phase ", "adaptive ", "cadence ", "periodic ", "probe replies=")
        require([s for s in lines if s.startswith(headers)] == [expected], "Unexpected probe schedule or counters")
    elif mode.startswith("periodic-"):
        expected = f"periodic age={age} sent={age // 5000 + 4} retry_expiries=4,4"
        require([s for s in lines if s.startswith("periodic ")] == [expected], "Unexpected periodic probes")
    elif mode != "power-cut":
        expected = {"healthy-probe": "15,15 retry_expiries=0,0",
                    "leader-probe": "0,0 retry_expiries=4,0"}.get(mode, "0,0 retry_expiries=4,4")
        require([s for s in lines if s.startswith("probe replies=")] == ["probe replies=" + expected],
                "Unexpected echo or retry counters")
    if mode in ("healthy-probe", "asymmetric-probe"):
        require(lines[-1:] == ["PASS  live primary retained during probe control"], "Control failed")
        return None
    require(lines[-3:] == ["PASS  regrant after restoration drops the old queued packet and delivers the fresh packet once",
                           "PASS  restored router stays secondary and sleepy delivery uses the survivor",
                           "PASS  sleepy proxy recovers after abrupt primary power cut"], "Recovery failed")
    primary = time("standby primary")
    registered = time("original registration observed")
    automatic = not any(line.startswith("explicit rearm") for line in lines)
    ready = time("standby joined" if automatic else "explicit rearm")
    delivered = time("standby delivered" if automatic else "rearmed delivered")
    restored = time("restored router")
    receipt = time("restored delivery")
    require(0 < primary <= registered <= ready < delivered <= ready + 20000, "Invalid handoff timing")
    deadline = 300000 - age
    require(ready < deadline if automatic else ready >= deadline + 5000, "Invalid reservation deadline")
    require(0 < restored <= 200000 and 0 < receipt <= 20000, "Invalid power return timing")
    observed = ready if automatic else ready - 5000
    links = read_links(lines, primary, observed)
    if phase is not None or cadence is not None:
        require(all(t % 100 == 0 for t in (primary, registered, ready, delivered, restored, receipt)),
                "Invalid sampling tick")
        # sendProbe prints the required header on the 25 s tick before
        # checking for a join. The observation loop excludes the 420 s tick.
        require(25000 <= observed < 420000, "Invalid scheduled observation time")
        # The loop observes the listener every 100 ms and the worker acts
        # within one second. An expired token gets a further 5 s hold-off.
        require(registered <= observed <= registered + 1000 and
                (automatic or observed == max(registered, deadline)), "Invalid listener or rearm delay")
        window = lines[lines.index(expected)+1:-3]
        if cadence is not None:
            release = re.fullmatch(r"release via_until_ms=([0-9]+) finite_until_ms=([0-9]+) "
                                   r"age_ms=([0-9]+) resets=2", window[0] if window else "")
            require(release and sum(line.startswith("release ") for line in lines) == 1,
                    "Missing or duplicate release observations")
            via, finite, age_ms = map(int, release.groups())
            after_via = links["removed"] - via
            # via is one tick after the last sampled next hop. The actual
            # transition can differ from that bound by less than one tick.
            require(via % 100 == 0 and links["leader_zero"] == finite < via and
                    90000 <= after_via <= 91000 and 0 <= after_via - age_ms <= 99,
                    "Invalid release timing")
            links.update(via_until=via, finite_until=finite, age_ms=age_ms, after_via=after_via)
            window = window[1:]
        require(len(window) == 9 and window[0].startswith("zero_quality ") and window[1].startswith("links "),
                "Missing scheduled link observations")
        window = window[2:]
        joined = "standby joined" if automatic else "explicit rearm"
        delivery = "standby delivered" if automatic else "rearmed delivered"
        require(window == [f"standby primary by {primary} ms",
                           f"original registration observed by {registered} ms",
                           f"{joined} by {ready} ms", f"{delivery} by {delivered} ms",
                           "PASS  sleepy proxy registers with alternate primary and returns after failback",
                           f"restored router by {restored} ms", f"restored delivery by {receipt} ms"],
                "Unexpected recovery sequence")
    return dict(automatic=automatic, primary=primary, registration=registered, ready=ready, delivery=delivered,
                router_return=restored, post_return_receipt=receipt, **links)


def run(build, mode, seeds):
    directory = build / mode
    directory.mkdir(exist_ok=True)
    results = []
    for seed in range(1, seeds + 1):
        log = directory / f"{seed}.log"
        with log.open("w") as stream:
            proc = subprocess.run([str(build / "openbr-mlr"), "--" + mode],
                                  env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=30)
        if proc.returncode:
            raise SystemExit(f"Nexus {mode} failed for seed {seed}, see {log}")
        row = check(log, mode)
        if row:
            results.append(row)
    if results:
        automatic = sum(row["automatic"] for row in results)
        if mode in ("both-probe", "periodic-30") and automatic != seeds:
            raise SystemExit(f"{mode} trial required rearming")
        if mode == "power-cut" and seeds >= 100 and automatic in (0, seeds):
            raise SystemExit("Passive trials must cover both grant outcomes")
        print(f"{mode} automatic={automatic} rearmed={seeds - automatic} "
              f"{deadline_summary(results, reservation_age(mode))}")
        print(f"{mode} median_ms {link_summary(results)}")
        for field in ("primary", "registration", "delivery", "router_return", "post_return_receipt"):
            for auto in (True, False):
                values = [row[field] for row in results if row["automatic"] == auto]
                if values:
                    print(f"{mode} automatic={auto} {field} min={min(values)} "
                          f"median={statistics.median(values)} max={max(values)} ms")
    print(f"PASS  Nexus {mode}, {seeds} seeds", flush=True)


if __name__ == "__main__":
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    if count < 1:
        raise SystemExit("Specify a positive seed count")
    for scenario in ("power-cut", "leader-probe", "both-probe", "healthy-probe", "asymmetric-probe",
                     "periodic-30", "periodic-90"):
        run(Path(sys.argv[1]).resolve(), scenario, count)
