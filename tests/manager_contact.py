"""Pair simulated peer-leader observations with passive radio reunions."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import sys

from manager_second import END, SECONDS, before, read, run_mode
from manager_silence import modes, observation

GAPS = (119, 130, 135, 150)


def compare(build, seed, gap, execute=run_mode):
    passive = modes(gap)[0]
    proof = f"leader-proof-{gap}"
    control = execute(build, seed, passive)
    log = execute(build, seed, proof)
    initial, original, _ = read(control, passive, gap=gap)
    first, rows, stats = read(log, proof, gap=gap)
    trigger, evidence = observation(log, False, 120000)

    def require(ok):
        if not ok:
            raise RuntimeError(f"unmatched gateway observation: {log}")

    require(initial == first and (trigger, evidence) == observation(control, False, 120000))
    lines = log.read_text().splitlines()
    pins = [line for line in lines if line.startswith("contact_pin ")]
    require(pins == [f"contact_pin ms={first[0][1]['commit']+10000} pinned=1"])
    decisions = [line for line in lines if line.startswith("contact_decision ")]
    require(len(decisions) == int(trigger is not None))
    passive_lines = control.read_text().splitlines()

    def observed(prefix):
        return trigger is not None and any(
            gap*1000 < int(line.split()[1][3:])-END*1000 <= trigger+500
            for line in passive_lines if line.startswith(prefix))

    cycle = 0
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
        if cycle:
            require(0 < stats["elected"] <= when-age)
            roles = [int(role) for stamp, role in re.findall(r"second_role ms=(\d+) role=(\d+)", log.read_text())
                     if int(stamp) <= when-age]
            require(roles and roles[-1] == 4)
            require(before(rows, when-1) == before(original, when-1))
    if not cycle:
        require(original == rows)

    def losses(samples):
        return sum(arrival < 0 for _, _, arrival in samples[gap:SECONDS])

    lost, base = losses(rows), losses(original)
    # Bound the potential coverage of a longer wait on unchanged traces.
    unresolved = bool(trigger and not cycle and lost)
    sightings = [int(line.split("=")[1])-END*1000 for line in lines if line.startswith("contact_advert ms=")]
    return dict(unresolved=unresolved, absent=unresolved and not sightings,
                delayed=unresolved and any(trigger+500 < t <= trigger+5000 for t in sightings),
                rx=observed("contact_rx "), attach=observed("contact_attach "),
                trigger=trigger is not None, cycle=cycle, passive=base, lost=lost,
                late=sum(arrival > (i+1)*1000 for i, (_, _, arrival) in enumerate(rows[gap:SECONDS], gap)),
                tail=sum(arrival < 0 for _, _, arrival in rows[SECONDS:]),
                improved=lost < base, worse=lost > base)


def summarize(gap, trials):
    if any(t["worse"] for t in trials) or (gap >= 130 and not any(t["improved"] for t in trials)):
        raise RuntimeError(f"gateway recovery regression at {gap}s")
    print(f"leader-proof-{gap}", *(f"{k}={sum(t[k] for t in trials)}" for k in trials[0]))


def main(build):
    (build / "manager-return").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for gap in GAPS:
            trials = list(pool.map(lambda seed: compare(build, seed, gap), range(1, 101)))
            summarize(gap, trials)
    print("PASS  matched gateway leader observations and passive reunions")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
