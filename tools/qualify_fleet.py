"""Build a clean four-board Backbone TMF candidate or recheck it offline.

Use a separate checkout for each candidate. No device access.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import btmf_fleet
from frag_timeouts import capable as fragment_capable
from fleet_endurance import PROFILES, build_directory, extended_mac
from qualify import ROOT, check_build_log, checkout, digest, git, run

EVIDENCE = ROOT / "build-fleet-qualification"
FLASH = ("bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin")
INPUTS = ("sdkconfig", "config/sdkconfig.h", "CMakeCache.txt", "flash_args", "flasher_args.json",
          "project_description.json", "compile_commands.json")
LOGS = ("sdk", "host", *("btmf-" + board for board in PROFILES), "sdk-final")
SCOPE = "host tests and four Backbone TMF builds only"
ADMIT_MARKER = b"admit_trace=end x_id="
PATH_MARKERS = (ADMIT_MARKER, b"peer_trace=end id=", b"drop_trace=end id=")
RETURN_MARKER = b"return_trace=end id="


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(root, name, *, allow_empty=False):
    path = root / name
    require(path.is_file() and path.resolve() == path and (allow_empty or path.stat().st_size),
            f"missing, empty or linked file: {name}")
    return path


def environment(idf):
    source = checkout()
    require(not source["dirty"], "use a clean checkout")
    sdk = {key: git(path, "rev-parse", "HEAD") for key, path in (
        ("esp-idf", idf), ("openthread", idf / "components/openthread/openthread"),
        ("lwip", idf / "components/lwip/lwip"))}
    return dict(checkout=source, sdk=sdk, idf_patch_sha256=digest(ROOT / "tools/idf62-host.patch"))


def record(root, directory, idf, board):
    build = root / build_directory(board, btmf=True)
    project = root / "build-p4-btmf-project" if board == "p4" else root
    lock = {"mp10": "dependencies.mp10.lock",
            "p4": "experiments/p4-router/dependencies.esp32p4.lock"}.get(board, "dependencies.lock")
    inputs = {name: digest(regular(build, name)) for name in INPUTS}
    project_data = json.loads((build / "project_description.json").read_text())
    for field, path in (("project_path", project), ("build_dir", build), ("config_file", build / "sdkconfig"),
                        ("idf_path", idf)):
        require(Path(project_data[field]).resolve() == path, f"{board}: wrong {field}")
    elf = digest(regular(build, "open_br_ping.elf"))
    log = regular(directory, f"btmf-{board}.log")
    check_build_log(directory, board, "btmf", elf)
    checksums = [line for line in log.read_text(errors="replace").splitlines()
                 if re.match(r"^\s*[0-9a-fA-F]{64}\s+", line)]
    files = {}
    expected = []
    for name in FLASH:
        path = regular(build, name)
        files[name] = digest(path)
        expected.append(f"{files[name]} {path.stat().st_size} {name}")
    require(sorted(checksums) == sorted(expected), f"{board}: build log disagrees with flash files")
    return dict(board=board, profile="btmf", layout="factory", app_elf_sha256=elf,
                dependency_lock_sha256=digest(regular(root, lock)), flash_files=files, inputs=inputs)


def recheck(idf, report, status_dir=None):
    require(isinstance(report, dict) and report.get("scope") == SCOPE, "unexpected qualification scope")
    initial = environment(idf)
    require(all(report.get(k) == v for k, v in initial.items()), "source or SDK changed")
    btmf_fleet.check_p4_stage(ROOT)
    subprocess.run([sys.executable, "tools/p4_transport.py",
                    "build-p4-btmf-project/managed_components/esp_thread_usb_rcp"], cwd=ROOT, check=True)
    identities = btmf_fleet.verify_fleet(ROOT, status_dir)
    rows = [record(ROOT, EVIDENCE, idf, board) for board in PROFILES]
    require(rows == report.get("builds") and
            identities == {row["board"]: row["app_elf_sha256"] for row in rows}, "candidate artifacts changed")
    if status_dir is not None:
        btmf_fleet.check_attachment(ROOT, status_dir, identities)
    # check-sdk.sh is silent on success. Both files must still exist, and
    # their digests must match the successful invocations in this report.
    hashes = {}
    for name in LOGS:
        path = regular(EVIDENCE, name + ".log", allow_empty=name in ("sdk", "sdk-final"))
        hashes[path.name] = digest(path)
    require(hashes == report.get("logs") and set(hashes) == {p.name for p in EVIDENCE.glob("*.log")},
            "qualification logs changed")
    require(environment(idf) == initial, "checkout changed during verification")


def fresh(root):
    for name in (*[build_directory(board, btmf=True) for board in PROFILES], "build-p4-btmf-project"):
        path = root / name
        require(not path.exists() and not path.is_symlink(), f"use a fresh checkout without {name}")


def qualify(idf):
    from endurance import ECHO_TIMES, HISTORY, echo_marker
    from soak_usb import UsbSampler

    initial = environment(idf)
    fresh(ROOT)
    EVIDENCE.mkdir()
    logs = {}

    def execute(name, *command):
        logs[name + ".log"] = run(EVIDENCE, name, *command)

    execute("sdk", "tools/check-sdk.sh")
    execute("host", "tools/test.sh")
    fresh(ROOT)
    rows = []
    for board in PROFILES:
        command = ("tools/build-p4-usb.sh", "--btmf") if board == "p4" else ("tools/build.sh", "--btmf", board)
        execute("btmf-" + board, *command)
        row = record(ROOT, EVIDENCE, idf, board)
        # Only new candidates require timed histories, MAC diagnostics and admission traces. Retained reports
        # remain verifiable against their original artifacts in recheck().
        build = ROOT / build_directory(board, btmf=True)
        for name, expected in (("open_br_ping.elf", row["app_elf_sha256"]),
                               ("open_br_ping.bin", row["flash_files"]["open_br_ping.bin"])):
            image = regular(build, name).read_bytes()
            require(sha256(image).hexdigest() == expected, f"{board}: changed {name}")
            for key in HISTORY + ECHO_TIMES:
                require(echo_marker(image, key), f"{board}: missing echo marker {key} in {name}")
            require(extended_mac(image) and b" mac_unknown=%lu mac_sec=%lu\0" in image,
                    f"{board}: missing paired MAC counters in {name}")
            require(b" router_events=%lu router_log=\0" in image,
                    f"{board}: missing router history in {name}")
            require(b" echo32_attempts=%lu echo32_outcomes=\0" in image,
                    f"{board}: missing echo reply outcomes in {name}")
            require(b"\0echoqueue\0" in image and b"\0echo_queue total=%lu entries=%s\n\0" in image,
                    f"{board}: missing host echo queue diagnostic in {name}")
            require(fragment_capable(image),
                    f"{board}: missing fragment timeout diagnostic in {name}")
            if board == "p4":
                require(UsbSampler(board, image).enabled, f"p4: missing USB write timing in {name}")
            require(ADMIT_MARKER in image, f"{board}: missing admission trace in {name}")
            require(all(marker in image for marker in PATH_MARKERS), f"{board}: missing path trace in {name}")
            require(RETURN_MARKER in image, f"{board}: missing return trace in {name}")
        rows.append(row)
    execute("sdk-final", "tools/check-sdk.sh")
    report = dict(scope=SCOPE, logs=logs, builds=rows, **initial)
    recheck(idf, report)
    pending = EVIDENCE / "report.tmp"
    with pending.open("x") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    pending.rename(EVIDENCE / "report.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="recheck the retained fleet without building")
    parser.add_argument("--replay", action="store_true",
                        help="simulate recovery, handoffs, discovery, Matter, sleepy UDP and a 48-hour soak on retained builds")
    parser.add_argument("--status-dir", type=Path, help="also verify saved attachment logs with --check")
    args = parser.parse_args()
    if args.status_dir and not args.check:
        parser.error("capture live status separately after qualification, then use --check --status-dir")
    if not os.environ.get("IDF_PATH"):
        parser.error("source the pinned ESP-IDF environment")
    idf = Path(os.environ["IDF_PATH"]).resolve()
    try:
        if args.check:
            subprocess.run(["tools/check-sdk.sh"], cwd=ROOT, check=True)
        else:
            qualify(idf)
        raw = regular(EVIDENCE, "report.json").read_bytes()
        if not args.check:
            import qualification_cleanup

            builds = [ROOT / build_directory(board, btmf=True) for board in PROFILES]
            qualification_cleanup.cleanup(ROOT, builds, host=True)
        if args.check or args.replay:
            recheck(idf, json.loads(raw), args.status_dir)
        if args.replay:
            pin = sha256(raw).hexdigest()
            # The synthetic fixtures use assertions. Ignore inherited PYTHONOPTIMIZE.
            for test in ("power_matrix", "power_discovery", "handoff_taps", "cable_console", "split_run",
                         "cold_fleet", "cold_carrier", "cold_taps", "cold_routes",
                         "matter_gateways", "child_resolution", "timed_fleet"):
                mode = "--trace-fleet" if test == "child_resolution" else "--fleet"
                subprocess.run([sys.executable, "-E", f"tests/{test}.py", mode, str(ROOT),
                                "--report-sha256", pin], cwd=ROOT, check=True)
            require(regular(EVIDENCE, "report.json").read_bytes() == raw, "report changed during replay")
            print(f"PASS  synthetic fleet replays only, report SHA-256 {pin}")
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        sys.stdout.flush()
        parser.error(str(error))
    scope = " and saved attachment logs" if args.status_dir else " (builds only)"
    print(f"PASS  clean fleet{scope}: {EVIDENCE / 'report.json'}")


if __name__ == "__main__":
    main()
