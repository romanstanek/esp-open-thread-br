"""Replay a real Nexus run with impossible host arrivals and altered check times."""
import argparse
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import mesh_retry


def check(build):
    seed, order, policy = 704, "x-first", "stagger-early-host-six"
    command = [build / "openbr-stop-path", "--mesh-load", policy, "detect", order]
    output = subprocess.run(command, env=dict(os.environ, OT_NEXUS_SEED=str(seed)), timeout=30,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=True).stdout

    def replay(text):
        run = subprocess.CompletedProcess(command, 0, stdout=text)
        with patch.object(mesh_retry.subprocess, "run", return_value=run) as simulate:
            result = mesh_retry.trial(build, seed, order, policy)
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
    for original, replacement in (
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
    ):
        if output.count(original) != 1:
            raise AssertionError(f"missing or repeated control line {original!r}")
        try:
            replay(output.replace(original, replacement))
        except ValueError:
            continue
        raise AssertionError(f"accepted {original!r} replaced by {replacement!r}")
    print("PASS  rejected unadmitted traffic and altered staggered peer dispatches")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    check(parser.parse_args().build)
