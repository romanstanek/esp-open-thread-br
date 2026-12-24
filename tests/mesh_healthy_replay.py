"""Replay Nexus no-cut controls with contradictory egress, receipt and decision evidence."""
import argparse
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import mesh_healthy


def check(build):
    def replay(text, mode, rule):
        with patch.object(mesh_healthy.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, text)):
            return mesh_healthy.trial(build, 704, "x-first", mode, rule)

    def sample(mode, rule):
        text = subprocess.check_output([build / "openbr-stop-path", "--mesh-load",
                                        "early-host-gap11-" + rule, mode, "x-first"],
                                       env=dict(os.environ, OT_NEXUS_SEED="704"), text=True, timeout=30)
        replay(text, mode, rule)
        return text

    loss, clear = "healthy-loss", "healthy-clear"
    keep = sample(loss, "keep")
    reset = sample(loss, "reset")
    control = sample(clear, "keep")
    outage = "healthy-outage"
    stop = "healthy-stop"
    refused = sample(outage, "keep")
    stopped = sample(stop, "keep")
    for rule, baseline, observed in (("keep", keep, refused), ("reset", reset, sample(outage, "reset"))):
        disabled = replay(observed, outage, rule)
        mesh_healthy.compare_outage(rule, replay(baseline, loss, rule), disabled)
        if replay(stopped if rule == "keep" else sample(stop, rule), stop, rule) != disabled:
            raise AssertionError("stop differs from route withdrawal")

    def reject(text, reason, mode=loss, rule="keep"):
        try:
            replay(text, mode, rule)
        except ValueError as error:
            if reason not in str(error):
                raise
            return
        raise AssertionError(f"accepted evidence despite {reason}")

    # Reuse the actual A output timestamp as a fictitious LAN receipt.
    dropped, = [line for line in keep.splitlines() if line.startswith("lan_result 7 ")]
    emitted = dropped.split()[3]
    reject(keep.replace("host_return 7 A", "host_return 7 B"), "unexpected reply path 7")
    reject(keep.replace(dropped, f"lan_result 7 1280 {emitted} {emitted}"), "unexpected LAN receipt 7")
    reject(keep.replace("lan_result 11 1280 0 0", "lan_result 11 1280 0 1"), "traffic for unadmitted request")
    reject(keep.replace("monitor 4 0 0", "monitor 4 0 1"), "bad decision 4")
    reject(control.replace("monitor 5 0 0", "monitor 5 0 1"), "bad decision 5", clear)
    reject(keep.replace("monitor_healthy 26", "cut_restored 26 2000\nmonitor_healthy 26"), "unexpected impairment")
    reject(keep, "bad witness 4", rule="reset")
    reject(reset, "bad witness 4")
    reject(keep, "unexpected LAN receipt 12", clear)
    reject(control, "unexpected LAN receipt 12")
    reject(keep, "expected 6 host_reject", outage)
    reject(refused, "expected 0 host_reject")
    reject(refused.replace("host_return 7 A", "host_return 7 -"), "unexpected reply path 7", outage)
    reject(refused.replace("lan_result 7 1280 0 0", dropped), "output for rejected reply 7", outage)
    event, = [line for line in refused.splitlines() if line.startswith("host_reject 7 ")]
    stamp = int(event.split()[2])
    reject(refused.replace(event, "host_reject 11 " + str(stamp)), "bad gateway rejection 7", outage)
    reject(refused.replace(event, f"host_reject 7 {stamp - 1}"), "bad gateway rejection 7", outage)

    def shift(delta):
        return refused.replace(event, f"host_reject 7 {stamp + delta}").replace(
            f"rejected after_us={stamp}\n", f"rejected after_us={stamp + delta}\n")

    reject(shift(500001 - stamp), "bad gateway rejection 7", outage)
    # The console and host rows agree, but the paired control must still
    # reject a different arrival time at A.
    changed = replay(shift(-1), outage, "keep")
    try:
        mesh_healthy.compare_outage("keep", replay(keep, loss, "keep"), changed)
    except ValueError as error:
        if "unmatched gateway arrival" not in str(error):
            raise
    else:
        raise AssertionError("accepted mismatched gateway arrival")
    reject(stopped, "unexpected drop trace count", outage)
    reject(refused, "unexpected drop trace count", stop)
    armed = "drop_trace=armed\n"
    reject(stopped.replace(armed, ""), "unexpected drop trace count", stop)
    reject(stopped.replace(armed, armed * 2), "unexpected drop trace count", stop)
    end, = [line for line in stopped.splitlines() if line.startswith("drop_trace=end ")]
    reject(stopped.replace(end + "\n", "").replace(armed, armed + end + "\n"),
           "drop trace outside rejection window", stop)
    for field, bad in (("id=123", "id=124"), ("payload=1232", "payload=8"),
                       ("first_seq=7", "first_seq=9"), ("conflict=0", "conflict=1"),
                       ("rejected=0000000000002280", "rejected=0000000000000a80")):
        # The shifted mask substitutes the unadmitted seq 11 for 13.
        reject(stopped.replace(end, end.replace(field, bad)), "incorrect firmware drop trace", stop)
    first = stamp // 1000 * 1000
    for delta in (1, 1000):
        reject(stopped.replace(f"first_us={first} ", f"first_us={first + delta} "),
               "incorrect first firmware rejection time", stop)
    arm = "return_trace=armed\n"
    full, = [line for line in keep.splitlines() if line.startswith("return_trace=end ")]
    partial, = [line for line in refused.splitlines() if line.startswith("return_trace=end ")]
    reject(keep.replace(arm, ""), "unexpected return trace count")
    reject(keep.replace(arm, arm * 2), "unexpected return trace count")
    reject(stopped.replace(armed, armed + arm + full + "\n"), "unexpected return trace count", stop)
    reject(keep.replace(full + "\n", "").replace(arm, arm + full + "\n"), "wrong return trace window")
    reject(keep.replace(full, partial), "firmware return trace disagrees with A")
    reject(refused.replace(partial, full), "firmware return trace disagrees with A", outage)
    for field, bad in (("id=123", "id=124"), ("payload=1232", "payload=8"), ("conflict=0", "conflict=1"),
                       ("elapsed_us=9000000", "elapsed_us=9000001"),
                       ("accepted=00000000000022a0", "accepted=0000000000000020"),
                       ("failed=0000000000000000", "failed=0000000000000080"),
                       # Move sequence 13 to the missing ingress at 11 in
                       # all three masks, preserving counts and containment.
                       ("00000000000022a0", "0000000000000aa0")):
        reject(keep.replace(full, full.replace(field, bad)), "firmware return trace")
    print("PASS  rejected incorrect no-cut paths, receipts, promotions, reboot, drop/return traces and swapped controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    check(parser.parse_args().build)
