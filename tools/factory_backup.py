"""Attended factory backup. No port discovery, flash writes, resets or device defaults.

The exclusive maintenance owner supplies a context manager for an identified
host already in ROM download mode. Running the RAM stub interrupts normal
operation. Never call during endurance collection. Keep all inputs private.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from factory_transition import check_current_status, check_slot, installed
from fleet_endurance import PROFILES, build_directory
from ota_layout import LayoutError, MB, TABLE_MAX, TABLE_OFFSET
from qualify import ROOT, digest
from qualify_fleet import FLASH, regular, require
from soak_report import unique_fields
from verify import read_flags

SLOT = 0x20000
SUFFIXES = (".pt", ".boot.bin", ".before.bin", ".before.sha256", ".backup.json")


def chip(board):
    require(board in PROFILES, "unexpected board")
    return ("ESP32-P4", 18, 0x2000) if board == "p4" else ("ESP32-S3", 9, 0)


def _identities(installation):
    """Bind each verified base MAC to the exact bytes of its private log."""
    result = {}
    seen = set()
    for board in PROFILES:
        raw = regular(installation, board + ".ident.log").read_bytes()
        lines = raw.decode("utf-8").splitlines()
        def fields(key):
            return [line.partition(":")[2].strip() for line in lines if line.startswith(key + ":")]
        family = fields("Chip type")
        macs = fields("MAC")
        require(len(family) == 1 and family[0].split(" ")[0] == chip(board)[0]
                and fields("USB mode") == ["USB-Serial/JTAG"] and len(macs) == 2 and macs[0] == macs[1]
                and re.fullmatch(r"[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}", macs[0]),
                f"{board}: incomplete installation identity")
        mac = bytes.fromhex(macs[0].replace(":", ""))
        require(any(mac) and not mac[0] & 1 and mac not in seen, "invalid or duplicate base MAC")
        seen.add(mac)
        result[board] = mac, sha256(raw).hexdigest()
    return result


def inventory(installation):
    """Read the two matching base MAC observations in each successful read-mac log."""
    return {board: mac for board, (mac, _) in _identities(installation).items()}


def read_device(api, rom, board, expected_mac, table, image):
    family, number, offset = chip(board)
    require(not rom.IS_STUB and not rom.secure_download_mode and rom.CHIP_NAME == family
            and rom.get_chip_id() == number and rom.uses_usb_jtag_serial() and not rom.get_secure_boot_enabled()
            and not rom.get_flash_encryption_enabled(), "unexpected device or unsupported flash configuration")
    require(bytes(rom.read_mac("BASE_MAC")) == expected_mac, "wrong physical board")
    stub = api.run_stub(rom)
    require(stub.IS_STUB and stub.CHIP_NAME == family and bytes(stub.read_mac("BASE_MAC")) == expected_mac,
            "RAM stub identity mismatch")
    api.attach_flash(stub)
    require(api.detect_flash_size(stub) == ("8MB" if board == "s3" else "16MB"), "unexpected flash size")

    def read(start, length):
        data = api.read_flash(stub, start, length, no_progress=True)
        require(isinstance(data, bytes) and len(data) == length, "incomplete flash read")
        return data

    require(read(TABLE_OFFSET, TABLE_MAX) == table, "unexpected factory layout")
    boot = read(offset, TABLE_OFFSET - offset)
    slot = read(SLOT, 2 * MB)
    require(slot.startswith(image), "factory application changed")
    require(read(SLOT, 2 * MB) == slot and read(offset, len(boot)) == boot
            and read(TABLE_OFFSET, TABLE_MAX) == table, "flash changed between reads")
    return boot, slot


def write(path, data):
    with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    require(path.read_bytes() == data, "local backup verification failed")


def collect(board, installation, directory, connect, *, root=ROOT):
    """Back up one board. connect() supplies a fresh, context-managed esptool ROM loader."""
    import esptool
    require(esptool.__version__ == "5.7.0", "use the pinned SDK environment")
    chip(board)
    installation, directory = Path(installation).resolve(), Path(directory).resolve()
    require(directory.is_dir() and not directory.stat().st_mode & 0o077 and directory != installation,
            "use a separate private backup directory")
    for suffix in SUFFIXES:
        require(not os.path.lexists(directory / (board + suffix)), "backup path already used")
    expected_mac, identity_digest = _identities(installation)[board]
    image, elf, table = installed(root, installation, board)
    build = root / build_directory(board)
    status = regular(directory, board + ".status")
    original = regular(installation, board + ".status")
    require(not status.samefile(original), "reused installation status")
    status_digest = digest(status)
    check_current_status(status, original, read_flags(build), elf)
    with connect() as rom:
        boot, slot = read_device(esptool, rom, board, expected_mac, table, image)
    require(digest(status) == status_digest, "status changed during collection")
    require(digest(regular(installation, board + ".ident.log")) == identity_digest,
            "installation identity changed during collection")
    slot_digest = sha256(slot).hexdigest()
    for suffix, data in zip(SUFFIXES[:-1], (table, boot, slot, (slot_digest + "\n").encode())):
        write(directory / (board + suffix), data)
    require(check_slot(directory, board, image) == (True, slot_digest), "backup verification failed")
    summary = receipt(board, build, elf, status_digest, slot_digest, boot, table)
    # Keep the identity binding out of console and API summaries.
    private = dict(summary, identity_log_sha256=identity_digest)
    write(directory / (board + ".backup.json"), (json.dumps(private, sort_keys=True) + "\n").encode())
    return summary


def receipt(board, build, elf, status_digest, slot_digest, boot, table):
    offset = chip(board)[2]
    generated = regular(build, FLASH[0]).read_bytes()
    require(len(boot) == TABLE_OFFSET - offset, "incomplete boot region")
    return dict(board=board, installed_elf=elf, status_sha256=status_digest,
                boot_offset=offset, boot_region_sha256=sha256(boot).hexdigest(),
                boot_matches_generated=boot.startswith(generated), slot_sha256=slot_digest,
                partition_sha256=sha256(table).hexdigest())


def review(board, installation, directory, *, root=ROOT):
    """Recompute the completed receipt from original artifacts and private readbacks."""
    return _review(board, installation, directory, root, _identities(installation)[board][1])


def _review(board, installation, directory, root, identity_digest):
    image, elf, table = installed(root, installation, board)
    build = root / build_directory(board)
    status = regular(directory, board + ".status")
    original = regular(installation, board + ".status")
    require(not status.samefile(original), "reused installation status")
    check_current_status(status, original, read_flags(build), elf)
    require(regular(directory, board + ".pt").read_bytes() == table, "unexpected factory layout")
    match, slot_digest = check_slot(directory, board, image)
    require(match, "factory application changed")
    boot = regular(directory, board + ".boot.bin").read_bytes()
    expected = receipt(board, build, elf, digest(status), slot_digest, boot, table)
    saved = json.loads(regular(directory, board + ".backup.json").read_text(), object_pairs_hook=unique_fields)
    private = dict(expected, identity_log_sha256=identity_digest)
    require(json.dumps(saved, sort_keys=True) == json.dumps(private, sort_keys=True), "backup receipt mismatch")
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recheck four completed backup receipts offline.")
    parser.add_argument("installation", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        installation = args.installation.resolve()
        identities = _identities(installation)
        results = {board: _review(board, installation, args.directory.resolve(), ROOT, log_digest)
                   for board, (_, log_digest) in identities.items()}
    except (ValueError, OSError, LayoutError, SystemExit, KeyError, RecursionError):
        parser.error("Cannot verify complete factory backups")
    print(json.dumps(results, sort_keys=True, indent=2))
