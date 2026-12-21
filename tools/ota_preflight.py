"""Check an app-only OTA candidate against trusted qualification and console records."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from qualify import BOARDS


def qualified(report, board):
    checkout = report["checkout"]
    if checkout["dirty"] is not False or not re.fullmatch("[0-9a-f]{40}", checkout["commit"]):
        raise ValueError("clean qualification required")
    rows = [row for row in report["builds"] if row["board"] == board and row["layout"] == "ota"]
    if len(rows) != 1 or rows[0].get("profile", "ota") != "ota":
        raise ValueError("expected exactly one dual-slot build for the board")
    row = rows[0]
    for value in (row["app_elf_sha256"], row["flash_files"]["open_br_ping.bin"],
                  row["flash_files"]["partition_table/partition-table.bin"]):
        if not re.fullmatch("[0-9a-f]{64}", value):
            raise ValueError("invalid qualification digest")
    return row


def check(board, baseline, candidate, capture, image):
    old, new = (qualified(report, board) for report in (baseline, candidate))
    for key in ("sdk", "idf_patch_sha256"):
        if not baseline[key] or baseline[key] != candidate[key]:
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
    if len(records) != 1:
        raise ValueError("need one lab ota record")
    state = re.fullmatch(r"ota_slot=ota_([01]) version=\S+ ota_state=valid trial=(?:none|valid) "
                         r"fallback=[01] deadline_s=-1 elf=([0-9a-f]{64})", records[0])
    if not state or state[2] != old["app_elf_sha256"]:
        raise ValueError("expected confirmed running OTA slot with baseline ELF")
    if not 320 <= len(image) <= 2 * 1024 * 1024 or image[176:208].hex() != new["app_elf_sha256"]:
        raise ValueError("candidate size or embedded ELF identity mismatch")
    if hashlib.sha256(image).hexdigest() != new["flash_files"]["open_br_ping.bin"]:
        raise ValueError("candidate image digest mismatch")
    return "ota_" + str(1 - int(state[1]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARDS)
    for name in ("baseline", "candidate", "capture", "image"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        with args.image.open("rb") as stream:
            image = stream.read(2 * 1024 * 1024 + 1)
        slot = check(args.board, json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text()),
                     args.capture.read_text(errors="replace"), image)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        parser.error("check trusted reports, board, confirmed slot capture and candidate image")
    print(f"PASS  offline identity and layout checks for {args.board}, inactive slot {slot}")
