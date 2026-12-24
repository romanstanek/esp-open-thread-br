"""One-shot split discovery browser over an already owned pair of binary pipes."""
from io import FileIO
from ipaddress import IPv6Address
import os
import select
import stat
import time

from mdns_wire import require


class Browser:
    """Use the worker's stdout and stdin, exclusively, without a terminal or buffering.

    The caller owns both streams and must close them on success or failure.
    Never retry an ambiguous send. The independent tap supplies delivery evidence.
    """

    def __init__(self, reader, writer, source):
        ip = IPv6Address(source)
        require(ip.is_link_local and not ip.scope_id, "expected unscoped link-local browser")
        require(isinstance(reader, FileIO) and isinstance(writer, FileIO)
                and reader.readable() and writer.writable(), "expected unbuffered binary pipes")
        self.reader, self.writer = reader, writer
        self.rx, self.tx = reader.fileno(), writer.fileno()
        require(self.rx != self.tx and all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (self.rx, self.tx)),
                "expected two browser pipes")
        self.sent = 0
        self.pending = False
        self._expect(f"READY {ip}\n".encode("ascii"), time.monotonic() + 5)

    def _expect(self, message, deadline):
        while message:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and select.select([self.rx], [], [], remaining)[0],
                    "browser acknowledgement timed out")
            chunk = os.read(self.rx, 128)
            require(chunk and message.startswith(chunk), "unexpected browser acknowledgement")
            message = message[len(chunk):]
        require(time.monotonic() <= deadline, "late browser acknowledgement")

    def __call__(self):
        require(not self.pending and self.sent < 9, "browser session exhausted or uncertain")
        require(not self.reader.closed and not self.writer.closed, "closed browser transport")
        self.pending = True
        number = self.sent + 1
        # A single small write fits an atomic pipe write. Reject any queued
        # acknowledgement, unsolicited output or EOF before requesting a probe.
        deadline = time.monotonic() + 2
        readable, writable, _ = select.select([self.rx], [self.tx], [], 2)
        require(not readable and writable and time.monotonic() < deadline, "browser not ready for probe")
        command = f"BROWSE {number}\n".encode("ascii")
        require(os.write(self.tx, command) == len(command), "short browser request")
        self._expect(f"SENT {number}\n".encode("ascii"), deadline)
        self.sent = number
        self.pending = False
