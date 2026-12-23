"""Offline fleet health tests with synthetic clocks and artifact identities."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

TOOL = Path(__file__).resolve().parents[1] / "tools/fleet_endurance.py"
TASKS = {"s3": "w5500_tsk=900", "waveshare": "w5500_tsk=900", "mp10": "ch390_tsk=900",
         "p4": "emac_rx=900 usb_events=900 USB-CDC=900"}


def record(board, i):
    t = i * 900
    uptime = f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m00s"
    return f"""health uptime_s={t} uptime={uptime} reset=poweron reset_code=1
heap_internal free=90000 min_free=80000 largest=45000 alloc=90000 free_blocks=10 alloc_blocks=20
stack_min_bytes caller=console:900 ot_main=900 infra=900 tcpip=900 sys_evt=900 {TASKS[board]} esp_timer=900
ot_buffers total=65 free=60 used=5 max_used=8 ip6_mb=1/1 6lo_tx_mb=1/1 6lo_rx_mb=0/0 mpl_mb=0/0 mle_mb=0/0 coap_mb=0/0 coap_sec_mb=0/0 app_coap_mb=0/0
ot_children role=router active=0 restoring=0 total=0 max=10 free=10 sleepy=0 queued_msgs=0
ot_counters ip_tx_ok={i} ip_tx_err=0 ip_rx_ok={i} ip_rx_err=0 mle_attach=1 mle_part_chg=0 mle_parent_chg=0 mle_detached=0 mle_child=0 mle_router=1 mle_leader=0 sample_s={t}
"""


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
