"""Compare CLI mesh timeouts with bounded local receive histories. Offline only."""
import argparse
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path

from endurance import ECHO, ECHO_DEPTH, interval_delta, snapshots
from fleet_endurance import build_directory
from restore_trial import P4_BOOT_FORMAT, UART_BOOT_FORMAT
from soak_boot import boot_identity
from soak_probes import mesh_echo
from soak_report import MODES, report, require

DIRECTIONS = {"m": ("mp10", "p4"), "p": ("p4", "mp10")}


def sequences(raw, rounds, missed):
    """Infer a lost sequence only when successful replies bracket the gap."""
    previous = dict.fromkeys(DIRECTIONS)
    pending = {key: {} for key in DIRECTIONS}
    confirmed = {}
    with TextIOWrapper(BytesIO(raw), encoding="ascii") as stream:
        for i in range(rounds):
            for key in DIRECTIONS:
                lost = (i, key) in missed
                _, seq, _ = mesh_echo(stream, previous[key], lost=lost)
                previous[key] = seq
                if lost:
                    if seq is not None:
                        pending[key][i, key] = seq
                else:
                    confirmed.update(pending[key])
                    pending[key].clear()
    return confirmed


def observations(rows, key, index, seq, max_gap):
    if seq is None:
        return "unanchored"
    if "echo_history" not in rows[index]:
        return "unavailable"
    counter = "echo32_req" if key == "req_seq" else "echo32_reply"
    hits = []
    for offset in (0, 1):
        i = index + offset
        if i + 1 == len(rows):
            return "current_pending" if hits else "pending"
        before, after = rows[i:i+2]
        changes = interval_delta(before, after, max_gap, "echo", ECHO)
        if changes is None or "echo_history" not in after:
            return "discontinuous"
        n = changes[counter]
        if n > ECHO_DEPTH:
            return "overwritten"
        old, new = before["echo_history"][key], after["echo_history"][key]
        retained = len(new) - n
        require(retained >= 0 and (not retained or old[-retained:] == new[:retained]),
                "inconsistent retained echo history")
        hits.extend([offset] * new[retained:].count(seq))
        if len(hits) > 1:
            return "ambiguous"
    return ("following" if hits[0] else "current") if hits else "not_observed"


def analyze(directory, root, mode, *, btmf=False):
    paths = {name: directory / (name + ".log") for name in ("mp10", "p4")}
    logs = {name: path.read_bytes() for name, path in paths.items()}
    mesh = directory / "mesh.txt"
    raw = mesh.read_bytes()
    result = report(directory, root, mode, progress=True, btmf=btmf, diagnose_loss=True)
    require(not result["health_issues"] and mesh.read_bytes().startswith(raw), "inconsistent capture")
    probes = result["probes"]
    rows, boot, available = {}, {}, {}
    for name, path in paths.items():
        require(path.read_bytes() == logs[name], "sample changed during replay")
        lines = logs[name].decode().splitlines()
        image = (root / build_directory(name, btmf) / "open_br_ping.elf").read_bytes()
        digest = sha256(image).hexdigest()
        require({s for s in lines if s.startswith("app_elf_sha256=")} == {"app_elf_sha256=" + digest},
                "image changed during replay")
        rows[name] = list(snapshots(lines))
        require(len(rows[name]) == result["samples"], "incomplete health records")
        boot[name] = boot_identity(lines, name, result["samples"]) is not None
        available[name] = all("echo_history" in row for row in rows[name])
        marker = P4_BOOT_FORMAT if name == "p4" else UART_BOOT_FORMAT
        require(boot[name] == (marker in image), "boot ID disagrees with image")
        if available[name]:
            require(b"req_seq\0" in image and b"reply_seq\0" in image, "history disagrees with image")
    losses = [(event["round"], event["direction"]) for event in probes.get("mesh_losses", [])]
    anchored = sequences(raw, probes["rounds"], set(losses))
    events = []
    interval = MODES[mode][1]
    for i, key in losses:
        sender, receiver = DIRECTIONS[key]
        index = i // (interval // 30)
        seq = anchored.get((i, key))
        def match(board, field):
            if available[board] and not boot[board]:
                return "boot_unconfirmed"
            return observations(rows[board], field, index, seq, interval + 30)
        events.append(dict(round=i, direction=f"{sender}_to_{receiver}", sequence_inferred=seq is not None,
                           sample_bounds=[index, index+1], request=match(receiver, "req_seq"),
                           reply=match(sender, "reply_seq")))
    return dict(diagnostic_only=True, rounds=probes["rounds"], history_available=available,
                boot_id_observed=boot, timeouts=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--btmf", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        summary = analyze(args.directory, args.build_root, args.mode, btmf=args.btmf)
    except (OSError, ValueError, KeyError, OverflowError, RecursionError):
        parser.error("check the completed sample intervals and build evidence")
    print(json.dumps(summary, indent=2))
