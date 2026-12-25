#!/usr/bin/env python3
"""Verify four isolated Backbone TMF builds and optionally match saved lab status logs."""
import argparse
from pathlib import Path
import re
import subprocess

from fleet_endurance import PROFILES, build_directory
from pair_preflight import capture_text
from restore_trial import status_boot_id
from verify import echo_queue_project, echo_reply_project, first_ra_project, frag_timeout_project, read_flags, verify


def check_p4_stage(root, profile="btmf"):
    """Check the exact staged project inputs copied by build-p4-usb.sh."""
    if profile not in ("btmf", "ota", "ota-recovery"):
        raise ValueError("unsupported P4 stage profile")
    root = Path(root).resolve()
    stage = root / f"build-p4-{profile}-project"
    experiment = root / "experiments/p4-router"
    for directory in (stage, stage / "main", stage / "boards", root / "main",
                      root / "boards", root / "experiments", experiment):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"missing or linked P4 directory {directory.name}")

    # OTA recovery selects different build flags, but stages the same sources as OTA.
    extras = (("boards/split_browse.cmake", "boards/btmf.cmake", "boards/btmf_udp.cmake")
              if profile == "btmf" else ("partitions-ota.csv", "sdkconfig.ota.defaults"))
    if profile == "btmf" and first_ra_project(root):
        extras += ("boards/first_ra.cmake",)
    if profile == "btmf" and echo_reply_project(root):
        extras += ("boards/echo_reply.cmake",)
    if profile == "btmf" and echo_queue_project(root):
        extras += ("boards/echo_queue.cmake",)
    if profile == "btmf" and frag_timeout_project(root):
        extras += ("boards/frag_timeouts.cmake",)
    sources = {name: root / name for name in ("CMakeLists.txt", "partitions.csv", "sdkconfig.defaults",
                                             "main/CMakeLists.txt", *extras)}
    sources.update({"main/idf_component.yml": experiment / "idf_component.yml",
                    "boards/p4.defaults": experiment / "p4.defaults",
                    "dependencies.esp32p4.lock": experiment / "dependencies.esp32p4.lock"})
    for path in (root / "main").iterdir():
        if not path.name.startswith(".") and path.suffix in (".c", ".cpp", ".h"):
            sources[f"main/{path.name}"] = path
    for subdir in ("main", "boards"):
        expected = {name for name in sources if name.startswith(subdir + "/")}
        actual = {f"{subdir}/{path.name}" for path in (stage / subdir).iterdir()}
        if actual != expected:
            raise ValueError(f"unexpected P4 staged {subdir} file set")
    allowed = {name.split("/")[0] for name in sources} | {"managed_components"}
    for path in stage.iterdir():
        if (path.is_symlink() or path.name not in allowed or
                (path.name == "managed_components" and not path.is_dir())):
            raise ValueError("unexpected P4 project entry")

    excluded = (b"CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG", b"CONFIG_OPENTHREAD_RADIO_SPINEL_UART",
                b"CONFIG_OPENTHREAD_TASK_SIZE", b"CONFIG_ETH_USE_SPI_ETHERNET", b"CONFIG_ETHERNET_SPI_")
    for name, source in sources.items():
        target = stage / name
        if any(path.is_symlink() or not path.is_file() for path in (source, target)):
            raise ValueError(f"missing or linked P4 input {name}")
        data = source.read_bytes()
        if name == "sdkconfig.defaults":
            data = b"".join(line for line in data.splitlines(keepends=True) if not line.startswith(excluded))
        if target.read_bytes() != data:
            raise ValueError(f"stale P4 input {name}")


def check_btmf_profile(build, board):
    # Require the exact experiment on every host before running the full
    # verifier, which also accepts passive BBR and baseline builds.
    expected = {"LAB_BOARD:STRING": board}
    for name in ("SRP", "SRP_MDNS", "BBR", "BTMF", "FAST_NUD", "OTA", "OTA_RECOVERY", "USB_RECOVERY"):
        expected[f"LAB_{name}:BOOL"] = "ON" if name in ("SRP", "SRP_MDNS", "BBR", "BTMF") else "OFF"
    for line in (build / "CMakeCache.txt").read_text().splitlines():
        if line.startswith("LAB_"):
            key, _, value = line.partition("=")
            if expected.pop(key, None) != value:
                raise ValueError(f"{board}: unexpected or repeated build option {key}")
    if expected:
        raise ValueError(f"{board}: incomplete Backbone TMF configuration")


def verify_fleet(root, status_dir=None):
    identities = {}
    for board in PROFILES:
        build = root / build_directory(board, btmf=True)
        check_btmf_profile(build, board)
        status = None if status_dir is None else status_dir / f"{board}.log"
        digest = verify(build, status, fleet_root=root)
        if digest in identities.values():
            raise ValueError(f"{board}: duplicate ELF identity")
        identities[board] = digest
    return identities


def check_radio(board, path):
    check_radio_lines(board, path.read_text().splitlines())


def check_radio_lines(board, rows):
    # lab status reads a cached version. The no-argument txpower command
    # issues a fresh Spinel GET without changing the transmitter setting.
    lines = [line.strip() for line in rows if line.strip() not in ("", "open-br>")]
    boot = [i for i, line in enumerate(lines) if line.startswith("Next boot:")]
    if len(boot) != 1 or any("txpower" in line or " dBm" in line or "usb ready=" in line
                             for line in lines[:boot[0]]):
        raise ValueError(f"{board}: ambiguous radio evidence")
    tail = lines[boot[0] + 1:]
    if (len(tail) < 3 or not re.fullmatch(r"(?:open-br> )?ot txpower", tail[0]) or
            not re.fullmatch(r"(?:0|-?[1-9][0-9]{0,2}) dBm", tail[1]) or
            not -128 <= int(tail[1].split()[0]) <= 127 or tail[2] != "Done"):
        raise ValueError(f"{board}: expected one successful ot txpower read after lab boot")
    if board == "p4":
        # Initial CDC connection does not count as a recovery attempt.
        clean = ("usb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 "
                 "tx_failures=0 attempts=0 reopens=0 restore_requests=0")
        if len(tail) != 5 or not re.fullmatch(r"(?:open-br> )?lab usb", tail[3]) or tail[4] != clean:
            raise ValueError("p4: expected clean USB status after ot txpower")
    elif len(tail) != 3:
        raise ValueError(f"{board}: unexpected records after ot txpower")
    return int(tail[1].split()[0])


def check_attachment(root, status_dir, identities):
    """Validate the four pre-fault snapshots and return boot IDs by board."""
    # handoff_peers imports check_btmf_profile from this module.
    from handoff_peers import boot_capable

    routers = []
    boots = {}
    for board in PROFILES:
        path = status_dir / f"{board}.log"
        flags = read_flags(root / build_directory(board, btmf=True))
        text = path.read_text()
        router = capture_text(text, flags, identities[board])
        if router["identity"] is None:
            raise ValueError(f"{board}: missing router identity")
        lines = [line.strip() for line in text.splitlines()]
        key = "p4_boot_id" if board == "p4" else "uart_boot_id"
        boots[board] = status_boot_id(lines, key)
        if bool(boots[board]) != boot_capable(root, board, True):
            raise ValueError(f"{board}: boot ID inconsistent with firmware")
        routers.append(router)
        check_radio_lines(board, lines)
    if (len({r["channel"] for r in routers}) != 1 or
            len({r["identity"][1] for r in routers}) != 1 or
            len({r["identity"][0] for r in routers}) != len(routers) or
            sum(r["role"] == "leader" for r in routers) != 1):
        raise ValueError("expected four distinct routers on one channel and partition with one leader")
    return boots


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-dir", type=Path, help="lab status, lab boot, ot txpower, then lab usb on P4 in BOARD.log")
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        identities = verify_fleet(root, args.status_dir)
        if args.status_dir is not None:
            check_attachment(root, args.status_dir, identities)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as error:
        parser.error(str(error))
    scope = "builds and saved attachment records" if args.status_dir else "builds only"
    print(f"PASS  four distinct Backbone TMF images ({scope})")
