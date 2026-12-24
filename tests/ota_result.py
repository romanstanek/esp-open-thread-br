"""Replay SDK boot selection and firmware status using fixture or retained images."""
import hashlib
from ipaddress import IPv6Network
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from ota_fixture import fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ota_layout import build, LAYOUTS, MB
from ota_result import review, saved_profile, SECTOR, OUTCOMES, unique, UnchangedFailure, transition
from fleet_endurance import HOST_LINKS
from handoff_topology import parse_status
from ota_preflight import qualified


def descriptor(image):
    return image[48:80] + image[176:208]


def replay(binary, args, data):
    lines = subprocess.check_output([binary, *args], input=data, env=dict(
        os.environ, OPENBR_METADATA_FIXTURE="1", OPENBR_TRIAL_DESCRIPTOR="1")).splitlines()
    status_line, = [line for line in lines if line.startswith(b"ota_slot=")]
    sectors = {}
    for line in lines:
        label, _, raw = line.partition(b" ")
        if label in (b"before", b"pre_reset", b"after", b"resumed"):
            assert label not in sectors
            sectors[label] = bytes.fromhex(raw.decode())
    return status_line + b"\n", sectors


def retained(root, board, profile):
    commit = subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
    reports = [json.loads(path.read_bytes(), object_pairs_hook=unique)
               for path in root.glob("build-qualification-ota-*/report.json")]
    report, = [r for r in reports if r["checkout"]["commit"] == commit and
               any(row["board"] == board and row["profile"] == profile for row in r["builds"])]
    row = qualified(report, board, profile)
    directory = root / ("build-p4-" + profile if board == "p4" else "build-ota-mp10")

    def artifact(name):
        raw = (directory / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["flash_files"][name]:
            raise ValueError(f"Changed {board}/{profile} artifact: {name}")
        return raw

    artifact("bootloader/bootloader.bin")
    return report, artifact("open_br_ping.bin"), artifact("partition_table/partition-table.bin")


def status(slot, tag, trial, fallback):
    return (f"ota_slot=ota_{slot} version=host ota_state=valid trial={trial} "
            f"fallback={fallback} deadline_s=-1 elf={tag*64}\n").encode()


def trial(directory, binary, board, profile, prior, first, event, outcome, pair):
    candidate = 1 - prior
    slots = [None, None]
    for index, (name, slot) in enumerate((("baseline", prior), ("candidate", candidate))):
        if pair:
            report, app, table = pair[index]
        else:
            table = build(LAYOUTS["ota"])
            report, app = fixture("ab"[index], board, profile)
            files = report["builds"][0]["flash_files"]
            files["partition_table/partition-table.bin"] = hashlib.sha256(table).hexdigest()
        slots[slot] = descriptor(app)
        (directory / (name + ".json")).write_text(json.dumps(report))
        (directory / (name + ".bin")).write_bytes(app)
        (directory / f"ota_{slot}.bin").write_bytes(app.ljust(2 * MB, b"\xff"))
    (directory / "partition-table.bin").write_bytes(table)

    checkpoint, flash = replay(binary, [str(prior), event, str(first)], slots[candidate])
    before, after = flash[b"before"], flash[b"after"]
    # Boot each metadata snapshot in a new process. A pending trial may
    # change sectors on reset. A confirmed baseline must remain unchanged.
    for stage, sectors, expected in (("before", before, before), ("after", flash[b"pre_reset"], after)):
        line, resumed = replay(binary, ["--resume"], b"".join(slots) + sectors)
        assert resumed[b"resumed"] == expected
        (directory / (stage + ".log")).write_bytes(line)
        (directory / (stage + ".otadata")).write_bytes(expected)
    ok = outcome == "confirmed"
    if ok or event == "persisted-error":
        (directory / "confirmed.log").write_bytes(checkpoint)
    selected = candidate if ok else prior
    for label in OUTCOMES:
        if label == outcome or (pair and outcome is not None):
            continue
        try:
            review(directory, board, profile, label)
        except ValueError:
            continue
        raise AssertionError(f"{event} falsely accepted as {label}")
    if outcome is None:
        return
    result = review(directory, board, profile, outcome)
    assert result["running_slot"] == selected and result["baseline_slot"] == prior
    assert not result["saved_profile_checked"]
    if event in ("reject", "interrupted"):
        for snapshot in (after, after[:-1], after[SECTOR:] + after[:SECTOR]):
            try:
                transition(after, snapshot, prior, outcome)
            except ValueError as exc:
                assert isinstance(exc, UnchangedFailure) == (snapshot == after)
            else:
                raise AssertionError("unproven repeat accepted")
    if prior or first or event not in ("confirm", "reject", "interrupted"):
        return

    profile_checks(directory, board, profile, outcome, slots, pair, before, after)


def profile_checks(directory, board, profile, outcome, slots, pair, before, after):
    """Exercise preservation once per representative outcome, with slot zero as baseline."""
    prior, candidate = 0, 1
    ok = outcome == "confirmed"
    selected = candidate if ok else prior
    dataset = b"".join(bytes([tag, len(data)]) + data for tag, data in (
        (0, b"\x00\x00\x14"), (1, bytes(2)), (2, bytes(8)), (3, b"OpenBR-Lab"),
        (5, bytes(16)), (7, bytes(8)), (14, bytes(8))))
    saved = bytes([1, 1, 255, 2, 253]) + bytes(7) + hashlib.sha256(dataset).digest()
    for stage in ("before", "after"):
        (directory / (stage + ".tlv")).write_bytes(dataset)
        (directory / (stage + ".profile")).write_bytes(saved)
    assert review(directory, board, profile, outcome, preserve=True)["saved_profile_checked"]

    def expect_failure(*, live=False):
        try:
            review(directory, board, profile, outcome, preserve=True, live=live)
        except ValueError:
            return
        raise AssertionError("inconsistent trial accepted")

    def reject(name, data, *, live=False):
        path = directory / name
        old = path.read_bytes() if path.exists() else None
        path.write_bytes(data)
        try:
            expect_failure(live=live)
        finally:
            if old is None:
                path.unlink()
            else:
                path.write_bytes(old)

    if not pair:
        reject("after.otadata", before)
        reject("after.otadata", after[:-1])
        reject("after.otadata", after[SECTOR:] + after[:SECTOR])
        for index in (100, SECTOR + 24, SECTOR + 28):
            damaged = bytearray(after)
            damaged[index] ^= 1
            reject("after.otadata", damaged)
        reject("before.otadata", after)
        reject("before.log", status(0, "a", "none", 1))
        reject("after.log", (directory / "after.log").read_bytes().replace(b"host", b"wrong-version"))
        reject("after.log", status(selected, "b" if ok else "a", "valid", 1))
        reject("after.log", (directory / "after.log").read_bytes() * 2)
        reject("confirmed.log", status(candidate, "b", "none", 1))
        reject("ota_1.bin", (directory / "ota_0.bin").read_bytes())
        reject("ota_0.bin", (directory / "baseline.bin").read_bytes())
        reject("partition-table.bin", build(LAYOUTS["factory"]))
        reject("after.tlv", dataset[:-1] + b"x")
        reject("after.profile", saved[:3] + b"\x01" + saved[4:])
        reject("before.profile", saved[:12] + bytes(32))
    for bad in (b"\x00\x00\x00", b"\x00\x00\x1b", b"\x01\x00\x14"):
        invalid = dataset[:2] + bad + dataset[5:]
        try:
            saved_profile(invalid, saved[:12] + hashlib.sha256(invalid).digest())
        except ValueError:
            continue
        raise AssertionError("invalid lab channel")

    for stage, slot, boot in (("before", prior, "1"), ("after", selected, "2")):
        path = directory / (stage + ".log")
        phase = ("not_started" if stage == "before" else
                 "armed started_ms=10 finished_ms=20 role_waits=1 link_waits=0 role_retries=0 link_retries=0")
        path.write_bytes(path.read_bytes() + (
            f"boot_restore={phase}\napp_elf_sha256={slots[slot][32:].hex()}\n"
            f"{HOST_LINKS[board]} role=router channel=20 rcp=test\n"
            "thread_router rloc16=0400 partition=12\n"
            f"{'p4' if board == 'p4' else 'uart'}_boot_id={boot * 16}\n"
            "routes ready ethernet=fd11::/64 thread=fd22::/64\nRoute update failures=0\n"
            "lab enabled=1 requests=0 replies=0 denied=0\n"
            "Next boot: automatic, OMR=custom RIO=auto (requires matching dataset)\n"
            "boot_check=match\n").encode())
    if pair:
        observed = (pair[0][1], pair[int(ok)][1])
        if any(b"boot_check=match\0" not in image for image in observed):
            # A plausible transcript cannot supply a feature missing from the image.
            expect_failure(live=True)
            return
    result = review(directory, board, profile, outcome, live=True)
    assert result["saved_profile_checked"] and result["live_profile_checked"]
    if pair:
        return
    log = (directory / "after.log").read_bytes()
    for old, new in ((b"armed", b"unarmed"), (b"finished_ms=20", b"finished_ms=5"),
                     (b"channel=20", b"channel=21"), (b"rcp=test", b"rcp=other"),
                     (b"boot_check=match", b"boot_check=unverified"), (b"RIO=auto", b"RIO=low"),
                     (b"OMR=custom", b"OMR=auto"), (b"boot_id=" + b"2"*16, b"boot_id=" + b"1"*16),
                     (b"routes ready", b"lab auto\nroutes ready"), (b"role=router", b"role=child"),
                     (b"failures=0", b"failures=1"), (b"app_elf_sha256=", b"app_elf_sha256=f"),
                     (b"baud=460800", b"baud=115200")):
        assert old in log
        reject("after.log", log.replace(old, new), live=True)
    reject("before.log", (directory / "before.log").read_bytes().replace(b"boot_check=match", b""), live=True)

    # A saved custom GUA may be the favored OMR, but only for OTA replay.
    prefix = b"2001:db8:22::/64"
    packed = IPv6Network(prefix.decode()).network_address.packed[:8]
    custom = saved[:4] + packed + saved[12:]
    for stage in ("before", "after"):
        (directory / (stage + ".profile")).write_bytes(custom)
        path = directory / (stage + ".log")
        path.write_bytes(path.read_bytes().replace(b"fd22::/64", prefix))
    assert review(directory, board, profile, outcome, live=True)["live_profile_checked"]
    global_log = (directory / "after.log").read_bytes()
    try:
        parse_status(global_log.decode())
    except ValueError:
        pass
    else:
        raise AssertionError("handoff accepted a global OMR")
    for invalid in (b"2001:db8:23::/64", b"2001:db8:22::/63", b"fe80::/64", b"ff02::/64"):
        reject("after.log", global_log.replace(prefix, invalid), live=True)
    reject("after.log", global_log.replace(b"fd11::/64", b"2001:db8:11::/64"), live=True)
    for stage in ("before", "after"):
        (directory / (stage + ".profile")).write_bytes(custom[:1] + b"\x00" + custom[2:])
        path = directory / (stage + ".log")
        path.write_bytes(path.read_bytes().replace(b"OMR=custom", b"OMR=auto"))
    expect_failure(live=True)
    (directory / "after.tlv").unlink()
    os.link(directory / "before.tlv", directory / "after.tlv")
    expect_failure()


if __name__ == "__main__":
    binary, variant, *roots = sys.argv[1:]
    board = ("mp10" if roots else "s3") if variant == "uart" else "p4"
    profile = "ota-recovery" if variant == "recovery" else "ota"
    events = {"confirm": "confirmed",
              **dict.fromkeys(("reject", "spinel-restore", "boot-failed", "restore-task",
                               "radio-not-ready", "radio-timeout", "boot-erase"), "rejected"),
              **dict.fromkeys(("timeout", "interrupted", "late-checkpoint", "erase", "reject-erase"), "aborted")}
    if variant != "uart":
        events["usb-late-fault"] = "rejected"
    if variant == "recovery":
        events["usb-reopen"] = "rejected"
    pairs = [None]
    if roots:
        left, right = [retained(Path(root), board, profile) for root in roots]
        pairs = [(left, right), (right, left)]
    else:
        events.update(dict.fromkeys(("write", "reject-write", "boot-write", "lost-write", "persisted-error")))
    for pair in pairs:
        for prior in (0, 1):
            for first in (0, 1):
                for event, expected in events.items():
                    with tempfile.TemporaryDirectory() as work:
                        trial(Path(work), binary, board, profile, prior, first, event, expected, pair)
    source = "retained" if roots else "synthetic"
    print(f"PASS  {variant} SDK fresh boots, {source} images, {4 * len(pairs) * len(events)} outcomes")
