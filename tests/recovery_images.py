"""Replay synthetic cold boots and in-place radio faults with retained images."""
import argparse
from hashlib import sha256
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
import restore_trial
import uart_trial
import usb_trial
from fleet_endurance import PROFILES, build_directory, extended_mac
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT, require
from soak_fixtures import add_echo_history
from verify import read_flags


def fixture(name):
    return run_path(str(HERE / (name + "_trial.py")))


def bind(directory, module, digest, key=None, *, reboot=False, build=None):
    for phase in ("before", "ready", "after"):
        path = directory / (phase + ".log")
        text = path.read_text().replace(module["ELF"], digest)
        if key:
            token = "fedcba9876543210" if reboot and phase == "before" else "0123456789abcdef"
            text = text.replace("routes ready", f"{key}={token}\nroutes ready")
        if build is not None:
            text = add_echo_history(text, build)
            if phase == "after":
                text = text.replace(" mac_unknown=0 mac_sec=0", " mac_unknown=1 mac_sec=2")
        path.write_text(text)


def check_mac(result, extra):
    mac = result["probe_traffic"]["mac"]
    require((mac.get("mac_unknown"), mac.get("mac_sec")) == ((1, 2) if extra else (None, None)),
            "unexpected recovery MAC deltas")


def fleet(root):
    cold, uart = fixture("restore"), fixture("uart")
    for board in PROFILES:
        build = root / build_directory(board, btmf=True)
        image = (build / "open_br_ping.elf").read_bytes()
        digest = sha256(image).hexdigest()
        flags = read_flags(build)
        p4 = board == "p4"
        require((P4_BOOT_FORMAT if p4 else UART_BOOT_FORMAT) in image, f"{board}: missing boot marker")
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            check = restore_trial.BOOT_CHECK_FORMAT in image
            cold["fixture"](directory, board, counters=cold["MAC"] + cold["SPINEL"], boot_check=check)
            key = "p4_boot_id" if p4 else "uart_boot_id"
            extra = extended_mac(image)
            bind(directory, cold, digest, key, reboot=True, build=build)
            result = restore_trial.verify(directory, board, flags, digest,
                                          expected_mac_extra=extra,
                                          require_uart_id=not p4, require_p4_id=p4, require_boot_check=check)
            check_mac(result, extra)
            require(result["boot_check"] == check, "unexpected live boot check coverage")
            require(result[key + "_checked"], "missing cold boot evidence")
            if not p4:
                uart_trial.check_btmf_profile(build, board)
                uart_trial.verify_board_flags(board, flags)
                for fault in ("reset", "timeout"):
                    uart["fixture"](directory, board, fault)
                    bind(directory, uart, digest, build=build)
                    result = uart_trial.verify(directory, board, flags, digest, fault=fault, expected_mac_extra=extra)
                    check_mac(result, extra)
    print("PASS  four simulated cold boots and six same-boot UART recoveries against retained fleet images")


def recovery(root):
    usb = fixture("usb")
    build = root / "build-p4-recovery"
    image = (build / "open_br_ping.elf").read_bytes()
    require(P4_BOOT_FORMAT in image and b"usb_boot_id=%016llx\n\0" in image, "missing P4 boot markers")
    flags = read_flags(build)
    digest = sha256(image).hexdigest()
    cache = (build / "CMakeCache.txt").read_text().splitlines()
    require(flags["IDF_TARGET"] == '"esp32p4"' and all(cache.count(row) == 1 for row in
            ("LAB_USB_RECOVERY:BOOL=ON", "LAB_OTA:BOOL=OFF", "LAB_BOARD:STRING=p4")), "wrong recovery profile")
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for idle in (False, True):
            usb["fixture"](directory, idle=idle)
            bind(directory, usb, digest, "p4_boot_id", build=build)
            extra = extended_mac(image)
            result = usb_trial.verify(directory, flags, digest, idle=idle, require_p4_id=True,
                                      expected_mac_extra=extra)
            check_mac(result, extra)
            require(result["p4_boot_id_checked"], "missing P4 recovery evidence")
    print("PASS  simulated idle and active same-boot USB recovery against retained P4 recovery image")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fleet", type=Path)
    parser.add_argument("--usb-recovery", type=Path)
    args = parser.parse_args()
    if not (args.fleet or args.usb_recovery):
        parser.error("supply at least one retained build root")
    if args.fleet:
        fleet(args.fleet)
    if args.usb_recovery:
        recovery(args.usb_recovery)
