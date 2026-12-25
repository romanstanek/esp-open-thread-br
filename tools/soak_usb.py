"""Optional boot-scoped P4 CDC transmit timing during a mixed replay."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from fleet_endurance import build_directory
from soak_boot import boot_identity
from soak_report import MODES, report, require


FORMAT = b"\0usb_timing boot=%016llx tx_max_us=%lu tx_failures=%lu tx_bytes=%lu\n\0"
UINT = r"(0|[1-9][0-9]{0,9})"


def decode(line, boot):
    match = re.fullmatch(rf"usb_timing boot=([0-9a-f]{{16}}) tx_max_us={UINT} tx_failures={UINT} tx_bytes={UINT}", line)
    require(match and match[1] == boot, "invalid USB timing record or boot")
    values = tuple(map(int, match.groups()[1:]))
    require(max(values) < 2**32, "USB counter out of range")
    return values


class UsbSampler:
    """Read from the existing console owner after health and optional histories."""

    def __init__(self, board, image):
        self.enabled = board == "p4" and b"\0timing\0" in image and FORMAT in image
        self.digest = "app_elf_sha256=" + sha256(image).hexdigest()

    def collect(self, opening, read):
        if not self.enabled:
            return None
        lines = opening.splitlines()
        boots = [line for line in lines if "boot_id" in line]
        require([s for s in lines if "app_elf_sha256=" in s] == [self.digest] and len(boots) == 1
                and re.fullmatch(r"p4_boot_id=[0-9a-f]{16}", boots[0]), "invalid P4 identity")
        reply = read("lab usb timing", 0.2)
        rows = [s for s in reply.splitlines() if "usb_timing" in s] if isinstance(reply, str) else []
        require(len(rows) == 1, "expected one USB timing report")
        decode(rows[0], boots[0].split("=")[1])
        return rows[0]


def timing_history(lines, image, samples):
    sampler = UsbSampler("p4", image)
    require(sampler.enabled, "unsupported USB timing image")
    boot = boot_identity(lines, "p4", samples, required=True)
    brackets = [i for i, line in enumerate(lines) if "app_elf_sha256=" in line]
    require(len(brackets) == samples*2 and all(lines[i] == sampler.digest for i in brackets),
            "incorrect P4 build")
    reports = [i for i, line in enumerate(lines) if "usb_timing" in line]
    require(len(reports) == samples, "incomplete USB timing records")
    increases = []
    for n, index in enumerate(reports):
        left, right = brackets[2*n:2*n+2]
        require(left < index < right, "timing outside status brackets")
        segment = lines[left:index]
        heaps = [i for i, line in enumerate(segment) if line.startswith("heap_internal ")]
        counters = [i for i, line in enumerate(segment) if line.startswith("ot_counters ")]
        require(len(heaps) == len(counters) == 1 and heaps[0] < counters[0], "missing timing boundary")
        tail = [line.split(" ", 1)[0] for line in segment[counters[0]+1:]]
        require(tail in ([], ["echo_queue"], ["frag_timeouts"], ["echo_queue", "frag_timeouts"]),
                "misplaced timing record")
        peak, failures, _ = decode(lines[index], boot)
        fields = [v for v in segment[heaps[0]].split() if v.startswith("usb_tx_failures=")]
        require(fields == [f"usb_tx_failures={failures}"], "inconsistent USB failures")
        if n == 0:
            initial = peak
        else:
            require(peak >= previous and failures >= prior_failures, "USB timing counters decreased")
            if peak > previous:
                increases.append(dict(sample=n, tx_max_us=peak))
        previous, prior_failures = peak, failures
    return dict(samples=samples, initial_max_us=initial, final_max_us=peak, increases=increases)


def analyze(directory, root, mode, **options):
    path = directory / "p4.log"
    raw = path.read_bytes()
    image = (root / build_directory("p4", options.get("btmf", False)) / "open_br_ping.elf").read_bytes()
    result = report(directory, root, mode, **options)
    require(path.read_bytes() == raw, "P4 evidence changed during replay")
    history = timing_history(raw.decode().splitlines(), image, result["samples"])
    return dict(diagnostic_only=True, passed=False, health_issues=result["health_issues"], **history)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--build-root", type=Path, default=Path(__file__).resolve().parents[1])
    for flag in ("progress", "btmf", "diagnose-loss", "diagnose-wired", "closed-loss"):
        parser.add_argument("--" + flag, action="store_true")
    args = vars(parser.parse_args())
    try:
        output = analyze(args.pop("directory"), args.pop("build_root"), args.pop("mode"), **args)
    except (OSError, ValueError, OverflowError, RecursionError):
        parser.error("check the P4 image, health history and mixed replay")
    print(json.dumps(output, indent=2))
