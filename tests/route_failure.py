"""Interrupted collector replay. Inputs are entirely synthetic."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from soak_fixtures import wired

tool = Path(__file__).resolve().parents[1] / "tools" / "route-expiry.py"
start = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)


def event(t, **kwargs):
    return dict(utc=(start + timedelta(seconds=t)).isoformat(), **kwargs)


timeline = [event(0, mode="smoke", span=60, interval=30), event(1, sample=0),
            event(9, probes=0, results=dict(s1232=True, w8=True, p=True, m=False)),
            event(31, sample=1)]
prior = wired(3, "fd22::2", 1232) + wired(6, "fd22::3", 8)
partial = prior + wired(32, "fd22::2", 8)
rows = [dict(at=start.timestamp()+i+34, sample=i, interface="en0",
             prefix="fd22::/64", gateways=hops)
        for i, hops in enumerate([["fe80::1"], [], ["fe80::2"]])]
lookup = event(35, index=1, peer="s", code=0, hop="-", stdout="PRIVATE", stderr="PRIVATE")

with tempfile.TemporaryDirectory() as temp:
    d = Path(temp)

    def run(failed=lookup, log=prior, events=timeline, table=rows, expected=None, kernel=None,
            complete_window=False):
        for name, records in (("timeline.jsonl", events), ("routes", table)):
            (d / name).write_text("".join(json.dumps(rec) + "\n" for rec in records))
        (d / "failed-route.json").write_text(failed if isinstance(failed, str) else json.dumps(failed))
        (d / "wired.txt").write_text(log)
        args = [sys.executable, tool, "failure", d / "routes", d]
        if kernel is not None:
            (d / "events").write_text("".join(json.dumps(r) + "\n" for r in kernel))
            args.extend(["--events", d / "events"])
        result = subprocess.run(args, text=True, capture_output=True)
        assert not any(token in result.stdout + result.stderr for token in
                       ("PRIVATE", "fd22", "fe80", str(d), "Traceback"))
        if expected is None:
            assert result.returncode == 2 and not result.stdout, result
            return
        assert result.returncode == 0 and not result.stderr, result
        out = json.loads(result.stdout)
        assert out["diagnostic_only"] and out["outcome"] == expected
        assert out["round"] == 1 and out["prior_mesh_losses"] == sum(
            not events[2]["results"][key] for key in ("m", "p"))
        assert out["peer"] == ("s3" if log == prior else "waveshare")
        assert [row["gateways"] for row in out["bracket"]] == [[1], [], [2]]
        if expected == "timeout":
            window = out["timeout_window"]
            assert window["complete"] is complete_window
            assert window["samples"][-3:] == out["bracket"]
            assert len(window["samples"]) == len(table)
        else:
            assert "timeout_window" not in out
        if kernel is not None:
            nearby = out["events"]["within_two_seconds"]
            assert [r["same_destination"] for r in nearby] == [log == prior, log != prior]
            assert [r["gateway"] for r in nearby] == [2, None]
            assert nearby[0]["flags"] == 7 and nearby[0]["matching_both_samples"] is None

    run(expected="unrecognized_path")
    # Last wired reply at :07. The two serial mesh probes must fit
    # before completion, allowing the same 5 ms skew as soak_probes.
    for lost in ("m", "p", "mp"):
        results = dict(s1232=True, w8=True, m="m" not in lost, p="p" not in lost)
        limit = 7 + len(lost) - 0.005
        for stamp, accepted in ((7, False), (limit - 0.001, False), (limit, True)):
            records = [*timeline[:2], event(stamp, probes=0, results=results), timeline[3]]
            run(events=records, expected="unrecognized_path" if accepted else None)
    run(dict(lookup, code=1), expected="command_failed")
    timeout = event(35, index=1, peer="w", timeout=True)
    run(timeout, partial, expected="timeout")
    full = [dict(rows[0], at=start.timestamp()+t, sample=i) for i, t in enumerate((32, 33))]
    run(timeout, partial, expected="timeout", complete_window=True,
        table=full + [dict(r, sample=r["sample"] + 2) for r in rows])
    # The last S3 reply must leave two seconds for the Waveshare timeout.
    run(timeout, prior + wired(33, "fd22::2", 8))
    # S3 is first, so its timeout must fit after the health sample at :31.
    run(event(32, index=1, peer="s", timeout=True),
        table=[dict(row, at=row["at"] - 3) for row in rows])
    run(event(33, index=1, peer="s", timeout=True),
        table=[dict(row, at=row["at"] - 2) for row in rows], expected="timeout")
    kernel = [dict(kind="start", prefix="fd22::/64", interface="en0", index=7),
              dict(kind="get", target="host", destination="fd22::2", error=0, flags=7,
                   gateway="fe80::2", interface_match=True),
              dict(kind="miss", target="lookup", destination="fd22::3", error=3, flags=0,
                   gateway=None, interface_match=False), dict(kind="end")]
    for seq, (row, tick) in enumerate(zip(kernel, (0, 2, 3, 6))):
        row.update(seq=seq, at=start.timestamp()+32+tick, elapsed=tick)
    run(expected="unrecognized_path", kernel=kernel)
    run(timeout, partial, expected="timeout", kernel=kernel)
    run(kernel=kernel[:-1])
    run(kernel=kernel[:1] + kernel[2:])
    run(timeout)
    run(log=partial)
    run(log=prior.replace("fd22::3", "fd22::2"))
    run(log=prior.replace("fd22", "fd33"))
    run(events=timeline[:-1])
    run(events=timeline + [event(36, probes=1)])
    run(table=rows[:-1])
    run(table=[dict(row, interface="en1") for row in rows])
    run(json.dumps(lookup).replace('{"utc"', '{"code":1,"utc"'))
    for override in (dict(hop="p"), dict(index=True), dict(index=None), dict(code=False),
                     dict(peer="p"), dict(utc=event(30)["utc"]), dict(utc=event(61)["utc"])):
        run({**lookup, **override})
print("PASS  interrupted Mac lookup matched to the last scheduled probe and sampled route bracket")
