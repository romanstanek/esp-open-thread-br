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
    assert result["build_profile"] == "baseline"
    assert not result["diagnostic_only"] and not result["boards_with_issues"]
    assert all(row["bidirectional_intervals"] == 192 for row in result["boards"].values())
    assert result["frag_intervals_observed"] == dict.fromkeys(TASKS, 0)
    assert not result["rcp_coverage_complete"] and not any(result["rcp_intervals_observed"].values())
    run(2, "--btmf")  # Missing BTMF artifacts cannot fall back to baseline.
    baseline = {board: path.read_text() for board, path in logs.items()}
    # A terminal crash can occur after the last health sample without
    # another uptime reading or an observable counter reset.
    mp10 = baseline["mp10"]
    logs["mp10"].write_text(mp10 + "frag_timeouts total=0 entries=-\n")
    run(2)  # unsupported marker outside a health poll
    logs["mp10"].write_text(mp10)
    prefix, closing = mp10.rsplit("app_elf_sha256=", 1)
    marker = "open-br> Guru Meditation Error: Core 1 panic'ed (PRIVATE)\n"
    logs["mp10"].write_text(marker + mp10 + "note: " + marker)
    run(0)  # Pre-capture boot and quoted text aren't in-run faults.
    for capture in (prefix + marker + "app_elf_sha256=" + closing,
                    mp10 + "UART restart withheld. No confirmed running slot.\n"):
        logs["mp10"].write_text(capture)
        stopped = run(1)
        assert stopped["boards_with_issues"] == ["mp10"]
        assert stopped["boards"]["mp10"]["first_issue_sample"] == {"console_fault": 193}
    logs["mp10"].write_text(mp10)
    print("PASS  terminal console faults fail fleet health despite continuous sampled counters")
    # Legacy hardware can expose a transient topology change even when
    # traffic progressed and every polled role remained a router.
    left, right = baseline["mp10"].split("sample_s=86400")
    logs["mp10"].write_text(left + "sample_s=86400" + right.replace("mle_router=1", "mle_router=2")
                           .replace("mle_detached=0", "mle_detached=1").replace("mle_part_chg=0", "mle_part_chg=2"))
    churn = run(1)
    assert churn["boards_with_issues"] == ["mp10"]
    board = churn["boards"]["mp10"]
    assert board["require_stable_topology"] and board["bidirectional_intervals"] == 192
    assert board["first_issue_sample"] == {"mle_part_chg_increased": 98, "mle_detached_increased": 98,
                                           "mle_router_increased": 98}
    assert not run(1, "--allow-idle")["boards_with_issues"]
    block = " mac_counters=unavailable rcp_timeout=0 rcp_reset=0 rcp_restore=0 spinel_parse=0"
    for board, path in logs.items():
        path.write_text(baseline[board].replace(" sample_s=", block + " sample_s="))
    radio = run(0)
    assert radio["rcp_coverage_complete"] and set(radio["rcp_intervals_observed"].values()) == {192}
    p4 = logs["p4"].read_text()
    original = elfs["p4"].read_bytes()
    base_mac = (" mac_tx=55 mac_rx=50 mac_ack_req=40 mac_acked=39 mac_direct_exp=0 mac_indirect_exp=0"
                " mac_cca=0 mac_abort=0 mac_busy=0 mac_dup=0 mac_fcs=0")
    extra = " mac_unknown=1 mac_sec=2"
    for image, suffix, code in ((original, extra, 2), (original + b" mac_unknown=%lu", "", 2),
                                (original + b" mac_unknown=%lu mac_sec=%lu", "", 2),
                                (original + b" mac_unknown=%lu mac_sec=%lu", extra, 0)):
        elfs["p4"].write_bytes(image)
        current = p4.replace(hashlib.sha256(original).hexdigest(), hashlib.sha256(image).hexdigest())
        logs["p4"].write_text(current.replace(" mac_counters=unavailable", base_mac + suffix))
        run(code)
    elfs["p4"].write_bytes(original)
    logs["p4"].write_text(p4)
    # A complete USB reopen can leave every link ready and Spinel
    # counters unchanged. Only the transport counters reveal this event.
    usb = (" usb_ready=1 usb_fault=0 usb_halted=0 usb_disconnects=0 usb_errors=0 usb_overflows=0"
           " usb_tx_failures=0 usb_attempts=0 usb_reopens=0 usb_restore_requests=0")
    left, right = p4.replace("alloc_blocks=20", "alloc_blocks=20" + usb).split("sample_s=86400")
    for key in ("usb_disconnects", "usb_attempts", "usb_reopens"):
        right = right.replace(key + "=0", key + "=1")
    logs["p4"].write_text(left + "sample_s=86400" + right)
    changed = run(1)
    assert changed["boards_with_issues"] == ["p4"]
    assert changed["boards"]["p4"]["first_issue_sample"] == {
        "usb_disconnects_increased": 98, "usb_attempts_increased": 98, "usb_reopens_increased": 98}
    assert changed["boards"]["p4"]["usb_intervals_observed"] == 192
    print("PASS  P4 disconnect and reopen fail fleet health with steady Spinel and IP progress")
    logs["p4"].write_text(p4.replace(block, " mac_counters=unavailable", 1))
    run(2)
    logs["p4"].write_text(p4.replace("rcp_restore=0 spinel_parse=0 sample_s=172800",
                                     "rcp_restore=1 spinel_parse=0 sample_s=172800"))
    failure = run(1)
    assert failure["boards_with_issues"] == ["p4"]
    assert failure["boards"]["p4"]["issues"] == {"rcp_restore_increased": 1}
    for board, path in logs.items():
        folder = "build-p4-btmf" if board == "p4" else "build-btmf-" + board
        elf = root / folder / "open_br_ping.elf"
        elf.parent.mkdir()
        elf.write_bytes(("btmf-" + board).encode())
        old = hashlib.sha256(elfs[board].read_bytes()).hexdigest()
        new = hashlib.sha256(elf.read_bytes()).hexdigest()
        path.write_text(baseline[board].replace(old, new))
    run(2)
    assert run(0, "--btmf")["build_profile"] == "btmf"
    # A capable peer may omit fragment history entirely. If sampled,
    # every poll must carry one consistent record, including the baseline.
    peer = logs["waveshare"]
    elf = root / "build-btmf-waveshare/open_br_ping.elf"
    original = elf.read_bytes()
    image = original + b"\0fragtimeouts\0frag_timeouts total=%lu entries=%s\n\0"
    elf.write_bytes(image)
    raw = peer.read_text().replace(hashlib.sha256(original).hexdigest(), hashlib.sha256(image).hexdigest())
    peer.write_text(raw)
    assert run(0, "--btmf")["frag_intervals_observed"] == dict.fromkeys(TASKS, 0)
    empty = "frag_timeouts total=0 entries=-\n"
    event = "r00000000beef0000abcd0070"
    history = f"frag_timeouts total=1 entries={event}\n"
    # A timeout retained since the opening poll adds no new receive errors.
    captured = "".join(line + (history if line.startswith("ot_counters ") else "")
                       for line in raw.splitlines(keepends=True))
    peer.write_text(captured)
    covered = run(0, "--btmf")
    assert covered["frag_intervals_observed"] == dict(waveshare=192, s3=0, mp10=0, p4=0)
    assert "beef" not in json.dumps(covered) and "abcd0070" not in json.dumps(covered)
    for invalid in ("", empty + history, history.replace("0070", "0071"), history.replace("beef", "deed")):
        peer.write_text(captured.replace(history, invalid, 1))
        run(2, "--btmf")
    peer.write_text(captured.replace(history, f"frag_timeouts total=4294967295 entries={event*8}\n"))
    assert run(0, "--btmf")["frag_intervals_observed"] == dict.fromkeys(TASKS, 0)
    peer.write_text(raw)
    print("PASS  optional fragment coverage rejects incomplete or inconsistent histories")
    run(2, "--bt")
    logs["p4"].write_text(baseline["p4"])
    run(2, "--btmf")  # Mixed profiles.
    for board, path in logs.items():
        path.write_text(baseline[board])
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
