"""Offline fleet health tests with synthetic clocks and artifact identities."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from soak_fixtures import TASKS, record

TOOL = Path(__file__).resolve().parents[1] / "tools/fleet_endurance.py"


def run(code, *flags):
    args = [sys.executable, str(TOOL), "--build-root", str(root)]
    for board, path in logs.items():
        args.extend(["--" + board, str(path)])
    result = subprocess.run(args + list(flags), capture_output=True, text=True)
    assert result.returncode == code, result.stderr
    assert "PRIVATE" not in result.stdout + result.stderr
    if code == 2:
        assert not result.stdout and "Traceback" not in result.stderr
        return
    report = json.loads(result.stdout)
    assert report["health_checks_passed"] == (code == 0)
    return report


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    logs, elfs = {}, {}
    for board in TASKS:
        elf = root / ("build-p4-router" if board == "p4" else "build-" + board) / "open_br_ping.elf"
        elf.parent.mkdir()
        elf.write_bytes(board.encode())
        elfs[board] = elf
        identity = "app_elf_sha256=" + hashlib.sha256(elf.read_bytes()).hexdigest() + "\n"
        logs[board] = root / f"PRIVATE-{board}.log"
        logs[board].write_text(identity + "PRIVATE\n" + "".join(record(board, i) for i in range(193)) + identity)

    result = run(0)
    assert not result["diagnostic_only"] and not result["boards_with_issues"]
    assert all(row["bidirectional_intervals"] == 192 for row in result["boards"].values())
    assert run(1, "--min-span-s", "604800")["boards_with_issues"] == list(TASKS)
    for flags in (("--min-span-s", "10"), ("--max-gap-s", "901"), ("--allow-idle",)):
        assert run(1, *flags)["diagnostic_only"]
    run(2, "--max-gap-s", "0")
    mp = logs["mp10"]
    raw = mp.read_text()
    mp.write_text(raw.replace("ip_tx_ok=1 ", "ip_tx_ok=0 ", 1))
    assert run(1)["boards_with_issues"] == ["mp10"]
    mp.write_text(raw.replace(record("mp10", 1), ""))
    assert run(1)["boards"]["mp10"]["issues"]["sampling_gap"] == 1
    mp.write_text(raw.replace("ch390_tsk", "w5500_tsk"))
    run(2)
    mp.write_text(raw.rsplit("app_elf_sha256=", 1)[0])
    run(2)
    mp.write_text(raw.replace(" sample_s=0", ""))
    run(2)
    mp.write_text(raw)
    logs["s3"], logs["waveshare"] = logs["waveshare"], logs["s3"]
    run(2)
    logs["s3"], logs["waveshare"] = logs["waveshare"], logs["s3"]
    logs["waveshare"].unlink()
    logs["waveshare"].symlink_to(logs["s3"])
    run(2)
    logs["waveshare"].unlink()
    logs["waveshare"].write_bytes(logs["s3"].read_bytes())
    elfs["waveshare"].write_bytes(elfs["s3"].read_bytes())
    run(2)
    elfs["s3"].unlink()
    run(2)
print("PASS  four-board endurance requires independent firmware, marked coverage and IP progress")
