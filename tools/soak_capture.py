"""Optional read-only queue sampling for an existing single-owner soak console."""

from hashlib import sha256
from subprocess import TimeoutExpired

from echo_queue import decode
from soak_queue import queue_capable


class QueueSampler:
    """Bind a gateway's optional console request to the retained BTMF image."""

    def __init__(self, board, image):
        self.enabled = board in ("mp10", "p4") and queue_capable(image)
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
        if len(counters) != 1 or "echo_queue" in health:
            self.error = "invalid health boundary"
            return health
        try:
            response = read("lab echoqueue", 0.2)
        except (OSError, UnicodeError, TimeoutExpired):
            self.error = "queue read failed"
            return health
        reports = [s for s in response.splitlines() if "echo_queue" in s] if isinstance(response, str) else []
        if len(reports) != 1:
            self.error = "expected one queue report"
            return health
        try:
            decode(reports[0])
        except ValueError:
            self.error = "invalid queue report"
            return health
        index = counters[0]
        line = lines[index]
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        separator = ending or ("\r\n" if "\r\n" in health else "\n")
        lines[index] = body + separator + reports[0] + ending
        return "".join(lines)
