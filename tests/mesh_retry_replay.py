"""Replay a real Nexus run with impossible host arrivals and altered check times."""
import argparse
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import mesh_retry


def check(build, policy):
    seed, order = 704, "x-first"
    command = [build / "openbr-stop-path", "--mesh-load", policy, "detect", order]
    output = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=True).stdout

    def replay(text, expected=policy):
        run = subprocess.CompletedProcess(command, 0, stdout=text)
        with patch.object(mesh_retry.subprocess, "run", return_value=run) as simulate:
            result = mesh_retry.trial(build, seed, order, expected)
            simulate.assert_called_once()
            return result

    replay(output)
    if "host_route 5 0 0 0\n" not in output:
        raise AssertionError("expected the first request to be unadmitted")
    # All injected observations fall outside the timely reply set. The
    # unchanged witness masks and monitor decisions alone cannot reject them.
    end = "cut_restored "
    dispatch = "peer_dispatch 2 1 3250000\n"
    admission, = [line for line in output.splitlines(keepends=True) if line.startswith("host_admit ")]
    mutations = (
        (end, "late 5 501 0\n" + end),
        (end, "offline 5 1\n" + end),
        ("lan_result 5 1280 0 0\n", "lan_result 5 1280 500001 500001\n"),
        (dispatch, ""),
        (dispatch, dispatch * 2),
        (dispatch, "peer_dispatch 2 0 3250000\n"),
        (dispatch, "peer_dispatch 2 1 3250001\n"),
        (admission, ""),
        (admission, admission * 2),
        (admission, admission.replace("x=0", "x=1")),
        (admission, admission.replace("18000000", "18000001")),
    )
    if policy in ("early-host-gap11-keep", "early-host-gap11-reset"):
        # X missed seq 9. The gap at seq 11 changes X's observed streak
        # at round 4, before either policy can promote the survivor.
        opposite = "early-host-gap11-" + ("reset" if policy.endswith("-keep") else "keep")
        try:
            replay(output, opposite)
        except ValueError as error:
            if "unexpected peer evidence ['witness', '4'," not in str(error):
                raise
        else:
            raise AssertionError(f"accepted {policy} evidence under {opposite}")
        print(f"PASS  {opposite} rejected {policy} at the first post-gap witness")
        route = "host_route 11 1 0 0\n"
        # X would have bit 11 set if the dropped request reached B.
        x = int(admission.split()[1].split("=")[1], 16)
        mutations = (
            (route, "host_route 11 0 0 0\n"),
            (route, "host_route 11 1 1 0\n"),
            (admission, admission.replace(f"x={x:016x}", f"x={x | (1 << 11):016x}")),
            (end, "late 11 501 0\n" + end),
            (end, "offline 11 1\n" + end),
            ("lan_result 11 1280 0 0\n", "lan_result 11 1280 500001 500001\n"),
        )
    for original, replacement in mutations:
        if output.count(original) != 1:
            raise AssertionError(f"missing or repeated control line {original!r}")
        try:
            replay(output.replace(original, replacement))
        except ValueError:
            continue
        raise AssertionError(f"accepted {original!r} replaced by {replacement!r}")
    print(f"PASS  {policy} rejected {len(mutations)} altered observations")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    build = parser.parse_args().build
    check(build, "stagger-early-host-six")
    check(build, "early-host-gap11-keep")
    check(build, "early-host-gap11-reset")
