"""Pair simulated peer-leader observations with passive radio reunions."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_second import END, SECONDS, before, read, run_mode
from manager_silence import modes, observation

GAPS = (119, 130, 135, 150)


def classify(routers, ms):
    """Prefer direct evidence anywhere in the decision's current polling interval."""
    fresh = [(t, pinned, leader) for t, pinned, leader in routers if 0 <= ms-t < 100]
    direct = [t for t, pinned, leader in fresh if pinned and leader]
    if direct:
        return "direct", max(direct)
    if not fresh:
        raise RuntimeError("missing fresh router observation")
    leaders = [t for t, _, leader in fresh if leader]
    if leaders:
        return "other_leader", max(leaders)
    return "relay", max(r[0] for r in fresh)


def loss_stages(lines, rows, gap):
    """Separate manager qualification from prefix installation and delivery."""
    changes = []
    for line in lines:
        if line.startswith("gate "):
            match = re.fullmatch(r"gate ms=(\d+) running=([01]) role=[1-4]", line)
            if not match:
                raise RuntimeError("invalid routing manager change")
            changes.append((int(match[1])-END*1000, int(match[2])))
    running = True
    change = 0
    counts = dict(stopped=0, prefixes=0, unseen=0, unanswered=0)
    for i, (state, seen, arrival) in enumerate(rows[:SECONDS]):
        while change < len(changes) and changes[change][0] <= i*1000:
            stamp, enabled = changes[change]
            if running == enabled or (change and stamp < changes[change-1][0]):
                raise RuntimeError("inconsistent routing manager history")
            running = enabled
            change += 1
        if state[3] == "1" and not running:
            raise RuntimeError("installed while manager stopped")
        if i < gap or arrival >= 0:
            continue
        if state[3] == state[4] == "0":
            counts["prefixes" if running else "stopped"] += 1
        else:
            counts["unseen" if seen < 0 else "unanswered"] += 1
    return counts


def compare(control, log, gap, *, foreign=False):
    passive = modes(gap)[0]
    proof = f"leader-foreign-{gap}" if foreign else f"leader-proof-{gap}"
    initial, original, _ = read(control, passive, gap=gap)
    first, rows, stats = read(log, proof, gap=gap)
    trigger, evidence = observation(log, False, 120000)

    def require(ok):
        if not ok:
            raise RuntimeError(f"unmatched gateway observation: {log}")

    require(initial == first and (trigger, evidence) == observation(control, False, 120000))
    lines = log.read_text().splitlines()
    require([line for line in lines if line.startswith("contact_mode ")] == [f"contact_mode foreign={int(foreign)}"])
    pins = [line for line in lines if line.startswith("contact_pin ")]
    require(pins == [f"contact_pin ms={first[0][1]['commit']+10000} pinned=1"])
    decisions = [line for line in lines if line.startswith("contact_decision ")]
    require(len(decisions) == int(trigger is not None))
    passive_lines = control.read_text().splitlines()

    def observed(prefix):
        return trigger is not None and any(
            gap*1000 < int(line.split()[1][3:])-END*1000 <= trigger+500
            for line in passive_lines if line.startswith(prefix))

    routers = []
    for line in lines:
        if line.startswith("foreign_router "):
            match = re.fullmatch(r"foreign_router ms=(\d+) pinned=([01]) leader=([01])", line)
            require(foreign and match)
            routers.append(tuple(map(int, match.groups())))
    if foreign:
        require([t for t, _, _ in routers] ==
                [int(line.split("=")[1]) for line in lines if line.startswith("contact_advert ")])
    cycle = unconfirmed = 0
    source = None
    if decisions:
        match = re.fullmatch(r"contact_decision ms=(\d+) eligible=([01]) age=(-1|\d+) cycle=([01])", decisions[0])
        require(match)
        ms, eligible, age, cycle = map(int, match.groups())
        when = ms - END*1000
        require(gap*1000 < trigger <= when <= trigger+500 and when % 100 == 0)
        adverts = [int(line.split("=")[1]) for line in lines[:lines.index(decisions[0])]
                   if line.startswith("contact_advert ms=")]
        fresh = [stamp for stamp in adverts if 0 <= ms-stamp < 100]
        require(age == (ms-max(fresh) if fresh else -1))
        require(cycle == (eligible and age >= 0))
        require(not eligible or cycle or when == trigger+500)
        require(not any(trigger+END*1000-100 < t <= ms-100 for t in adverts))
        if cycle:
            source, stamp = classify(routers[:len(adverts)], ms) if foreign else ("direct", ms-age)
            observed_ms = stamp - END*1000
            roles = [int(role) for stamp, role in re.findall(r"second_role ms=(\d+) role=(\d+)", log.read_text())
                     if int(stamp) <= observed_ms]
            unconfirmed = not (0 < stats["elected"] <= observed_ms and roles and roles[-1] == 4)
            require(source != "direct" or not unconfirmed)
            require(before(rows, when-1) == before(original, when-1))
    if not cycle:
        require(original == rows)

    def losses(samples):
        return sum(arrival < 0 for _, _, arrival in samples[gap:SECONDS])

    lost, base = losses(rows), losses(original)
    # Bound the potential coverage of a longer wait on unchanged traces.
    unresolved = bool(trigger and not cycle and lost)
    sightings = [int(line.split("=")[1])-END*1000 for line in lines if line.startswith("contact_advert ms=")]
    stages = loss_stages(lines, rows, gap)
    require(sum(stages.values()) == lost)
    return dict(**stages, relay=source == "relay", other_leader=source == "other_leader",
                unconfirmed=unconfirmed,
                unresolved=unresolved, absent=unresolved and not sightings,
                delayed=unresolved and any(trigger+500 < t <= trigger+5000 for t in sightings),
                rx=observed("contact_rx "), attach=observed("contact_attach "),
                trigger=trigger is not None, cycle=cycle, passive=base, lost=lost,
                late=sum(arrival > (i+1)*1000 for i, (_, _, arrival) in enumerate(rows[gap:SECONDS], gap)),
                tail=sum(arrival < 0 for _, _, arrival in rows[SECONDS:]),
                improved=lost < base, worse=lost > base)


def summarize(gap, trials, *, foreign=False):
    if any(t["worse"] for t in trials) or (gap >= 130 and not any(t["improved"] for t in trials)):
        raise RuntimeError(f"gateway recovery regression at {gap}s")
    mode = "foreign" if foreign else "proof"
    print(f"leader-{mode}-{gap}", *(f"{k}={sum(t[k] for t in trials)}" for k in trials[0]))


def paired(build, seed, gap, execute=run_mode):
    control = execute(build, seed, modes(gap)[0])
    direct = compare(control, execute(build, seed, f"leader-proof-{gap}"), gap)
    foreign = compare(control, execute(build, seed, f"leader-foreign-{gap}"), gap, foreign=True)
    return direct, foreign


def summarize_pairs(gap, pairs):
    direct, foreign = zip(*pairs)
    summarize(gap, direct)
    summarize(gap, foreign, foreign=True)
    delta = [b["lost"]-a["lost"] for a, b in pairs]
    if any(t["unconfirmed"] for t in foreign) or any(x > 0 for x in delta):
        raise RuntimeError(f"foreign observation preceded promotion or increased losses at {gap}s")
    if gap == 150 and not any(t["relay"] and x < 0 for t, x in zip(foreign, delta)):
        raise RuntimeError("missing recovery from a nonleader advertisement")
    print(f"foreign vs direct gap={gap} fewer={sum(x < 0 for x in delta)} more={sum(x > 0 for x in delta)}")


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for gap in GAPS:
            trials = list(pool.map(lambda seed: paired(build, seed, gap), range(1, 101)))
            summarize_pairs(gap, trials)
    print("PASS  matched gateway leader observations and passive reunions")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
