"""Replay mixed traffic with per-poll host boot evidence. No device access."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from fleet_endurance import PROFILES, build_directory
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_report import MODES, diagnostic, report, require, transition


def field(board):
    require(board in PROFILES, "unknown board")
    return "p4_boot_id" if board == "p4" else "uart_boot_id"


def boot_identity(lines, board, samples, *, required=False):
    """The mixed replay checks topology. Bind one ID to each of its status polls."""
    pattern = re.compile(field(board) + r"=([0-9a-f]{16})")
    polls = tagged = 0
    identity = None
    for i, line in enumerate(lines):
        if line.startswith("app_elf_sha256="):
            polls += 1
        if "boot_id" not in line:
            continue
        match = pattern.fullmatch(line)
        require(match and polls == tagged + 1 and i and lines[i-1].startswith("thread_router "),
                f"{board}: malformed or misplaced boot ID")
        require(identity in (None, match[1]), f"{board}: changed boot ID")
        identity = match[1]
        tagged += 1
    require(polls == 2 * samples > 0 and (tagged == polls or (not required and not tagged)),
            f"{board}: incomplete boot ID coverage")
    return identity


def inspect(directory, root, mode, *, followup=None, progress=False, btmf=False):
    require(not followup or mode == "soak", "only a soak can precede endurance")
    stages = {mode: directory}
    if followup:
        stages["endurance"] = followup
    paths = {(stage, board): folder / (board + ".log")
             for stage, folder in stages.items() for board in PROFILES}
    # Guard against appends between the traffic replay and the identity check.
    hashes = {key: sha256(path.read_bytes()).digest() for key, path in paths.items()}
    if followup:
        result = transition(directory, followup, root, btmf=btmf, progress=progress)
    else:
        result = report(directory, root, mode, btmf=btmf, progress=progress)
    coverage = {}
    for board in PROFILES:
        image = (root / build_directory(board, btmf) / "open_br_ping.elf").read_bytes()
        expected = "app_elf_sha256=" + sha256(image).hexdigest()
        capable = (P4_BOOT_FORMAT if board == "p4" else UART_BOOT_FORMAT) in image
        ids = []
        for stage in stages:
            data = paths[stage, board].read_bytes()
            require(sha256(data).digest() == hashes[stage, board], "log changed during boot replay")
            lines = data.decode().splitlines()
            require({s for s in lines if s.startswith("app_elf_sha256=")} == {expected},
                    f"{board}: firmware changed during replay")
            count = (result[stage] if followup else result)["samples"]
            identity = boot_identity(lines, board, count, required=capable)
            require(capable == (identity is not None), f"{board}: boot ID disagrees with image")
            ids.append(identity)
        require(len(set(ids)) == 1, f"{board}: boot ID changed at handoff")
        coverage[board] = capable
    result["boot_id_coverage"] = coverage
    if not all(coverage.values()):
        result.update(passed=False, diagnostic_only=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--followed-by", type=Path, metavar="ENDURANCE_DIR")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--progress", action="store_true", help="diagnostic only, never passes")
    args = parser.parse_args()

    def replay():
        return inspect(args.directory, args.build_root, args.mode, followup=args.followed_by,
                       progress=args.progress, btmf=args.btmf)

    try:
        result = diagnostic(args.followed_by or args.directory, replay) if args.progress else replay()
    except (OSError, UnicodeError, OverflowError):
        parser.error("unreadable boot evidence")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    sys.exit(int(not result["passed"]))
