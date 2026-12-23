"""Check one isolated, two-slot OTA trial against retained readbacks, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import struct
import zlib

from ota_layout import MB, LayoutError, parse, check as layout_check
from ota_preflight import OTA_PROFILES, _check_segments, check, qualified
from qualify import check_application

SECTOR = 4096
VALID, INVALID, ABORTED = 2, 3, 4
OUTCOMES = {"confirmed": VALID, "rejected": INVALID, "aborted": ABORTED}


def require(ok):
    if not ok:
        raise ValueError("inconsistent OTA trial evidence")


def records(raw):
    """Decode the pinned SDK's esp_ota_select_entry_t, indexed by app slot."""
    require(len(raw) == 2 * SECTOR)
    entries = {}
    for index in (0, 1):
        data = raw[index * SECTOR:(index + 1) * SECTOR]
        if data == b"\xff" * SECTOR:
            continue
        sequence, state, crc = struct.unpack_from("<I20xII", data)
        require(0 < sequence < 0xffffffff and crc == zlib.crc32(data[:4], 0xffffffff))
        slot = (sequence - 1) % 2
        require(slot not in entries and state in (VALID, INVALID, ABORTED))
        entries[slot] = (sequence, state, index, data)
    return entries


def transition(before, after, baseline, outcome):
    old, new = records(before), records(after)
    other = 1 - baseline
    require(baseline in old and old[baseline][1] == VALID and new.get(baseline) == old[baseline])
    seq = old[baseline][0]
    if other in old and old[other][1] == VALID:
        require(old[other][0] < seq)
    require(other in new and new[other][:2] == (seq + 1, OUTCOMES[outcome]))
    # An earlier failed attempt may have left the exact same sequence and
    # state. Without a distinct change these snapshots cannot prove a trial.
    require(other not in old or old[other][:2] != new[other][:2])
    return int(other in old and old[other][1] == VALID)


def unique(items):
    row = dict(items)
    require(len(items) == len(row))
    return row


def status(capture, slot, image, trial, fallback):
    # The verified ESP app descriptor begins after the first segment header.
    version = image[48:80].split(b"\0", 1)[0].decode("ascii")
    require(version and version.isprintable() and not any(c.isspace() for c in version))
    elf = image[176:208].hex()
    lines = [s.strip() for s in capture.splitlines() if s.strip().startswith("ota_slot=")]
    require(len(lines) == capture.count("ota_slot=") == 1)
    require(re.fullmatch(rf"ota_slot=ota_{slot} version={re.escape(version)} ota_state=valid trial={trial} "
                         rf"fallback={fallback} deadline_s=-1 elf={elf}", lines[0]))


def saved_profile(dataset, profile):
    """Check the byte layout in main/boot.c without exposing any dataset fields."""
    require(len(profile) == 44 and 0 < len(dataset) <= 254)
    version, custom, preference, rio = struct.unpack_from("BBbb", profile)
    require(version == 1 and custom in (0, 1) and -1 <= preference <= 1 and -1 <= rio <= 2)
    require(not custom or profile[4] == 0xfd or profile[4] & 0xe0 == 0x20)
    require(hashlib.sha256(dataset).digest() == profile[12:])
    fields = {}
    offset = 0
    while offset < len(dataset):
        require(offset + 2 <= len(dataset))
        tag, length = dataset[offset:offset + 2]
        offset += 2
        require(tag not in fields and offset + length <= len(dataset))
        fields[tag] = dataset[offset:offset + length]
        offset += length
    require(fields.get(3) == b"OpenBR-Lab")
    for tag, size in ((0, 3), (1, 2), (2, 8), (5, 16), (7, 8), (14, 8)):
        require(len(fields.get(tag, b"")) == size)


def review(directory, board, profile, outcome, *, preserve=False):
    seen = set()

    def read(name, limit=2 * MB):
        path = directory / name
        info = path.lstat()
        identity = info.st_dev, info.st_ino
        require(stat.S_ISREG(info.st_mode) and identity not in seen)
        seen.add(identity)
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        require(0 < len(data) <= limit)
        return data

    before = read("before.log").decode()
    old, new = (json.loads(read(name), object_pairs_hook=unique) for name in ("baseline.json", "candidate.json"))
    original, image = read("baseline.bin"), read("candidate.bin")
    candidate = int(check(board, old, new, before, image, profile)[-1])
    prior = 1 - candidate
    left = qualified(old, board, profile)
    require(hashlib.sha256(original).hexdigest() == left["flash_files"]["open_br_ping.bin"])
    try:
        check_application(original, left["app_elf_sha256"], board)
        _check_segments(original)
    except SystemExit as exc:
        raise ValueError("invalid baseline") from exc
    table = read("partition-table.bin")
    require(hashlib.sha256(table).hexdigest() == left["flash_files"]["partition_table/partition-table.bin"])
    layout_check(parse(table), "ota", MB << (image[3] >> 4))
    for slot, app in ((prior, original), (candidate, image)):
        raw = read(f"ota_{slot}.bin")
        require(len(raw) == 2 * MB and raw.startswith(app))
    fallback = transition(read("before.otadata"), read("after.otadata"), prior, outcome)
    status(before, prior, original, "(?:none|valid)", fallback)
    confirmed = outcome == "confirmed"
    if confirmed:
        status(read("confirmed.log").decode(), candidate, image, "valid", 1)
    else:
        require(not (directory / "confirmed.log").exists())
    selected = candidate if confirmed else prior
    status(read("after.log").decode(), selected, image if confirmed else original, "none", int(confirmed))
    if preserve:
        dataset, saved = read("before.tlv", 254), read("before.profile", 44)
        saved_profile(dataset, saved)
        require(read("after.tlv", 254) == dataset and read("after.profile", 44) == saved)
    return dict(board=board, profile=profile, outcome=outcome, running_slot=selected,
                baseline_slot=prior, fallback_sector_unchanged=True, saved_profile_checked=preserve)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("board", choices=tuple(OTA_PROFILES))
    parser.add_argument("outcome", choices=tuple(OUTCOMES))
    parser.add_argument("--profile", choices=("ota", "ota-recovery"), default="ota")
    parser.add_argument("--saved-profile", action="store_true",
                        help="also compare private active dataset TLVs and the saved boot profile")
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.directory, args.board, args.profile, args.outcome,
                                preserve=args.saved_profile)))
    except (OSError, LayoutError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        parser.error("check slot images, metadata transition, reports and status captures")
