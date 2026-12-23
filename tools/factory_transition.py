"""Compare a retained factory installation with a qualified four-board BTMF build.

Read-only. Run qualify_fleet.py --check in the candidate checkout first.
Saved files cannot prove present USB identity, readback freshness or bootability.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from btmf_fleet import check_btmf_profile, check_p4_stage
from fleet_endurance import PROFILES, build_directory
from ota_layout import MB, LayoutError, check, parse
from qualify import ROOT, check_application, check_profile, digest, git
from qualify_fleet import FLASH, LOGS, SCOPE, record, regular, require
from verify import read_flags, verify_board_flags, verify_status


def boot_difference(before, after):
    """Describe generated files only. Never substitute this for readback."""
    for image in (before, after):
        require(len(image) >= 32 + 80 + 33 and image[0] == 0xe9 and image[23] == 1 and
                80 <= int.from_bytes(image[28:32], "little") <= len(image) - 65 and
                image[32] == 0x50 and hashlib.sha256(image[:-32]).digest() == image[-32:],
                "bad bootloader descriptor or digest")
    if before == after:
        return "identical"
    # Pinned esp_bootloader_desc_t.date_time follows the first 40 bytes of
    # the descriptor. The final checksum byte precedes the appended SHA-256.
    if before[:72] == after[:72] and before[96:-33] == after[96:-33] and before[72:96] != after[72:96]:
        return "timestamp_and_trailer_only"
    return "other_changes"


def artifact(root, board, candidate):
    build = root / build_directory(board, btmf=candidate)
    # Two S3 hosts share chip and flash geometry but use different RCP
    # pins and Ethernet chips. A matching status and header alone can be
    # self-consistent for the wrong board.
    regular(build, "config/sdkconfig.h")
    verify_board_flags(board, read_flags(build))
    image = regular(build, FLASH[2]).read_bytes()
    elf = digest(regular(build, "open_br_ping.elf"))
    table = regular(build, FLASH[1]).read_bytes()
    check(parse(table), "factory", (8 if board == "s3" else 16) * MB, len(image))
    check_application(image, elf, board)
    return build, image, elf, table


def installed(root, evidence, board):
    build, image, elf, table = artifact(root, board, False)
    check_profile(build, board, "factory")
    log = regular(evidence, board + ".candidate").read_text().splitlines()
    ids = [line for line in log if "board=" in line or "app_elf_sha256=" in line]
    require(ids == [f"board={board} app_elf_sha256={elf}"], f"{board}: wrong installation identity")
    recorded = [line for line in log if re.match(r"^\s*[0-9a-fA-F]{64}\s+", line)]
    expected = []
    for name in FLASH:
        path = regular(build, name)
        expected.append(f"{digest(path)} {path.stat().st_size} {name}")
    require(sorted(recorded) == sorted(expected), f"{board}: installation artifacts changed")
    require(verify_status(regular(evidence, board + ".status"), read_flags(build), elf) == 1,
            f"{board}: expected one installed status")
    for ext in (".pt", ".freshpt"):
        require(regular(evidence, board + ext).read_bytes() == table, f"{board}: partition readback mismatch")
    return image, elf, table


def check_slot(directory, board, image):
    slot = regular(directory, board + ".before.bin").read_bytes()
    saved = regular(directory, board + ".before.sha256").read_text().strip()
    require(len(slot) == 2 * MB and hashlib.sha256(slot).hexdigest() == saved,
            f"{board}: incomplete or corrupt factory backup")
    # Erased padding is not required. A previous, longer app can leave bytes
    # beyond the image's verified length in the factory partition.
    return slot.startswith(image), saved


def compare(root, candidate, evidence, readback=None):
    directory = candidate / "build-fleet-qualification"
    report = json.loads(regular(directory, "report.json").read_text())
    source = report["checkout"]
    require(report["scope"] == SCOPE and source["dirty"] is False and
            re.fullmatch(r"[0-9a-f]{40}", source["commit"]), "expected a clean fleet report")
    require(git(candidate, "rev-parse", "HEAD") == source["commit"] and
            not git(candidate, "status", "--porcelain", "--untracked-files=all"),
            "candidate checkout changed")
    check_p4_stage(candidate)
    hashes = {name + ".log": digest(regular(directory, name + ".log", allow_empty=name in ("sdk", "sdk-final")))
              for name in LOGS}
    require(hashes == report["logs"], "candidate qualification logs changed")
    rows, results, identities, sdks = [], {}, set(), set()
    prior_files = set()
    if readback is not None:
        for board in PROFILES:
            for ext in (".pt", ".freshpt", ".status", ".before.bin", ".before.sha256"):
                info = regular(evidence, board + ext).stat()
                prior_files.add((info.st_dev, info.st_ino))
    for board in PROFILES:
        image, elf, table = installed(root, evidence, board)
        historical, historical_sha = check_slot(evidence, board, image)
        readback_sha = None
        build, new, next_elf, new_table = artifact(candidate, board, True)
        check_btmf_profile(build, board)
        idf = Path(json.loads(regular(build, "project_description.json").read_text())["idf_path"]).resolve()
        sdks.add(idf)
        rows.append(record(candidate, directory, idf, board))
        require(table == new_table, f"{board}: factory layout changed")
        require(image[2:4] == new[2:4] and image[8:24] == new[8:24], f"{board}: incompatible image headers")
        baseline = root / build_directory(board)
        boot = boot_difference(regular(baseline, FLASH[0]).read_bytes(), regular(build, FLASH[0]).read_bytes())
        identities.update((elf, next_elf))
        if readback is not None:
            for ext in (".pt", ".status", ".before.bin", ".before.sha256"):
                info = regular(readback, board + ext).stat()
                key = (info.st_dev, info.st_ino)
                require(key not in prior_files, f"{board}: reused readback input")
                prior_files.add(key)
            require(regular(readback, board + ".pt").read_bytes() == table, f"{board}: changed partition table")
            matched, readback_sha = check_slot(readback, board, image)
            require(matched, f"{board}: backup is not the installed application")
            flags = read_flags(baseline)
            require(verify_status(regular(readback, board + ".status"), flags, elf) == 1,
                    f"{board}: ambiguous readback status")
        results[board] = dict(installed_elf=elf, candidate_elf=next_elf, generated_bootloader=boot,
                              candidate_bytes=len(new), historical_slot_matches_installed=historical,
                              historical_slot_sha256=historical_sha, readback_slot_sha256=readback_sha,
                              readback_checked=readback is not None)
    require(len(identities) == 2 * len(PROFILES), "repeated fleet identity or unchanged application")
    require(len(sdks) == 1, "mixed candidate SDK paths")
    require(rows == report["builds"], "candidate artifacts disagree with qualification")
    return dict(scope="offline factory application comparison only", commit=source["commit"], boards=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("installation", type=Path)
    parser.add_argument("--readback-dir", type=Path, help="require matching current full-slot backups on all four hosts")
    args = parser.parse_args()
    try:
        result = compare(ROOT, args.candidate.resolve(), args.installation.resolve(),
                         args.readback_dir.resolve() if args.readback_dir else None)
    except (OSError, LayoutError, ValueError, TypeError, KeyError, SystemExit, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
