"""Validate a bracketed OpenThread UDP receiver capture without logging its contents."""
from ipaddress import IPv6Address
import re

from endurance import BOOT_FAULT


_RECEIPT = re.compile(
    r"(?:> |open-br> )?([1-9][0-9]{0,3}) bytes from ([0-9A-Fa-f:]+) ([1-9][0-9]{0,4}) (OBR1-[ -~]+)"
)
_ADDRESS = re.compile(r"[0-9a-f]{16}")
_ECHO = re.compile(r"(?:> |open-br> )?(?:ot )?extaddr")


def verify_receipts(lines, expected):
    """Return the receiver EUI-64 after each expected datagram appears exactly once."""
    pending = set()
    for src, port, data in expected:
        # The pinned UDP CLI prints at most 1499 bytes through a NUL-terminated buffer.
        if (not isinstance(src, IPv6Address) or src.scope_id is not None
                or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(data, bytes) or len(data) > 1499
                or not re.fullmatch(rb"OBR1-[ -~]+", data) or data.count(b"OBR1-") != 1
                or (src, port, data) in pending):
            raise ValueError("invalid expected UDP receipt")
        pending.add((src, port, data))

    identities = []
    echoed = None
    awaiting = None
    for raw in lines:
        if not isinstance(raw, str):
            raise ValueError("invalid receiver log")
        line = raw.removesuffix("\n").removesuffix("\r")
        if "\n" in line or "\r" in line:
            raise ValueError("invalid receiver log line")
        # A reboot can preserve the receiver identity while resetting its
        # socket and poll counter, even inside a counters mac response.
        if BOOT_FAULT.match(line.lstrip().removeprefix("> ").lstrip()):
            raise ValueError("receiver boot, panic or UART fault")
        if awaiting == "Done":
            if line != "Done":
                raise ValueError("incomplete receiver identity")
            awaiting = None
        elif _ADDRESS.fullmatch(line):
            # Bare identity pairs are supported for captures without echoes.
            # Never substitute an unrelated hex row for one command's result.
            if echoed is None:
                echoed = awaiting == "address"
            elif echoed != (awaiting == "address"):
                raise ValueError("inconsistent receiver identity commands")
            if len(identities) == 2 or (identities and line != identities[0]):
                raise ValueError("unexpected receiver identity")
            identities.append(line)
            awaiting = "Done"
        elif awaiting == "address":
            raise ValueError("missing receiver identity")
        elif _ECHO.fullmatch(line.strip()):
            awaiting = "address"
        elif "OBR1-" in line or " bytes from " in line:
            match = _RECEIPT.fullmatch(line)
            if len(identities) != 1 or not match:
                raise ValueError("unbracketed or malformed UDP receipt")
            size, address, port, payload = match.groups()
            try:
                src = IPv6Address(address)
            except ValueError:
                raise ValueError("invalid UDP source") from None
            data = payload.encode("ascii")
            key = (src, int(port), data)
            if int(size) != len(data) or key not in pending:
                raise ValueError("unexpected or duplicate UDP receipt")
            pending.remove(key)

    if awaiting or len(identities) != 2 or pending:
        raise ValueError("incomplete receiver evidence")
    return identities[0]
