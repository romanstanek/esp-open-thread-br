"""Match local echo histories and MAC diagnostics to a retained image."""
from hashlib import sha256
from pathlib import Path

from endurance import (MAC_EXTRA, check_echo_outcomes, check_echo_sample, check_mac_sample,
                       check_router_events, echo_layout, echo_outcome_layout)
from fleet_endurance import build_directory, extended_mac, router_history
from qualify_fleet import regular, require


def mac_errors(report):
    """Only report observed changes over a single continuous segment."""
    if len(report["segments"]) != 1:
        return None
    return receive_errors(report["segments"][0]["mac_delta"])


def receive_errors(delta):
    """Distinguish zero observed errors from missing interval coverage."""
    if not delta or not all(key in delta for key in MAC_EXTRA):
        return None
    return {key: delta[key] for key in MAC_EXTRA}


def check_echo_history(samples, board, elf, builds, btmf):
    """Each unchanged counter slot retains both its sequence and its local tick."""
    if builds is None:
        layout = "echo_history" in samples[0], "echo_times" in samples[0]
        extra = None
        routers = outcomes = None
    else:
        build = Path(builds).resolve() / build_directory(board, btmf)
        image = regular(build, "open_br_ping.elf").read_bytes()
        require(sha256(image).hexdigest() == elf, f"{board}: health image mismatch")
        layout = echo_layout(image)
        extra = extended_mac(image)
        routers = router_history(image)
        outcomes = echo_outcome_layout(image)
    previous = None
    for sample in samples:
        check_mac_sample(sample, extra)
        check_echo_sample(sample, previous, layout)
        check_router_events(sample, previous, routers)
        check_echo_outcomes(sample, previous, outcomes)
        previous = sample
    return len(samples) if layout[0] else 0
