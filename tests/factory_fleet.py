"""Rehearse four factory backups against retained local binaries, with synthetic ROMs only."""
import argparse
from hashlib import sha256
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from fleet_endurance import HOST_LINKS, PROFILES
import factory_backup as backup
import factory_transition as transition

Tool = run_path(str(HERE / "factory_backup.py"))["Tool"]


def save_slot(directory, board, data):
    (directory / (board + ".before.bin")).write_bytes(data)
    (directory / (board + ".before.sha256")).write_text(sha256(data).hexdigest() + "\n")


def prepare(installation, current):
    devices = {}
    for index, board in enumerate(PROFILES, 1):
        build, app, elf, table = transition.artifact(transition.ROOT, board, False)
        mac = bytes([2, 0, 0, 0, 0, index])
        chip, _, offset = backup.chip(board)
        (installation / (board + ".ident.log")).write_text(
            f"Chip type: {chip} (simulation)\nUSB mode: USB-Serial/JTAG\n"
            f"MAC: {mac.hex(':')}\nMAC: {mac.hex(':')}\n")
        identity = "app_elf_sha256=" + elf
        record = [f"board={board} {identity}"]
        for name in transition.FLASH:
            path = build / name
            record.append(f"{transition.digest(path)} {path.stat().st_size} {name}")
        (installation / (board + ".candidate")).write_text("\n".join(record) + "\n")
        status = f"{identity}\n{HOST_LINKS[board]} role=router channel=20 rcp=fixture-{board}\n"
        (installation / (board + ".status")).write_text(status)
        (current / (board + ".status")).write_text(status.replace("role=router", "role=leader") if index == 1 else status)
        for suffix in (".pt", ".freshpt"):
            (installation / (board + suffix)).write_bytes(table)
        # The previous backup predates this installation. The new one must
        # reproduce the entire slot including bytes beyond the current app.
        save_slot(installation, board, bytes([index]) * (2 * backup.MB))
        device = Tool(board, mac, table, app)
        boot = (build / transition.FLASH[0]).read_bytes()
        device.data[offset] = boot.ljust(backup.TABLE_OFFSET - offset, b"\xff")
        devices[board] = device
    return devices


def rehearse(candidate, pin):
    if not __debug__:
        raise SystemExit("Run the rehearsal without Python optimization so assertions are checked")
    with TemporaryDirectory() as tmp:
        installation, current = (Path(tmp).resolve() / name for name in ("installation", "current"))
        for directory in (installation, current):
            directory.mkdir(mode=0o700)
        devices = prepare(installation, current)
        for board, device in devices.items():
            with patch.dict(sys.modules, esptool=device):
                summary = backup.collect(board, installation, current, device.connect)
            assert device.closed and len(device.calls) == 6
            assert summary == backup.review(board, installation, current)
            assert summary["boot_matches_generated"]

        def compare():
            return transition.compare(transition.ROOT, candidate, installation, current, report_sha256=pin)

        evidence = compare()
        assert set(evidence["boards"]) == set(PROFILES)
        for board, result in evidence["boards"].items():
            assert result["readback_checked"] and not result["historical_slot_matches_installed"]
            assert result["readback_slot_sha256"] == sha256(devices[board].data[backup.SLOT]).hexdigest()
        # Same chip and flash size. Recompute the file checksum so rejection
        # requires matching the application to the original board.
        save_slot(current, "mp10", devices["waveshare"].data[backup.SLOT])
        for check in (lambda: backup.review("mp10", installation, current), compare):
            try:
                check()
            except ValueError as error:
                assert str(error) in ("factory application changed", "mp10: backup is not the installed application"), error
            else:
                raise AssertionError("accepted another board's application")
        print("PASS  four simulated factory backups and pinned transition, swapped application rejected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fleet", type=Path, required=True)
    parser.add_argument("--report-sha256", required=True)
    args = parser.parse_args()
    rehearse(args.fleet.resolve(), args.report_sha256)
