"""Match first wired requests after cable loss against child registration in Nexus."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
import re
import subprocess
from typing import NamedTuple


REPORTS = ("report", "denied", "late")
CHILD_TRAFFIC = ("upstream", *REPORTS)
CONTROLLER = ("limited", "single", "train")


class Result(NamedTuple):
    child: int
    installed: int
    rio: int
    parent: int
    sent: int
    outcome: str
    retry: int
    eligible: int
    recovered: int
    report: int
    control: int


def run(job):
    build, poll, high, seed, gate, timers = job
    mode = "cable-high-wired" if high else "cable-wired"
    path = build / f"takeover-{poll}-{mode}-{gate}"
    path.mkdir(exist_ok=True)
    log = path / f"{seed}.log"
    with log.open("w") as out:
        result = subprocess.run([build / "openbr-renumber", "--radio-only", "--" + mode,
                                 "--takeover", gate, "--poll-ms", str(poll)],
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed)),
                                stdout=out, stderr=subprocess.STDOUT, timeout=30)
    text = log.read_text()
    if result.returncode or not text.endswith("PASS  wired takeover\n"):
        raise ValueError(f"Nexus failed in {log}")
    timeout, delay = timers
    if (text.count(f"external_poll_ms={poll}\n") != 1 or
            text.count(f"query_timeout={timeout} retry_delay={delay} maximum=120\n") != 1):
        raise ValueError(f"Unexpected poll or address query configuration in {log}")
    row, = re.findall(rf"^takeover gate={gate} rio=(\d+) child=(\d+) installed=(\d+) sent=(\d+) reply=(\d+)\n"
                      r"parent=(\d+) query=(\d+) retry=(\d+) cached=(\d+)$", text, re.M)
    rio, child, installed, sent, reply, parent, query, retry, cached = map(int, row)
    eligible = [child]
    if gate != "child":
        eligible.append((rio + 99) // 100 * 100)
    if gate in ("cold", "registered"):
        eligible.append(installed)
    if gate == "registered":
        eligible.append(parent)
    if sent != max(eligible) + (500 if gate == "settled" else 0):
        raise ValueError(f"Wrong send time in {log}")
    eligible_again = recovered = 0
    if sent < installed:
        outcome = "ingress"
        valid = not (reply or query or retry or cached)
    elif reply:
        outcome = "delivered"
        valid = reply >= sent and cached and not retry
    else:
        outcome = "unresolved"
        # The resolver runs on a one-second ticker. Cache inspection
        # samples the first transition on a 100 ms boundary.
        if not (sent < parent <= retry and (timeout - 1)*1000 <= retry - sent <= timeout*1000 + 100):
            raise ValueError(f"Expected a query before observed registration in {log}")
        recovery, = re.findall(r"^eligible=(\d+) recovered=(\d+)$", text, re.M)
        eligible_again, recovered = map(int, recovery)
        if gate in CHILD_TRAFFIC:
            learned, = re.findall(r"^learned=(\d+) id=3$", text, re.M)
            valid = (sent < query < retry < int(learned) <= retry + 1000 <= recovered and
                     not eligible_again and cached)
        else:
            valid = (sent < query < retry < eligible_again and
                     abs(eligible_again - retry - delay*1000) <= 100)
            if gate == "limited":
                valid = valid and not (cached or recovered)
            else:
                valid = valid and eligible_again < cached and recovered >= eligible_again
    commands = re.findall(r"^commands? .*", text, re.M)
    if gate in CONTROLLER and outcome == "unresolved":
        wait = eligible_again - retry
        attempts = [] if gate == "single" else list(range(1000, wait, 1000))
        if gate != "limited":
            attempts.append(wait)
        expected = [f"command n={i} offset={t} eligible={int(t == wait)}"
                    for i, t in enumerate(attempts, 1)]
        expected.append(f"commands submitted={len(attempts)} received={int(gate != 'limited')} "
                        f"attempt={len(attempts) if recovered else 0} "
                        f"offset={recovered - retry if recovered else 0}")
        valid = valid and commands == expected
    elif commands:
        raise ValueError(f"Unexpected controller probes in {log}")
    report = control = 0
    cold = re.findall(r"^cold .*", text, re.M)
    if gate == "cold":
        summary, = re.findall(r"^cold submitted=(\d+) attempt=(\d+) child_ms=(\d+) host_ms=(\d+)$", text, re.M)
        count, delivered, control, report = map(int, summary)
        # First scheduled send at or after retry eligibility, without
        # steering the simulated client from the resolver observation.
        expected_count = 1 + ((eligible_again - sent + 9999) // 10000 if retry else 0)
        valid = valid and delivered == count == expected_count and (count - 1)*10000 <= control < report < count*10000
        valid = valid and (recovered or reply) == sent + report and cached > sent + (count - 1)*10000
        valid = valid and cold == [f"cold n={i+1} offset={i*10000}" for i in range(expected_count)] + [
            f"cold submitted={count} attempt={count} child_ms={control} host_ms={report}"]
    elif cold:
        raise ValueError(f"Unexpected cold probes in {log}")
    udp = re.findall(r"^udp .*|^control .*", text, re.M)
    if outcome == "unresolved" and gate in REPORTS:
        allowed = int(gate != "denied")
        sent_count = 2 if gate == "late" else 1
        times, = re.findall(r"^report_ms=(\d+) control_ms=(\d+)$", text, re.M)
        report, control = map(int, times)
        if allowed:
            earliest = 10000 if gate == "late" else 0
            if gate == "late":
                valid = valid and recovered - retry < earliest
            valid = valid and earliest <= report < earliest + 1000 and control >= max(report, recovered - retry)
        else:
            valid = valid and not (report or control)
        valid = valid and udp == [
            f"udp sent={sent_count} router={sent_count} emitted={allowed} host={allowed}",
            f"control sent=1 attempted=1 forwarded={allowed} child={allowed}"]
    elif udp:
        raise ValueError(f"Unexpected service traffic in {log}")
    origin = sent if gate == "cold" else retry
    if max(rio, child, installed, parent, sent, reply, query, retry, cached, eligible_again,
           recovered, origin + report, origin + control) > 40000:
        raise ValueError(f"Observation outside the cable trace in {log}")
    if gate in (*CONTROLLER, "cold") and cached:
        receipt = sent + control if gate == "cold" else (recovered or reply)
        valid = valid and cached <= (receipt + 99) // 100 * 100
    if not valid:
        raise ValueError(f"Unexplained result in {log}")
    if gate in ("registered", "settled") and outcome != "delivered":
        raise ValueError(f"Lost ready request in {log}")
    return Result(child, installed, rio, parent, sent, outcome, retry, eligible_again, recovered, report, control)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--board-timers", action="store_true")
    focus = parser.add_mutually_exclusive_group()
    focus.add_argument("--reports", action="store_true", help="only run the silent and UDP report comparison")
    focus.add_argument("--controller", action="store_true", help="only compare silent-child controller probes with echo")
    args = parser.parse_args()
    timers = (3, 15) if args.board_timers else (6, 4)
    seeds = range(1, 101) if args.full else (1, 4, 16, 86)
    gates = ("advertised",)
    if not args.controller:
        gates += REPORTS
    if not args.reports:
        gates += (*CONTROLLER, "cold")
    if not (args.reports or args.controller):
        gates += ("child", "registered", "settled", "upstream")
    timeouts = identical = blocked = delivered = 0
    differences = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for poll, high in product((250, 1000, 5000), (False, True)):
            jobs = product([args.build.resolve()], [poll], [high], seeds, gates, [timers])
            rows = list(pool.map(run, jobs))
            for start in range(0, len(rows), len(gates)):
                matched = rows[start:start+len(gates)]
                if len({row[:2] for row in matched}) != 1:
                    raise ValueError(f"Child or policy changed across gates: {matched}")
                # Every intervention follows the same first timeout.
                for gate, result in zip(gates, matched):
                    if gate in CHILD_TRAFFIC + CONTROLLER and matched[0][:7] != result[:7]:
                        raise ValueError(f"Unmatched {gate} control: {matched}")
                    if gate == "cold" and matched[0].outcome != "ingress" and matched[0][:8] != result[:8]:
                        raise ValueError(f"First UDP and echo resolver observations differ: {matched}")
                if matched[0].outcome == "unresolved":
                    timeouts += 1
                    if not args.controller:
                        replies = {matched[gates.index(g)].recovered for g in REPORTS}
                        identical += len(replies) == 1
                    if not args.reports:
                        limited, single, train = (matched[gates.index(g)] for g in CONTROLLER)
                        if not (limited.eligible == single.eligible == train.eligible == matched[0].eligible):
                            raise ValueError(f"Retry eligibility changed: {matched}")
                        blocked += len(range(1000, train.eligible - train.retry, 1000))
                        delivered += 1
                        differences.append(train.recovered - single.recovered)
            for i, gate in enumerate(gates):
                group = rows[i::len(gates)]
                counts = Counter(row.outcome for row in group)
                if poll == 5000 and gate == "advertised" and not counts["unresolved"]:
                    raise ValueError("Missing sleepy-child query timeout control")
                print(f"poll={poll} custom={high} gate={gate} {dict(counts)}", flush=True)
                if gate == "cold":
                    for attempt in sorted({r.report // 10000 + 1 for r in group}):
                        replies = [r.report for r in group if r.report // 10000 + 1 == attempt]
                        print(f"  LAN reply on attempt {attempt}: {len(replies)} in {min(replies)}..{max(replies)} ms")
                unresolved = [r for r in group if r.outcome == "unresolved"]
                if unresolved:
                    for label in ("retry", "eligible", "recovered", "report", "control"):
                        if gate == "limited" and label == "recovered":
                            continue
                        if label in ("report", "control"):
                            if gate in ("report", "late"):
                                times = [getattr(r, label) for r in unresolved]
                                print(f"  {label} after timeout={min(times)}..{max(times)} ms")
                            continue
                        if label == "eligible" and gate in CHILD_TRAFFIC:
                            continue
                        values = [getattr(r, label) - r.sent for r in unresolved]
                        print(f"  {label}={min(values)}..{max(values)} ms")
    if not args.controller:
        print(f"Identical echo recovery across all three UDP schedules: {identical}/{timeouts} timeouts")
    if differences:
        print(f"Early commands undelivered per schedule={blocked} eligible deliveries per schedule={delivered}")
        print(f"Paired train minus single delivery={min(differences)}..{max(differences)} ms")
    print(f"PASS  {len(seeds)*len(gates)*6} first-request cable simulations")


if __name__ == "__main__":
    main()
