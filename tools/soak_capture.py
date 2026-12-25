"""Optional read-only diagnostics for an existing single-owner soak console."""

from hashlib import sha256
from subprocess import TimeoutExpired

from echo_queue import decode
from frag_timeouts import capable, decode as decode_frag
from soak_queue import queue_capable
from soak_report import MODES


def terminal_poll_ns(mode, *, start_ns, first_complete_ns, previous_start_ns, now_ns, read_budget_ns):
    """Earliest monotonic start for the sole final fleet poll. Recheck after waiting.

    Budget the whole read through the timeline stamp. Use the previous poll's
    start to bound the earliest device read. Replay still checks UTC and uptime.
    """
    second = 1_000_000_000
    times = start_ns, first_complete_ns, previous_start_ns, now_ns, read_budget_ns
    if not isinstance(mode, str) or mode not in MODES or any(type(v) is not int for v in times):
        raise ValueError("expected a known stage and integer monotonic nanoseconds")
    span, interval = MODES[mode]
    terminal = start_ns + span * second
    previous_slot = terminal - interval * second
    if not (start_ns <= first_complete_ns < start_ns + 30 * second
            and first_complete_ns < previous_start_ns < previous_slot + 30 * second
            and now_ns >= max(previous_start_ns, previous_slot) and read_budget_ns > 0):
        raise ValueError("invalid poll timing or read budget")
    begin = max(now_ns, first_complete_ns + (span + 12) * second)
    finish = begin + read_budget_ns
    if finish >= terminal + 30 * second or finish > previous_start_ns + (interval + 30) * second:
        raise ValueError("terminal poll would exceed slot or health interval")
    return begin


class _Sampler:
    """Bind an optional console request to the retained BTMF image."""

    allow_queue = False

    def __init__(self, image, enabled):
        self.enabled = enabled
        self.digest = "app_elf_sha256=" + sha256(image).hexdigest()
        self.error = None

    def poll(self, opening, read):
        """Call after the owner's opening identity checks, before closing status."""
        if [s for s in opening.splitlines() if s.startswith("app_elf_sha256=")] != [self.digest]:
            raise ValueError("opening status does not identify the selected image")
        health = read("lab health", 0.4)
        return self.collect(health, read)

    def collect(self, health, read):
        """Enrich a verified board's health text. Check error after every call."""
        self.error = None
        if not self.enabled:
            return health
        lines = health.splitlines(keepends=True)
        counters = [i for i, line in enumerate(lines) if line.split(None, 1)[:1] == ["ot_counters"]]
        if len(counters) != 1 or self.marker in health:
            self.error = "invalid health boundary"
            return health
        index = counters[0]
        if "echo_queue" in health:
            index += 1
            if not self.allow_queue or [i for i, line in enumerate(lines) if "echo_queue" in line] != [index]:
                self.error = "invalid health boundary"
                return health
            try:
                decode(lines[index])
            except ValueError:
                self.error = "invalid queue report"
                return health
        try:
            response = read(self.command, 0.2)
        except (OSError, UnicodeError, TimeoutExpired):
            self.error = f"{self.label} read failed"
            return health
        reports = [s for s in response.splitlines() if self.marker in s] if isinstance(response, str) else []
        if len(reports) != 1:
            self.error = f"expected one {self.label} report"
            return health
        try:
            self.validate(reports[0])
        except ValueError:
            self.error = f"invalid {self.label} report"
            return health
        line = lines[index]
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        separator = ending or ("\r\n" if "\r\n" in health else "\n")
        lines[index] = body + separator + reports[0] + ending
        return "".join(lines)


class QueueSampler(_Sampler):
    """Read gateway output history before any fragment timeout sampling."""

    command = "lab echoqueue"
    marker = "echo_queue"
    label = "queue"
    validate = staticmethod(decode)

    def __init__(self, board, image):
        super().__init__(image, board in ("mp10", "p4") and queue_capable(image))


class FragmentSampler(_Sampler):
    """Use poll alone or collect on the health returned by QueueSampler.poll."""

    command = "lab fragtimeouts"
    marker = "frag_timeouts"
    label = "fragment timeout"
    validate = staticmethod(decode_frag)

    def __init__(self, board, image):
        super().__init__(image, board in ("mp10", "p4", "s3", "waveshare") and capable(image))
        self.allow_queue = board in ("mp10", "p4") and queue_capable(image)
