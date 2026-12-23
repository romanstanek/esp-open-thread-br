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

from fast_nud import check_fast_nud
from verify import matches_board, matches_uart_flash

ROOT = Path(__file__).resolve().parents[1]
BOARDS = ("s3", "c3", "waveshare")
PROFILES = ("factory", "ota", "srp", "mdns")
# Chip id and log2(flash size in MB), matching the ESP image header.
BOARD_IMAGE = {"s3": (9, 3), "c3": (5, 3), "waveshare": (9, 4)}
# Extra OTA targets are outside the twelve-build qualification matrix.
# MP10 and Waveshare share an S3/16 MB header. The trusted board-specific
# ELF digest distinguishes their Ethernet drivers and pin assignments.
OTA_IMAGE = {**BOARD_IMAGE, "mp10": (9, 4)}
P4_IMAGE_FLAGS = {"IDF_TARGET": '"esp32p4"', "ESPTOOLPY_FLASHSIZE": '"16MB"',
                  "IDF_FIRMWARE_CHIP_ID": "0x12"}
ETHERNET_DRIVERS = ("espressif/ethernet_init", "espressif/w5500", "espressif/wiznet_common")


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


def sha256_hex(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def ethernet_evidence(deps):
    # A lock version can stay the same while the fetched component bytes change.
    if not isinstance(deps, dict):
        raise ValueError("Missing Ethernet driver evidence")
    found = {}
    for name in ETHERNET_DRIVERS:
        entry = deps.get(name)
        version = entry.get("version") if isinstance(entry, dict) else None
        component_hash = entry.get("component_hash") if isinstance(entry, dict) else None
        if not isinstance(version, str) or not version or version != version.strip():
            raise ValueError(f"Missing Ethernet driver version for {name}")
        if not sha256_hex(component_hash):
            raise ValueError(f"Missing Ethernet driver hash for {name}")
        found[name] = {"version": version, "component_hash": component_hash}
    return found


def check_application(image, elf_sha256, board):
    # app_elf_sha256 is the evidence digest. The flashed image has to embed it
    # and carry this board's chip id and flash settings, or the label is unverified.
    desc = image[32:288]
    if (len(image) < 320 or image[0] != 0xe9 or image[23] != 1 or
            int.from_bytes(image[28:32], "little") < 256 or
            int.from_bytes(desc[:4], "little") != 0xabcd5432):
        raise SystemExit("Missing ESP-IDF application descriptor or image digest")
    if hashlib.sha256(image[:-32]).digest() != image[-32:]:
        raise SystemExit("Application image digest mismatch")
    if desc[144:176] != bytes.fromhex(elf_sha256):
        raise SystemExit("Application binary and ELF do not match")
    if board == "p4":
        # The P4 chip ID alone cannot distinguish pre-v3 silicon.
        matches = matches_board(image, P4_IMAGE_FLAGS)
    else:
        matches = matches_uart_flash(image) and OTA_IMAGE.get(board) == (
            int.from_bytes(image[12:14], "little"), image[3] >> 4)
    if not matches:
        raise SystemExit(f"Application image target mismatch for {board}")


def check_profile(build, board, profile):
    # Verification checks a build against its own configuration. Also ensure
    # the runner cannot label a stale or misdirected build as another variant.
    expected = {
        "LAB_BOARD:STRING": board,
        "LAB_OTA:BOOL": "ON" if profile == "ota" else "OFF",
        "LAB_SRP:BOOL": "ON" if profile in ("srp", "mdns") else "OFF",
        "LAB_SRP_MDNS:BOOL": "ON" if profile == "mdns" else "OFF",
    }
    # Historical caches may predate individual experiments. Any switch
    # present must be unambiguous and explicitly disabled in this matrix.
    optional = {f"LAB_{name}:BOOL" for name in
                ("FAST_NUD", "BBR", "BTMF", "OTA_RECOVERY", "USB_RECOVERY")}
    seen = set()
    cache = {}
    for line in (build / "CMakeCache.txt").read_text().splitlines():
        key, _, value = line.partition("=")
        if not key.startswith("LAB_"):
            continue
        if key in seen:
            raise SystemExit(f"Repeated {key} setting for {board}/{profile}")
        seen.add(key)
        if key in expected:
            cache[key] = value
        elif key not in optional or value != "OFF":
            raise SystemExit(f"Experimental {key} setting for {board}/{profile}")
    if cache != expected:
        raise SystemExit(f"Build configuration mismatch for {board}/{profile}: {cache}")


def matrix_build(board, profile):
    return ROOT / (("build-" if profile == "factory" else f"build-{profile}-") + board)


def record(board, profile):
    # The ESP-IDF environment provides PyYAML. Import only for real builds.
    import yaml

    build = matrix_build(board, profile)
    check_profile(build, board, profile)
    # A retained matrix is checked without rerunning the toolchain. Bind
    # the W5500 driver evidence to the same bytes we hash below.
    config = (build / "sdkconfig").read_bytes()
    lines = set(config.decode().splitlines())
    expected = {"CONFIG_ETHERNET_SPI_DEV0_W5500=y", "CONFIG_ETHERNET_SPI_DEV1_NONE=y",
                "CONFIG_ETHERNET_SPI_USE_W5500=1", "CONFIG_OPENTHREAD_RX_ON_WHEN_IDLE=y"}
    active = {line for line in lines if line.startswith(("CONFIG_ETHERNET_SPI_DEV0_",
              "CONFIG_ETHERNET_SPI_DEV1_", "CONFIG_ETHERNET_SPI_USE_"))
              and not line.startswith("CONFIG_ETHERNET_SPI_DEV0_ID=") and not line.endswith("=0")}
    if not expected <= lines or active - expected:
        raise ValueError(f"Expected W5500 configuration for {board}/{profile}")
    ota = profile == "ota"
    lock = ROOT / ("dependencies.esp32c3.lock" if board == "c3" else "dependencies.lock")
    loaded = yaml.safe_load(lock.read_text())
    deps = loaded.get("dependencies") if isinstance(loaded, dict) else None
    if not isinstance(deps, dict):
        raise ValueError("Dependency lock is missing component versions")
    drivers = ethernet_evidence(deps)
    elf_sha256 = digest(build / "open_br_ping.elf")
    image = (build / "open_br_ping.bin").read_bytes()
    check_application(image, elf_sha256, board)
    check_fast_nud(image)
    files = ["bootloader/bootloader.bin", "partition_table/partition-table.bin", "open_br_ping.bin"]
    if ota:
        files.append("ota_data_initial.bin")
    flash_files = {}
    for name in files:
        flash_files[name] = hashlib.sha256(image).hexdigest() if name == "open_br_ping.bin" else digest(build / name)
    return {
        "board": board, "profile": profile, "layout": "ota" if ota else "factory",
        "app_elf_sha256": elf_sha256,
        "flash_files": flash_files,
        "sdkconfig_sha256": hashlib.sha256(config).hexdigest(),
        "dependency_lock_sha256": digest(lock),
        "ethernet_drivers": drivers,
        "versions": {name: entry["version"] for name, entry in deps.items()},
    }


def check_build_log(directory, board, profile, elf):
    log = directory / f"{profile}-{board}.log"
    expected = f"board={board} app_elf_sha256={elf}"
    text = log.read_text(errors="replace")
    identities = [line.strip() for line in text.splitlines()
                  if line.strip().startswith("board=") or "app_elf_sha256=" in line]
    if identities != [expected] or text.count(expected) != 1:
        raise ValueError("build log and qualification identity disagree")


def check_artifacts(directory, report):
    # Never derive a path from a report label. Require the complete matrix,
    # allowing reports to list its rows in any order.
    expected = {(board, profile) for board in BOARDS for profile in PROFILES}
    rows = report.get("builds")
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("Incomplete qualification matrix")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid build record")
        board, profile = row.get("board"), row.get("profile")
        if not isinstance(board, str) or not isinstance(profile, str) or (board, profile) not in expected:
            raise ValueError("Unexpected or repeated board/profile")
        expected.remove((board, profile))
        actual = record(board, profile)
        if row != actual:
            raise ValueError(f"Local build differs from report for {board}/{profile}")
        elf = actual["app_elf_sha256"]
        if elf in seen:
            raise ValueError(f"Repeated ELF identity for {board}/{profile}")
        seen.add(elf)
        check_build_log(directory, board, profile, elf)


def command_logs(directory):
    # A later edit of a retained log must not still match the published report.
    names = ["sdk.log", "host.log"]
    for profile in PROFILES:
        for board in BOARDS:
            names.append(f"{profile}-{board}.log")
    logs = {}
    for name in names:
        path = directory / name
        if path.is_symlink() or not path.exists() or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"Missing qualification log {name}")
        logs[name] = digest(path)
    extra = [path.name for path in directory.iterdir() if path.name.endswith(".log") and path.name not in logs]
    if extra:
        raise ValueError("Unexpected qualification log")
    return logs


def run(directory, name, *command):
    log = directory / (name + ".log")
    print(f"Running {name} ({log})", flush=True)
    with log.open("xb+") as output:
        subprocess.run(command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT, check=True)
        output.seek(0)
        return hashlib.sha256(output.read()).hexdigest()


def qualify(idf, directory):
    initial = checkout()
    logs = {"sdk.log": run(directory, "sdk", "tools/check-sdk.sh")}
    revisions = {name: git(path, "rev-parse", "HEAD") for name, path in (
        ("esp-idf", idf), ("openthread", idf / "components/openthread/openthread"),
        ("lwip", idf / "components/lwip/lwip"))}
    logs["host.log"] = run(directory, "host", "tools/test.sh")
    builds = []
    for profile in PROFILES:
        for board in BOARDS:
            options = [] if profile == "factory" else ["--" + profile]
            name = f"{profile}-{board}"
            logs[name + ".log"] = run(directory, name, "tools/build.sh", *options, board)
            builds.append(record(board, profile))
    report = {"scope": "host tests and builds only", "checkout": initial, "sdk": revisions,
              "idf_patch_sha256": digest(ROOT / "tools/idf62-host.patch"),
              "logs": logs, "builds": builds}
    # A later build can overwrite an earlier image without changing the
    # source checkout. Reopen all twelve sets before publishing evidence.
    check_artifacts(directory, report)
    # Include the final artifact scan in the checkout and log checks.
    if initial != checkout():
        raise SystemExit("Checkout changed during verification. Retained logs only.")
    if command_logs(directory) != logs:
        raise ValueError("Command logs changed during verification")
    pending = directory / "report.tmp"
    pending.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    pending.rename(directory / "report.json")


def main():
    if len(sys.argv) == 3 and sys.argv[1] in ("--check-logs", "--check-artifacts"):
        artifacts = sys.argv[1] == "--check-artifacts"
        directory = Path(sys.argv[2])
        try:
            report = json.loads((directory / "report.json").read_text())
            if not isinstance(report, dict) or report.get("logs") != command_logs(directory):
                raise ValueError("Log hashes do not match report")
            if artifacts:
                check_artifacts(directory, report)
        except (OSError, ValueError, ImportError, KeyError) as error:
            kind = "Artifact" if artifacts else "Log"
            raise SystemExit(f"{kind} check failed: {error}") from error
        if artifacts:
            print("PASS  All local board/profile artifacts match report.json")
        print("PASS  All qualification logs match report.json")
        sys.exit(0)
    if len(sys.argv) != 1 or not os.environ.get("IDF_PATH"):
        raise SystemExit("Source the pinned ESP-IDF environment, then run python3 tools/qualify.py")
    os.environ["IDF_PATH"] = str(Path(os.environ["IDF_PATH"]).resolve())
    directory = Path(tempfile.mkdtemp(prefix="build-qualification-", dir=ROOT))
    try:
        qualify(Path(os.environ["IDF_PATH"]), directory)
        import qualification_cleanup

        if not stat.S_ISREG((directory / "report.json").lstat().st_mode):
            raise ValueError("Missing matrix qualification report")
        builds = [matrix_build(board, profile) for profile in PROFILES for board in BOARDS]
        qualification_cleanup.cleanup(ROOT, builds, host=True)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as error:
        raise SystemExit(f"Qualification failed. See {directory}: {error}") from error
    print(f"Build report saved to {directory / 'report.json'}")


if __name__ == "__main__":
    main()
