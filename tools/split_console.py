"""Frame split discovery replies on four already owned, synchronized consoles."""
from pathlib import Path
import re
import time

from mdns_wire import require
from split_registration import CLIENT, SERVER
from split_thread import SERVICE, PUBLISHERS, address
from split_trial import GATEWAYS, OBSERVERS, GROUP_STATUS

PROMPT = b"open-br> "
REMOVE = "ot srp client host remove 1"


class Consoles:
    """Single caller only. Never open, reset, drain or retry a serial port."""

    def __init__(self, ports, servers, directory, *, owns_lamp, clock=time):
        self.ports = dict(ports)
        require(set(ports) == set(GATEWAYS + OBSERVERS) and len({id(p) for p in ports.values()}) == 4,
                "need four distinct open consoles")
        servers = tuple(address(str(ip)) for ip in servers)
        require(len(servers) == len(set(servers)) == 2, "need two distinct discovery servers")
        self.queries = {f"ot dns {op} {SERVICE} {ip} 53" for ip in servers
                        for op in ("browse", *(f"servicehost {name}" for name in PUBLISHERS))}
        self.owns_lamp = owns_lamp
        self.clock = clock
        self.removal_sent = False
        self.pending = set()
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700)

    def __call__(self, board, command):
        require(board in self.ports and board not in self.pending, "unknown or unsynchronized console")
        allowed = (SERVER + ("lab srp mdns on", "lab srp mdns off") if board in GATEWAYS else CLIENT)
        require(command in allowed or command in (GROUP_STATUS, "lab status")
                or (board in OBSERVERS and command in self.queries)
                or (board == "waveshare" and command == REMOVE), "unexpected split command")
        port = self.ports[board]
        require(port.is_open and port.timeout == 0 and port.write_timeout is not None
                and 0 <= port.write_timeout <= 1, "require nonblocking reads and bounded writes")
        if command == REMOVE:
            require(not self.removal_sent and self.owns_lamp() is True, "unowned or repeated lamp removal")
            self.removal_sent = True
        require(not port.in_waiting, "unread console output before command")
        line = command.encode("ascii")
        # Leave this board unavailable on ambiguous completion. Other
        # gateways can still complete their own cleanup exchanges.
        self.pending.add(board)
        deadline = self.clock.monotonic_ns() + (15 if command in self.queries else 3) * 10**9
        with (self.directory / (board + ".log")).open("ab") as log:
            require(port.write(line + b"\r") == len(line) + 1, "short console write")
            raw = bytearray()
            while not raw.endswith(b"\n" + PROMPT):
                require(self.clock.monotonic_ns() < deadline, "console reply timed out")
                chunk = port.read(4096)
                if not chunk:
                    self.clock.sleep(.005)
                    continue
                log.write(chunk)
                raw.extend(chunk)
                require(len(raw) <= 65536, "oversized console reply")
            require(self.clock.monotonic_ns() <= deadline, "late console reply")
        body = re.sub(rb"\r{1,2}\n", b"\n", raw[:-len(PROMPT)])
        require(PROMPT not in body and b"\r" not in body and b"\x00" not in body, "ambiguous reply")
        echo, _, reply = body.partition(b"\n")
        require(echo == line, "wrong console echo")
        # A command error with a complete prompt still leaves a usable
        # console for the session owner's mDNS cleanup.
        self.pending.remove(board)
        rows = reply.decode("ascii").strip().splitlines()
        if command.startswith("ot "):
            require(rows and rows[-1] == "Done" and rows.count("Done") == 1, "missing OT completion")
        else:
            require(rows and not any(s.startswith(("Command returned", "Unrecognized command", "Internal error:", "Error"))
                                     for s in rows), "lab command failed")
        return "\n".join(rows)
