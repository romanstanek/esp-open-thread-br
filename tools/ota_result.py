"""Check one isolated, two-slot OTA trial against retained readbacks, offline."""
import argparse
import hashlib
from ipaddress import IPv6Network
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


class UnchangedFailure(ValueError):
    """The snapshots cannot distinguish a repeated failure from no attempt."""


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
    if before == after and outcome in ("rejected", "aborted"):
        raise UnchangedFailure("inconclusive OTA trial, unchanged failure metadata cannot prove a new attempt")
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
    page, channel = struct.unpack(">BH", fields[0])
    require(page == 0 and 11 <= channel <= 26)
    return channel


def live_status(text, board, image, saved, channel, *, restarted):
    from fleet_endurance import HOST_LINKS
    from handoff_topology import parse_status
    from restore_trial import BOOT_CHECK_FORMAT, P4_BOOT_FORMAT, UART_BOOT_FORMAT, check_commands

    marker = P4_BOOT_FORMAT if board == "p4" else UART_BOOT_FORMAT
    require(marker in image and BOOT_CHECK_FORMAT in image)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    check_commands(lines)
    require(len(lines) >= 5 and lines[0].startswith("ota_slot=") and
            lines[2] == "app_elf_sha256=" + image[176:208].hex())
    require(text.count("boot_restore=") == text.count("Next boot") == text.count("boot_check") == 1)
    if restarted or lines[1] != "boot_restore=not_started":
        record = re.fullmatch(r"boot_restore=(armed|unarmed) started_ms=(\d+) finished_ms=(\d+) "
                              r"role_waits=\d+ link_waits=\d+ role_retries=\d+ link_retries=\d+", lines[1])
        require(record and int(record[2]) <= int(record[3]) and (not restarted or record[1] == "armed"))
    omr = "custom" if saved[1] else "auto"
    rio = ("low", "med", "high", "auto")[struct.unpack_from("b", saved, 3)[0] + 1]
    require(lines[-2:] == [f"Next boot: automatic, OMR={omr} RIO={rio} (requires matching dataset)",
                           "boot_check=match"])
    # Only the custom prefix in the validated boot profile can authorize a global OMR.
    custom = IPv6Network((saved[4:12] + bytes(8), 64)) if saved[1] else None
    state = parse_status(text, ota_custom_omr=custom)
    require(state.ready and state.host == HOST_LINKS[board] and state.channel == channel and state.boot_id)
    return state


def review(directory, board, profile, outcome, *, preserve=False, live=False):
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
    after = read("after.log").decode()
    running = image if confirmed else original
    status(after, selected, running, "none", int(confirmed))
    preserve = preserve or live
    if preserve:
        dataset, saved = read("before.tlv", 254), read("before.profile", 44)
        channel = saved_profile(dataset, saved)
        require(read("after.tlv", 254) == dataset and read("after.profile", 44) == saved)
        if live:
            initial = live_status(before, board, original, saved, channel, restarted=False)
            final = live_status(after, board, running, saved, channel, restarted=True)
            require(initial.boot_id != final.boot_id and initial.radio == final.radio)
    return dict(board=board, profile=profile, outcome=outcome, running_slot=selected,
                baseline_slot=prior, fallback_sector_unchanged=True, saved_profile_checked=preserve,
                live_profile_checked=live)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("board", choices=tuple(OTA_PROFILES))
    parser.add_argument("outcome", choices=tuple(OUTCOMES))
    parser.add_argument("--profile", choices=("ota", "ota-recovery"), default="ota")
    parser.add_argument("--saved-profile", action="store_true",
                        help="also compare private active dataset TLVs and the saved boot profile")
    parser.add_argument("--live-profile", action="store_true",
                        help="also require saved bytes, matching live routes and a fresh automatic restore")
    args = parser.parse_args()
    try:
        print(json.dumps(review(args.directory, args.board, args.profile, args.outcome,
                                preserve=args.saved_profile, live=args.live_profile)))
    except UnchangedFailure as exc:
        parser.error(str(exc))
    except (OSError, LayoutError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        parser.error("check slot images, metadata transition, reports and status captures")
