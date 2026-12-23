"""Build and record one MP10 or P4 dual-slot image without accessing hardware."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from btmf_fleet import check_p4_stage
from ota_preflight import OTA_PROFILES, qualified
from qualify import ROOT, check_application, check_build_log, checkout, digest, git, run
from verify import verify


def build_spec(board, profile):
    if board not in ("mp10", "p4") or profile not in OTA_PROFILES[board]:
        raise ValueError("unsupported OTA build")
    if board == "p4":
        return (ROOT / f"build-p4-{profile}", ROOT / "experiments/p4-router/dependencies.esp32p4.lock",
                ["tools/build-p4-usb.sh", "--" + profile])
    return ROOT / "build-ota-mp10", ROOT / "dependencies.mp10.lock", ["tools/build.sh", "--ota", board]


def check_cache(lines, board, profile):
    recovery = "ON" if profile == "ota-recovery" else "OFF"
    expected = dict(BOARD=board, OTA="ON", USB_RECOVERY=recovery, OTA_RECOVERY=recovery,
                    FAST_NUD="OFF", BBR="OFF", BTMF="OFF", SRP="OFF", SRP_MDNS="OFF")
    seen = {}
    for line in lines:
        if line.startswith("LAB_"):
            key, _, value = line.partition("=")
            name = key[4:].partition(":")[0]
            if name in seen:
                raise ValueError(f"duplicate setting {name}")
            seen[name] = value
    if seen != expected:
        raise ValueError(f"unexpected LAB settings for {board}/{profile}")


def record(directory, board, profile):
    build, lock, _ = build_spec(board, profile)
    if board == "p4":
        check_p4_stage(ROOT, profile)
        project = json.loads((build / "project_description.json").read_text())
        if Path(project["project_path"]).resolve() != ROOT / f"build-p4-{profile}-project":
            raise ValueError("P4 build used a different staged project")
    check_cache((build / "CMakeCache.txt").read_text().splitlines(), board, profile)
    elf = verify(build)
    check_build_log(directory, board, profile, elf)
    check_application((build / "open_br_ping.bin").read_bytes(), elf, board)
    log = (directory / f"{profile}-{board}.log").read_text(errors="replace").splitlines()
    checksums = [line for line in log if re.match(r"^\s*[0-9a-fA-F]{64}\s+", line)]
    expected = []
    files = {}
    for name in ("bootloader/bootloader.bin", "partition_table/partition-table.bin",
                 "ota_data_initial.bin", "open_br_ping.bin"):
        path = build / name
        files[name] = digest(path)
        expected.append(f"{files[name]} {path.stat().st_size} {name}")
    if sorted(checksums) != sorted(expected):
        raise ValueError("build log mismatch for flash files")
    return {"board": board, "profile": profile, "layout": "ota", "app_elf_sha256": elf,
            "flash_files": files, "sdkconfig_sha256": digest(build / "sdkconfig"),
            "dependency_lock_sha256": digest(lock)}


def qualify(idf, directory, board, profile):
    _, _, command = build_spec(board, profile)
    initial = checkout()
    if initial["dirty"]:
        raise ValueError("clean checkout required")
    name = f"{profile}-{board}"
    logs = {"sdk.log": run(directory, "sdk", "tools/check-sdk.sh")}
    sdk = {key: git(path, "rev-parse", "HEAD") for key, path in (
        ("esp-idf", idf), ("openthread", idf / "components/openthread/openthread"),
        ("lwip", idf / "components/lwip/lwip"))}
    logs[name + ".log"] = run(directory, name, *command)
    row = record(directory, board, profile)
    logs["sdk-final.log"] = run(directory, "sdk-final", "tools/check-sdk.sh")
    # Build directories are shared and ignored by the checkout check.
    if record(directory, board, profile) != row:
        raise ValueError("build artifacts changed during verification")
    report = {"scope": "single OTA build only", "checkout": initial, "sdk": sdk,
              "idf_patch_sha256": digest(ROOT / "tools/idf62-host.patch"),
              "logs": logs, "builds": [row]}
    qualified(report, board, profile)
    if checkout() != initial or any(digest(directory / path) != value for path, value in logs.items()):
        raise ValueError("checkout or logs changed")
    pending = directory / "report.tmp"
    pending.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.rename(directory / "report.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=("mp10", "p4"))
    parser.add_argument("--profile", choices=("ota", "ota-recovery"), default="ota")
    args = parser.parse_args()
    if not os.environ.get("IDF_PATH"):
        parser.error("source the pinned ESP-IDF environment first")
    directory = Path(tempfile.mkdtemp(prefix="build-qualification-ota-", dir=ROOT))
    try:
        qualify(Path(os.environ["IDF_PATH"]).resolve(), directory, args.board, args.profile)
        import qualification_cleanup

        if not stat.S_ISREG((directory / "report.json").lstat().st_mode):
            raise ValueError("Missing OTA qualification report")
        build, _, _ = build_spec(args.board, args.profile)
        qualification_cleanup.cleanup(ROOT, [build], host=False)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Qualification failed. See {directory}: {exc}") from exc
    print(f"Build report saved to {directory / 'report.json'}")


if __name__ == "__main__":
    main()
