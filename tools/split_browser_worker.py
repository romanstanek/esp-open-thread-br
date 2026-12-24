#!/usr/bin/env python3
"""Send nine ordered, individually requested mDNS queries on an isolated browser host."""
import argparse
from ipaddress import IPv6Address
import sys

import discovery_trial


def serve(interface, source, reader, writer):
    """Use binary stdio. Stop on the first error without retrying a query."""
    source = IPv6Address(source)
    if not source.is_link_local or source.scope_id is not None:
        raise ValueError("expected an unscoped link-local IPv6 source")
    if not interface or "\0" in interface or any(c.isspace() for c in interface):
        raise ValueError("expected a browser interface")

    def emit(line):
        data = (line + "\n").encode("ascii")
        if writer.write(data) != len(data):
            raise OSError("short browser response")
        writer.flush()

    emit(f"READY {source}")
    for seq in range(1, 10):
        command = f"BROWSE {seq}\n".encode("ascii")
        if reader.readline(len(command) + 1) != command:
            raise ValueError("missing or unexpected browse command")
        discovery_trial.browse(interface, source)
        emit(f"SENT {seq}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("interface")
    parser.add_argument("source")
    args = parser.parse_args()
    try:
        serve(args.interface, args.source, sys.stdin.buffer, sys.stdout.buffer)
    except (ValueError, OSError):
        parser.error("invalid browser settings, command or transmission")


if __name__ == "__main__":
    main()
