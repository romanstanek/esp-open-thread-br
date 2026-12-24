"""Replay the two sides of simulated power restoration from a single Nexus tap."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv6Address, IPv6Network
import os
from pathlib import Path
import re
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

from renumber_cut_nexus import MACS, MS, ROUTERS, SECOND, ethernet, verify_cut
from renumber_cut import sampler
from renumber_overlap import overlap
import renumber_second
from renumber_second_routes import verify_routes
from renumber_wired import remaining_at_requests, wired, request_signature
from withdrawal_wire import ALL_NODES, ALL_NODES_MAC, direct_ra

A, B = (bytes.fromhex(mac.replace(":", "")) for mac in MACS)


def after_return(frames, old, new, enable, high):
    winner, losing = (old, new) if high else (new, old)
    first = {}
    low = zero = None
    for stamp, frame in frames:
        if frame[12:14] != b"\x86\xdd" or not direct_ra(frame[14:]):
            continue
        source = frame[6:12]
        assert source in (A, B) and (source != A or stamp >= enable)
        assert frame[:6] == ALL_NODES_MAC and frame[38:54] == ALL_NODES
        assert IPv6Address(frame[22:38]) == ROUTERS[int(source == B)]
        for prefix in (winner, losing):
            matches = list(sampler["routes"](frame, prefix, check_source=True, with_preference=True))
            if not matches:
                continue
            assert len(matches) == 1
            _, life, preference = matches[0]
            if prefix == winner:
                assert 300 < life < 0xffffffff
                assert not high or stamp >= enable
                if stamp >= enable:
                    first.setdefault(source, stamp)
                continue
            # B can still send a periodic NEW before A reclaims OLD.
            assert high and source == B
            if life > 300:
                assert low is None and life != 0xffffffff
                continue
            assert stamp >= enable and preference == -1
            if life:
                assert zero is None
                if low is None:
                    low = stamp
                assert 299*SECOND < stamp - low + life*SECOND <= 300*SECOND
            else:
                assert low is not None and stamp >= low + 299*SECOND
                if zero is None:
                    zero = stamp
    assert set(first) == {A, B}
    if high:
        assert zero is not None and zero - low <= 310*SECOND
    return first, low, zero


def expiry(frames, failure, old, new, automatic, output):
    (peers,) = re.findall(r"^wired old=(\S+) new=(\S+)$", output, re.M)
    reply = renumber_second.verify_final(frames, failure, *map(IPv6Address, peers))
    assert [line for line in output.partition("second cut_ms=")[2].splitlines() if line.startswith("wired id=")] == [
        "wired id=11 via=A attempted=1 accepted=0 return=- emitted=0 delay=0",
        f"wired id=12 via=A attempted=1 accepted=1 return=A emitted=1 delay={reply}"]
    (times,) = re.findall(r"^expiry release_ms=(\d+) preferred_ms=(\d+) deprecated_ms=(\d+) removed_ms=(\d+)$",
                          output, re.M)
    release, preferred, deprecated, removed = map(int, times)
    assert 60000 < release <= 2100000
    metrics = dict(release_ms=release, final_reply_ms=reply)
    if automatic:
        assert 60000 < preferred <= removed <= 2100000 and 60000 < deprecated < removed
        assert abs(removed - deprecated - 300000) <= 100
        metrics.update(preferred_ms=preferred, deprecated_ms=deprecated, removed_ms=removed)
    else:
        assert preferred == deprecated == removed == 0
    routes = verify_routes(frames, failure, old, new, automatic)
    metrics.update({f"rio_{key}_ms": (t - failure) // MS for key, t in routes.items() if t is not None})
    if automatic:
        metrics["no_preferred_ms"] = max(0, preferred - deprecated)
        metrics["zero_minus_removed_ms"] = metrics["rio_zero_ms"] - removed
        metrics["preferred_minus_release_ms"] = preferred - release
    return metrics


def first_old_rio(frames, failure, old):
    """Find A's first renewed OLD route visible on Ethernet in a short retry capture."""
    prefix = IPv6Network((old, 64), strict=False)
    for stamp, frame in frames:
        if stamp < failure or frame[12:14] != b"\x86\xdd" or not direct_ra(frame[14:]):
            continue
        assert frame[6:12] == A and IPv6Address(frame[22:38]) == ROUTERS[0]
        assert frame[:6] == ALL_NODES_MAC and frame[38:54] == ALL_NODES
        matches = list(sampler["routes"](frame, prefix, check_source=True, with_preference=True))
        if matches:
            ((_, life, _),) = matches
            assert 300 < life < 0xffffffff
            return (stamp - failure) // MS
    raise AssertionError("no recovered OLD route in retry capture")


def retry_trials(result, frames, failure, late, seed):
    (peers,) = re.findall(r"^wired old=(\S+) new=(\S+)$", result.stdout, re.M)
    old, new = map(IPv6Address, peers)
    deprecated = late["deprecated_ms"]

    def capture_trial(flag):
        with TemporaryDirectory() as tmp:
            capture = Path(tmp) / "gap.pcapng"
            trial = subprocess.run([*result.args[:-1], flag], cwd=tmp, text=True, capture_output=True,
                                   timeout=30, env=dict(os.environ, OT_NEXUS_SEED=str(seed),
                                                       OT_NEXUS_PCAP_FILE=str(capture)))
            if trial.returncode:
                raise RuntimeError((trial.stdout + trial.stderr)[-600:])
            observed = list(ethernet(capture.read_bytes()))
        return observed, trial.stdout

    trials = []
    for delayed, flag in enumerate(("--probe-gap", "--gap-delayed")):
        observed, output = capture_trial(flag)
        row = renumber_second.verify_retry(observed, frames, failure, deprecated, new, old, output, delayed)
        (polls,) = re.findall(r"^retry_polls before_send=(\d+) through_delivery=(\d+)$", output, re.M)
        row["sent_polls"], row["delivery_polls"] = map(int, polls)
        assert row["sent_polls"] <= row["delivery_polls"]
        trials.append((row, observed))
    (ready, first), (later, second) = trials
    for key in ("installed_ms", "registered_ms", "preferred_ms", "thread_ms", "installed_old"):
        assert ready[key] == later[key]
    cutoff = failure + ready["sent_ms"] * MS
    assert [(t, f) for t, f in first if t < cutoff] == [(t, f) for t, f in second if t < cutoff]
    assert request_signature(first, 11) == request_signature(second, 11)
    assert later["sent_ms"] == deprecated + 10000
    # Use the delayed run so the early retry cannot change the observed advertisement.
    rio = first_old_rio(second, failure, old)
    for label, flag, hold in (("trigger", "--gap-rio", 0), ("wait", "--gap-rio-wait", 5000)):
        observed, output = capture_trial(flag)
        assert first_old_rio(observed, failure, old) == rio > deprecated
        trigger = renumber_second.verify_trigger(observed, frames, failure, deprecated, new, old, output, rio, hold)
        sent = trigger["sent_ms"]
        cutoff = failure + min(sent, later["sent_ms"]) * MS
        assert [(t, f) for t, f in observed if t < cutoff] == [(t, f) for t, f in second if t < cutoff]
        assert request_signature(observed, 11) == request_signature(second, 11)
        for key in ("registered", "preferred"):
            assert trigger[key] == (sent >= later[key + "_ms"])
        answered = trigger["reply_ms"] >= 0
        late.update({f"{label}_after_ms": sent - deprecated,
                     f"{label}_preferred": trigger["preferred"],
                     f"{label}_registered": trigger["registered"],
                     f"{label}_received": int(trigger["child_ms"] >= 0),
                     f"{label}_replied": int(answered),
                     f"{label}_early_reply": int(answered and not trigger["registered"]),
                     f"{label}_ready_miss": int(not answered and trigger["registered"])})
        if hold and answered:
            late["wait_reply_ms"] = trigger["reply_ms"] - deprecated
            late["wait_gain_ms"] = later["reply_ms"] - trigger["reply_ms"]
    gain = later["reply_ms"] - ready["reply_ms"]
    fewer = later["delivery_polls"] - ready["delivery_polls"]
    late.update(thread_ms=ready["thread_ms"], installed_old=ready["installed_old"],
                recovery_delta_ms=ready["preferred_ms"] - late["preferred_ms"],
                installed_after_ms=ready["installed_ms"] - deprecated,
                registered_after_ms=ready["registered_ms"] - deprecated,
                ready_send_ms=ready["sent_ms"] - deprecated,
                ready_reply_ms=ready["reply_ms"] - deprecated,
                delayed_reply_ms=later["reply_ms"] - deprecated,
                child_gain_ms=later["child_ms"] - ready["child_ms"],
                rio_minus_ready_ms=rio - ready["sent_ms"],
                rio_minus_gap_ms=rio - deprecated,
                rio_minus_installed_ms=rio - ready["installed_ms"],
                reply_gain_ms=gain, polls_saved=fewer, large_gain=int(gain >= 1000),
                max_small_delta_ms=abs(gain) if gain < 1000 else 0,
                large_and_fewer=int(gain >= 1000 and fewer > 0),
                registered_last=int(ready["sent_ms"] == ready["registered_ms"]))


def run(binary, seed, trel, mode, early=False, lan=False, *, arm=None, second=False, gap=False, poll=None):
    lan = lan or arm is not None
    options = {None: [], "B": [], "A": ["--via-a"], "steer": ["--steer-a"]}[arm]
    if second:
        assert arm in ("A", "steer")
        if poll is None:
            options.append("--second-cut")
        else:
            assert mode == "auto" and not gap
            period, hold = poll
            assert period in (1000, 5000, 8000) and hold in (0, 5000, 10000, period, "bounded", "report", "denied")
            flag = {0: "--gap-rio", 5000: "--gap-rio-wait", 10000: "--rio-ten",
                    "bounded": "--rio-bounded", "report": "--rio-report",
                    "denied": "--rio-denied"}.get(hold, "--gap-rio-period")
            options.extend(["--late-poll-ms", str(period), flag])
    trial = "wired" if lan else "overlap" if early else "restore"
    early = early or lan
    with TemporaryDirectory() as tmp:
        capture = Path(tmp) / "radio.pcapng"
        transport = [] if trel else ["--radio-only"]
        result = subprocess.run([Path(binary).resolve(), *transport, "--power-cut", f"--{trial}-{mode}", *options],
                                cwd=tmp, text=True, capture_output=True, check=True, timeout=30,
                                env=dict(os.environ, OT_NEXUS_SEED=str(seed), OT_NEXUS_PCAP_FILE=str(capture)))
        frames = list(ethernet(capture.read_bytes()))
    assert "PASS  restored gateway and sleepy child reachable after power return" in result.stdout.splitlines()
    (prefixes,) = re.findall(r"^prefix old=(\S+) new=(\S+)$", result.stdout, re.M)
    old, new = map(IPv6Network, prefixes)
    assert old != new and old.prefixlen == new.prefixlen == 64
    (cut,) = re.findall(r"^tap cut_ms=(\d+)$", result.stdout, re.M)
    (times,) = re.findall(r"^restore power_ms=(\d+) router_ms=(\d+) enable_ms=(\d+) "
                          r"converge_ms=(\d+) removed_ms=(\d+)$", result.stdout, re.M)
    power, router, enable, converge, removed = (int(t) * MS for t in times)
    cut = int(cut) * MS
    assert cut < power < router and enable - router == 3000 * MS
    assert enable - power <= 210 * SECOND and 100 * MS <= converge - enable <= 60 * SECOND
    if second:
        (event,) = re.findall(r"^second cut_ms=(\d+) steer=([01])$", result.stdout, re.M)
        failure = int(event[0]) * MS
        assert failure == enable + 390 * SECOND and int(event[1]) == (arm == "steer")
        early_frames = [(t, f) for t, f in frames if t < failure + 60 * SECOND]
        after = renumber_second.verify(early_frames, failure, result.stdout)
        if poll is None:
            late = expiry(frames, failure, old, new, mode == "auto", result.stdout)
        else:
            (peer,) = re.findall(r"^wired old=(\S+) new=\S+$", result.stdout, re.M)
            late = (frames, failure, IPv6Address(peer), result.stdout)
        if gap and late["no_preferred_ms"]:
            retry_trials(result, frames, failure, late, seed)
        signature = request_signature(frames, 12 if poll is None else 11)
        frames = [(stamp, frame) for stamp, frame in frames if stamp < failure]
    assert all(a[0] <= b[0] for a, b in zip(frames, frames[1:]))
    if early:
        (ages,) = re.findall(r"^overlap old_slaac_low_ms=(\d+) new_slaac_ms=(\d+) old_rio_low_ms=(\d+)$",
                             result.stdout, re.M)
        old_low, preferred, rio_low = (int(t) * MS for t in ages)
        (revival,) = re.findall(r"^overlap revived_ms=(\d+)$", result.stdout, re.M)
        revived = int(revival) * MS
        assert power - preferred == 80 * SECOND and cut < old_low < power < enable < old_low + 300 * SECOND
        assert cut < rio_low < power < enable < rio_low + 300 * SECOND
        first, low, zero, deadline = overlap(frames, old, new, cut, power, enable, mode == "high",
                                             observed_low=rio_low)
        if mode == "auto":
            assert not revived and abs(removed - old_low - 300 * SECOND) <= 100 * MS
        else:
            assert enable < revived <= converge and revived < old_low + 300 * SECOND
    else:
        split = next(i for i, (t, _) in enumerate(frames) if t >= power)
        verify_cut(frames[:split], result.stdout, old, new, return_frames=frames[split:])
        first, low, zero = after_return(frames[split:], old, new, enable, mode == "high")
    # Every displayed delay is relative to power restoration.
    delays = dict(router=router, enabled=enable, converged=converge, a_rio=first[A], b_rio=first[B])
    if mode == "high":
        assert converge < removed <= enable + 350 * SECOND
        delays.update(b_new_low=low, b_new_zero=zero, removed=removed)
    elif early:
        delays.update(b_old_zero=zero, removed=removed)
    else:
        assert removed == 0
    if early:
        delays.update(old_deadline=old_low + 300 * SECOND, b_last_deadline=deadline)
        if revived:
            delays.update(revived=revived)
    row = {name: (stamp - power) // MS for name, stamp in delays.items()}
    if lan:
        winner, loser = (new, old) if mode == "auto" else (old, new)
        replies = wired(frames, winner, loser, removed, result.stdout.partition("second cut_ms=")[0],
                        ingress="A" if arm in ("A", "steer") else "B")
        (delay,) = re.findall(r"^wired thread_loser_reply_ms=(\d+)$", result.stdout, re.M)
        assert int(delay) <= 10100
        (before,) = re.findall(r"^wired checkpoint_ms=(\d+) absent=0$", result.stdout, re.M)
        before = int(before) * MS
        assert converge < before and before + int(delay) * MS < removed
        remaining = remaining_at_requests(frames, loser, before, removed)
        row["wired"] = (remaining[1], replies, int(delay))
        if arm is not None:
            (decision,) = re.findall(r"^return decision_ms=(\d+) steer=([01]) switched_ms=(\d+)$", result.stdout, re.M)
            start, steer, switched = map(int, decision)
            assert start * MS == before + 10100 * MS and steer == (arm == "steer")
            hops = re.findall(r"^return request_ms=(\d+) parent=([AB])$", result.stdout, re.M)
            assert [(int(t) * MS, hop) for t, hop in hops] == [
                (before + 100 * MS, "B"), (removed + 100 * MS, "A" if steer else "B")]
            assert replies == (B, A if steer else B)
            if steer:
                assert start < switched and switched * MS <= removed + 100 * MS
            else:
                assert switched == 0
            latencies = tuple(map(int, re.findall(r"^wired id=[24] .* delay=(\d+)$", result.stdout, re.M)))
            assert len(latencies) == 2
            child = [tuple(map(int, fields)) for fields in re.findall(
                r"^return child_id=(\d+) delay_ms=(\d+) polls=(\d+)$", result.stdout, re.M)]
            assert [i for i, _, _ in child] == [2, 4]
            assert all(d <= total for (_, d, _), total in zip(child, latencies))
            row["child"] = child
            row["pair"] = (cut, power, router, enable, converge, old_low, preferred, rio_low, revived,
                           request_signature(frames, 4), [(t, f) for t, f in frames if t < before])
            row["before_decision"] = [(t, f) for t, f in frames if t < start * MS]
            row["latencies"] = latencies
            row["switch_ms"] = switched - start if steer else None
            if second:
                selected = re.findall(r"^second id=\d+ via=A selected=([AB]) ", result.stdout, re.M)
                retries = [int(n) for n in re.findall(r"^second id=.* retries=(\d+) ", result.stdout, re.M)]
                assert len(selected) == len(retries) == 6
                (switch,) = re.findall(r"^second parent_a_ms=(\d+)$", result.stdout, re.M)
                switch = int(switch)
                assert switch % 100 == 0 and selected == ["A" if i * 10000 >= switch else "B" for i in range(6)]
                first_id = 5 + after.index(True)
                (first_delay,) = re.findall(rf"^second id={first_id} .* reply_ms=(\d+)$", result.stdout, re.M)
                row["first_reply_ms"] = (first_id - 5) * 10000 + int(first_delay)
                row["parent_a_ms"] = switch
                row["expiry"] = late
                row["second"] = (signature, after, selected, retries)
    return row


def compare(binary, seed, trel, mode):
    survivor, returned, steered = [run(binary, seed, trel, mode, arm=arm) for arm in ("B", "A", "steer")]
    assert survivor["pair"] == returned["pair"] == steered["pair"]
    assert returned["before_decision"] == steered["before_decision"]
    assert returned["latencies"][0] == steered["latencies"][0]
    assert returned["child"][0] == steered["child"][0]
    delta = steered["latencies"][1] - returned["latencies"][1]
    _, control, polls = returned["child"][1]
    _, intervention, new_polls = steered["child"][1]
    outbound = intervention - control
    if abs(delta) >= 1000:
        print(f"outlier {mode} seed={seed} child_ms={control}->{intervention} polls={polls}->{new_polls} "
              f"total_delta_ms={delta} return_delta_ms={delta-outbound}")
    return dict(first_A_minus_B=returned["latencies"][0] - survivor["latencies"][0],
                second_A_minus_B=returned["latencies"][1] - survivor["latencies"][1],
                second_steer_minus_A=delta, child_delta=outbound, return_delta=delta-outbound,
                parent_switch=steered["switch_ms"])


def second_cut(binary, seed, trel, mode):
    baseline, steered = [run(binary, seed, trel, mode, arm=arm, second=True) for arm in ("A", "steer")]
    assert baseline["pair"] == steered["pair"]
    assert baseline["before_decision"] == steered["before_decision"]
    assert baseline["child"][0] == steered["child"][0]
    assert baseline["latencies"][0] == steered["latencies"][0]
    packets, replies, hops, retries = baseline["second"]
    other, delivered, selected, expiries = steered["second"]
    assert packets == other
    assert all(delivered) and selected == ["A"] * 6
    assert hops[0] == "B" and replies[-1]
    assert tuple(hop == "A" for hop in hops) == replies
    assert retries == [int(not received) for received in replies] and not any(expiries)
    metrics = dict(
        default_replies=sum(replies), steered_replies=sum(delivered),
        default_retries=sum(retries), steered_retries=sum(expiries),
        default_parent_a_ms=baseline["parent_a_ms"], default_first_ms=baseline["first_reply_ms"],
        steered_first_ms=steered["first_reply_ms"],
        default_B_selections=hops.count("B"))
    for label, run_data in (("default", baseline), ("steered", steered)):
        metrics.update({f"{label}_{k}": v for k, v in run_data["expiry"].items()})
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("--trel", action="store_true", help="use a TREL-enabled Nexus build")
    trials = parser.add_mutually_exclusive_group()
    trials.add_argument("--overlap", action="store_true", help="restore 80 s after NEW becomes preferred")
    trials.add_argument("--wired", action="store_true", help="compare wired and Thread echoes during overlap")
    trials.add_argument("--compare", action="store_true", help="pair survivor, restored and steered ingress trials")
    trials.add_argument("--second-cut", action="store_true", help="power down B after A returns, with and without steering")
    trials.add_argument("--probe-gap", action="store_true", help="probe deprecated NEW during automatic renumbering")
    parser.add_argument("--seeds", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.seeds <= 100:
        parser.error("choose 1 to 100 seeds")
    transport = "TREL" if args.trel else "radio-only"
    if args.probe_gap:
        for arm in ("A", "steer"):
            def probe(seed):
                try:
                    return run(args.binary, seed, args.trel, "auto", arm=arm, second=True, gap=True)["expiry"]
                except Exception as error:
                    raise RuntimeError(f"Nexus gap {arm} seed {seed}") from error

            with ThreadPoolExecutor(max_workers=3) as pool:
                samples = [row for row in pool.map(probe, range(1, args.seeds + 1)) if row["no_preferred_ms"]]
            if not samples:
                print(f"SKIP  Nexus gap {arm}, no sampled gap in {args.seeds} {transport} seeds")
                continue
            for key in ("thread_ms", "installed_old", "recovery_delta_ms", "installed_after_ms", "registered_after_ms",
                        "ready_send_ms", "ready_reply_ms", "delayed_reply_ms", "child_gain_ms", "reply_gain_ms",
                        "rio_minus_ready_ms", "rio_minus_gap_ms", "rio_minus_installed_ms",
                        "trigger_after_ms", "trigger_preferred", "trigger_registered", "trigger_received",
                        "trigger_replied", "trigger_early_reply", "trigger_ready_miss",
                        "wait_after_ms", "wait_preferred", "wait_registered", "wait_received", "wait_replied",
                        "wait_early_reply", "wait_ready_miss", "wait_reply_ms", "wait_gain_ms",
                        "polls_saved", "large_gain", "max_small_delta_ms", "large_and_fewer", "registered_last"):
                values = [row[key] for row in samples if key in row]
                if not values:
                    continue
                print(f"{arm} {key} min={min(values)} median={median(values)} max={max(values)} "
                      f"total={sum(values)} zeros={values.count(0)} negative={sum(v < 0 for v in values)}")
            print(f"PASS  Nexus gap {arm}, {len(samples)} matched trials in {args.seeds} {transport} seeds")
        raise SystemExit
    trial = next((name for name in ("second_cut", "compare", "wired", "overlap") if getattr(args, name)), "restore")
    for mode in ("auto", "high"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            worker, options = (compare, ()) if args.compare else (run, (args.overlap, args.wired))
            if args.second_cut:
                worker, options = second_cut, ()
            runs = [pool.submit(worker, args.binary, seed, args.trel, mode, *options)
                    for seed in range(1, args.seeds + 1)]
            results = []
            for seed, future in enumerate(runs, 1):
                try:
                    results.append(future.result())
                except Exception as error:
                    raise RuntimeError(f"Nexus {trial}-{mode} failed at seed {seed}") from error
        if args.wired:
            samples = [row.pop("wired") for row in results]
            print(f"wired-{mode} B lifetime remaining at removal "
                  f"positive={sum(t > 0 for t, _, _ in samples)}/{len(samples)} "
                  f"max={max(t for t, _, _ in samples)} ms "
                  f"winner via B={sum(pair.count(B) for _, pair, _ in samples)}/{2 * len(samples)} "
                  f"max thread echo={max(delay for _, _, delay in samples)} ms")
        for name in results[0]:
            times = [row[name] for row in results]
            if args.second_cut:
                print(f"{trial}-{mode} {name} min={min(times)} median={median(times)} max={max(times)} "
                      f"total={sum(times)} positive={sum(t > 0 for t in times)}")
            elif args.compare:
                print(f"{trial}-{mode} {name} min={min(times)} median={median(times)} max={max(times)} ms "
                      f"unchanged={times.count(0)}")
            else:
                print(f"{trial}-{mode} {name} min={min(times)} max={max(times)} ms after power return")
        if args.overlap or args.wired:
            withdrawal = "b_new_zero" if mode == "high" else "b_old_zero"
            for label, key in (("zero", withdrawal), ("last positive deadline", "b_last_deadline")):
                gaps = [row[key] - row["removed"] for row in results]
                print(f"{trial}-{mode} B {label} minus child removal min={min(gaps)} max={max(gaps)} ms "
                      f"later={sum(gap > 0 for gap in gaps)}/{len(gaps)}")
        print(f"PASS  Nexus {trial}-{mode} advertisements, {len(results)} {transport} seeds")
