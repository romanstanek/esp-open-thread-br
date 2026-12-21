#!/usr/bin/env python3
"""Run local host tests and all twelve board/profile builds. Never touch devices."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BOARDS = ("s3", "c3", "waveshare")


def git(directory, *args):
    return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()


def untracked_digest():
    # Uncommitted modules can change without affecting git diff HEAD.
    # Use NUL-delimited names and never follow symlinks outside the checkout.
    paths = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=ROOT)
    fingerprint = hashlib.sha256()
    for raw in sorted(paths.split(b"\0")):
        if not raw:
            continue
        path = ROOT / os.fsdecode(raw)
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            content = hashlib.sha256(os.fsencode(os.readlink(path))).digest()
        elif stat.S_ISREG(mode):
            content = bytes.fromhex(digest(path))
        else:
            raise ValueError("Cannot qualify an untracked special file or nested repository")
        fingerprint.update(raw + b"\0" + mode.to_bytes(4, "big") + content)
    return fingerprint.hexdigest()


def checkout():
    status = git(ROOT, "status", "--porcelain", "--untracked-files=all")
    state = {"commit": git(ROOT, "rev-parse", "HEAD"), "dirty": bool(status)}
    if status:
        changes = subprocess.check_output(
            ["git", "diff", "--no-ext-diff", "--binary", "HEAD"], cwd=ROOT)
        state["tracked_diff_sha256"] = hashlib.sha256(changes).hexdigest()
        state["untracked_sha256"] = untracked_digest()
    return state


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_profile(build, board, profile):
    # Verification checks a build against its own configuration. Also ensure
    # the runner cannot label a stale or misdirected build as another variant.
    expected = {
        "LAB_BOARD:STRING": board,
        "LAB_OTA:BOOL": "ON" if profile == "ota" else "OFF",
        "LAB_SRP:BOOL": "ON" if profile in ("srp", "mdns") else "OFF",
        "LAB_SRP_MDNS:BOOL": "ON" if profile == "mdns" else "OFF",
    }
    cache = {}
    for line in (build / "CMakeCache.txt").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in expected:
            cache[key] = value
    if cache != expected:
        raise SystemExit(f"Build configuration mismatch for {board}/{profile}: {cache}")


def record(board, profile):
    # The ESP-IDF environment provides PyYAML. Import only for real builds.
    import yaml

    build = ROOT / (("build-" if profile == "factory" else f"build-{profile}-") + board)
    check_profile(build, board, profile)
    ota = profile == "ota"
    lock = ROOT / ("dependencies.esp32c3.lock" if board == "c3" else "dependencies.lock")
    deps = yaml.safe_load(lock.read_text())["dependencies"]
    files = ["bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin"]
    if ota:
        files.append("ota_data_initial.bin")
    return {
        "board": board, "profile": profile, "layout": "ota" if ota else "factory",
        "app_elf_sha256": digest(build / "open_br_ping.elf"),
        "flash_files": {name: digest(build / name) for name in files},
        "sdkconfig_sha256": digest(build / "sdkconfig"),
        "dependency_lock_sha256": digest(lock),
        "versions": {name: entry["version"] for name, entry in deps.items()},
    }


def run(directory, name, *command):
    log = directory / (name + ".log")
    print(f"Running {name} ({log})", flush=True)
    with log.open("xb") as output:
        subprocess.run(command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT, check=True)


def qualify(idf, directory):
    initial = checkout()
    run(directory, "sdk", "tools/check-sdk.sh")
    revisions = {name: git(path, "rev-parse", "HEAD") for name, path in (
        ("esp-idf", idf), ("openthread", idf / "components/openthread/openthread"),
        ("lwip", idf / "components/lwip/lwip"))}
    run(directory, "host", "tools/test.sh")
    builds = []
    for profile in ("factory", "ota", "srp", "mdns"):
        for board in BOARDS:
            options = [] if profile == "factory" else ["--" + profile]
            run(directory, f"{profile}-{board}", "tools/build.sh", *options, board)
            builds.append(record(board, profile))
    if initial != checkout():
        raise SystemExit("Checkout changed during verification. Retained logs only.")
    report = {"scope": "host tests and builds only", "checkout": initial, "sdk": revisions,
              "idf_patch_sha256": digest(ROOT / "tools/idf62-host.patch"), "builds": builds}
    pending = directory / "report.tmp"
    pending.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.rename(directory / "report.json")


if __name__ == "__main__":
    if len(sys.argv) != 1 or not os.environ.get("IDF_PATH"):
        raise SystemExit("Source the pinned ESP-IDF environment, then run python3 tools/qualify.py")
    os.environ["IDF_PATH"] = str(Path(os.environ["IDF_PATH"]).resolve())
    directory = Path(tempfile.mkdtemp(prefix="build-qualification-", dir=ROOT))
    try:
        qualify(Path(os.environ["IDF_PATH"]), directory)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as error:
        raise SystemExit(f"Qualification failed. See {directory}: {error}") from error
    print(f"Build report saved to {directory / 'report.json'}")
