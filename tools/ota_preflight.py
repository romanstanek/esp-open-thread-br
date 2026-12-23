"""Check an app-only OTA candidate against trusted qualification and console records."""
import argparse
from functools import reduce
import hashlib
import json
from operator import xor
from pathlib import Path
import re

from fast_nud import check_fast_nud
from qualify import BOARDS, check_application, sha256_hex


OTA_PROFILES = {board: ("ota",) for board in (*BOARDS, "mp10")}
OTA_PROFILES["p4"] = ("ota", "ota-recovery")


def qualified(report, board, profile="ota"):
    if profile not in OTA_PROFILES.get(board, ()):
        raise ValueError("unsupported board or OTA profile")
    sdk = report.get("sdk")
    if (not isinstance(sdk, dict) or set(sdk) != {"esp-idf", "openthread", "lwip"} or
            any(not isinstance(rev, str) or not re.fullmatch("[0-9a-f]{40}", rev) for rev in sdk.values()) or
            not sha256_hex(report.get("idf_patch_sha256"))):
        raise ValueError("invalid SDK revisions or patch digest")
    checkout = report["checkout"]
    if checkout["dirty"] is not False or not re.fullmatch("[0-9a-f]{40}", checkout["commit"]):
        raise ValueError("clean qualification required")
    rows = [row for row in report["builds"] if row["board"] == board and row["layout"] == "ota"]
    if len(rows) != 1 or rows[0].get("profile", "ota" if board in BOARDS else None) != profile:
        raise ValueError("expected exactly one dual-slot build for the board")
    row = rows[0]
    for value in (row["app_elf_sha256"], row["flash_files"]["open_br_ping.bin"],
                  row["flash_files"]["partition_table/partition-table.bin"]):
        if not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError("invalid qualification digest")
    return row


def _check_segments(image):
    """Check the unsigned ESP-IDF app layout after check_application verifies its SHA."""
    count = image[1]
    if not 1 <= count <= 16:  # ESP_IMAGE_MAX_SEGMENTS
        raise ValueError("invalid ESP segment count")
    offset = 24
    trailer = len(image) - 33  # checksum byte followed by appended SHA-256
    checksum = 0xef
    view = memoryview(image)
    for _ in range(count):
        if offset + 8 > trailer:
            raise ValueError("truncated ESP segment header")
        size = int.from_bytes(image[offset + 4:offset + 8], "little")
        offset += 8
        if size % 4 or offset + size > trailer:
            raise ValueError("invalid ESP segment length")
        checksum = reduce(xor, view[offset:offset + size], checksum)
        offset += size
    # IDF process_checksum includes the checksum in the 16-byte alignment.
    if (offset | 15) != trailer or image[trailer] != checksum:
        raise ValueError("invalid ESP checksum or trailer position")


def check(board, baseline, candidate, capture, image, profile="ota"):
    old, new = (qualified(report, board, profile) for report in (baseline, candidate))
    for key in ("sdk", "idf_patch_sha256"):
        if baseline[key] != candidate[key]:
            raise ValueError("SDK or patch changed")
    boot = "bootloader/bootloader.bin"
    if not re.fullmatch("[0-9a-f]{64}", old["flash_files"][boot]) or old["flash_files"][boot] != new["flash_files"][boot]:
        raise ValueError("bootloader changed")
    table = "partition_table/partition-table.bin"
    if old["flash_files"][table] != new["flash_files"][table]:
        raise ValueError("partition layout changed")
    if old["app_elf_sha256"] == new["app_elf_sha256"]:
        raise ValueError("candidate already running")
    records = [line.strip() for line in capture.splitlines() if line.strip().startswith("ota_slot=")]
    if len(records) != 1 or capture.count("ota_slot=") != 1:
        raise ValueError("need one lab ota record")
    state = re.fullmatch(r"ota_slot=ota_([01]) version=\S+ ota_state=valid trial=(?:none|valid) "
                         r"fallback=[01] deadline_s=-1 elf=([0-9a-f]{64})", records[0])
    if not state or state[2] != old["app_elf_sha256"]:
        raise ValueError("expected confirmed running OTA slot with baseline ELF")
    if len(image) > 2 * 1024 * 1024:
        raise ValueError("candidate exceeds slot size")
    try:
        check_application(image, new["app_elf_sha256"], board)
        _check_segments(image)
        check_fast_nud(image)
    except SystemExit as exc:
        raise ValueError("invalid candidate application") from exc
    if hashlib.sha256(image).hexdigest() != new["flash_files"]["open_br_ping.bin"]:
        raise ValueError("candidate image digest mismatch")
    return "ota_" + str(1 - int(state[1]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=tuple(OTA_PROFILES))
    parser.add_argument("--profile", choices=("ota", "ota-recovery"), default="ota")
    for name in ("baseline", "candidate", "capture", "image"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        with args.image.open("rb") as stream:
            image = stream.read(2 * 1024 * 1024 + 1)
        slot = check(args.board, json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text()),
                     args.capture.read_text(errors="replace"), image, args.profile)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        parser.error("check trusted reports, board, confirmed slot capture and candidate image")
    print(f"PASS  offline identity and layout checks for {args.board}/{args.profile}, inactive slot {slot}")
