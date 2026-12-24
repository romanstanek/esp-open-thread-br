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
    print("PASS  rejected incorrect no-cut paths, receipts, promotions, reboot and swapped controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    check(parser.parse_args().build)
