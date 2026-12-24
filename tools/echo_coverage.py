"""Match local echo histories to a retained image and one uninterrupted boot."""
from hashlib import sha256
from pathlib import Path

from endurance import check_echo_sample, echo_layout
from fleet_endurance import build_directory
from qualify_fleet import regular, require


def check_echo_history(samples, board, elf, builds, btmf):
    """Each unchanged counter slot retains both its sequence and its local tick."""
    if builds is None:
        layout = "echo_history" in samples[0], "echo_times" in samples[0]
    else:
        build = Path(builds).resolve() / build_directory(board, btmf)
        image = regular(build, "open_br_ping.elf").read_bytes()
        require(sha256(image).hexdigest() == elf, f"{board}: health image mismatch")
        layout = echo_layout(image)
    previous = None
    for sample in samples:
        check_echo_sample(sample, previous, layout)
        previous = sample
    return len(samples) if layout[0] else 0
