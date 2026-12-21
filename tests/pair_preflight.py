"""Offline two-router identity checks with synthetic console records."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pair_preflight as pair
from qualify import BOARDS, PROFILES, command_logs


def rejected():
    try:
        pair.check(root, "factory", captures, root)
    except ValueError as exc:
        assert "PRIVATE" not in str(exc)
    else:
        raise AssertionError("ambiguous pair accepted")


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for name in ["sdk", "host"] + [f"{p}-{b}" for p in PROFILES for b in BOARDS]:
        (root / (name + ".log")).write_text(name)
    report = dict(checkout=dict(commit="a" * 40, dirty=False), builds=[])
    captures = {}
    for board, char, role in [("s3", "b", "leader"), ("waveshare", "c", "router")]:
        config = root / ("build-" + board) / "sdkconfig"
        config.parent.mkdir()
        config.write_text((pair.ROOT / "boards" / (board + ".defaults")).read_text())
        report["builds"].append(dict(board=board, profile="factory", layout="factory",
                                     app_elf_sha256=char * 64,
                                     sdkconfig_sha256=hashlib.sha256(config.read_bytes()).hexdigest()))
        (root / f"factory-{board}.log").write_text(f"board={board} app_elf_sha256={char * 64}\n")
        captures[board] = root / (board + ".txt")
        captures[board].write_text(f"app_elf_sha256={char * 64}\r\nPRIVATE noise\r\n"
                                   f"host=esp32s3 uart=1 rx=17 tx=18 baud=460800 role={role} "
                                   "channel=20 rcp=PRIVATE radio\r\nNext boot: idle\r\n")
    report["logs"] = command_logs(root)
    path = root / "report.json"
    path.write_text(json.dumps(report))
    result = pair.check(root, "factory", captures, root)
    assert "PRIVATE" not in json.dumps(result)
    assert result["routers"]["s3"]["next_boot"] == {"mode": "idle"}
    wave = captures["waveshare"]
    good = wave.read_text()
    wave.write_text(good.replace("idle", "automatic, OMR=custom RIO=high (requires matching dataset)"))
    assert pair.check(root, "factory", captures, root)["routers"]["waveshare"]["next_boot"]["rio"] == "high"
    for old, new in [("c"*64, "b"*64), ("router", "leader"), ("router", "child"),
                     ("channel=20", "channel=21"), ("rx=17", "rx=10"), ("PRIVATE radio", "unknown"),
                     ("PRIVATE radio", "x"*127), ("Next boot: idle", ""), ("idle", "automatic")]:
        wave.write_text(good.replace(old, new))
        rejected()
    for extra in (good, "Next boot setting updated. Current routing unchanged.", "time host=PRIVATE"):
        wave.write_text(good + extra)
        rejected()
    wave.write_text(good)
    report["checkout"]["dirty"] = True
    path.write_text(json.dumps(report))
    rejected()
    report["checkout"]["dirty"] = False
    report["builds"].append(report["builds"][0])
    path.write_text(json.dumps(report))
    rejected()
    report["builds"].pop()
    path.write_text(json.dumps(report))
    original = (root / "factory-s3.log").read_text()
    (root / "factory-s3.log").write_text(original * 2)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    rejected()
    (root / "factory-s3.log").write_text(original)
    report["logs"] = command_logs(root)
    path.write_text(json.dumps(report))
    config.write_text("PRIVATE")
    rejected()
print("PASS  paired firmware identity, UART, role, channel, next boot and capture privacy")
