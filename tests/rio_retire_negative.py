"""Replay altered full-size Nexus retirements at the B withdrawal boundary."""
from pathlib import Path
import sys

from rio_retire import check, decode_echo, run


def main(build):
    def reject(lines, mode, reason):
        try:
            check(lines, "A", True, mode)
        except ValueError:
            return
        raise AssertionError(f"accepted {reason}")

    # A stale return in the first millisecond after B stops needs an
    # explicit forwarding rejection, even though no reply reaches the tap.
    lost = run(build, "A", True, 3, "wait1030")
    _, result = check(lost, "A", True, "wait1030")
    rejection, = [line for line in lost if line.startswith("rejected ")]
    assert result["rejected"] == 1
    lost.remove(rejection)
    reject(lost, "wait1030", "missing B rejection")

    # B emits reply 5 and then its zero RIO at the exact same timestamp.
    rows = run(build, "A", True, 68, "wait1040")
    check(rows, "A", True, "wait1040")
    nodes, = [line for line in rows if line.startswith("nodes ")]
    b = nodes.split()[-1]
    frames = [(i, line.split()[1], bytes.fromhex(line.split()[-1]))
              for i, line in enumerate(rows) if line.startswith("tap ") and line.split()[2] == b]
    reply, = [(i, stamp, ip) for i, stamp, ip in frames if ip[40] == 129 and ip[47] == 5]
    i, stamp, ip = reply
    j, = [n for n, time, packet in frames if time == stamp and packet[40] == 134]
    assert i < j
    reordered = rows.copy()
    reordered[i], reordered[j] = rows[j], rows[i]
    reject(reordered, "wait1040", "B reply after its same-timestamp withdrawal")

    malformed = rows.copy()
    prefix, data = rows[j].rsplit(" ", 1)
    malformed[j] = prefix + " " + data[:12] + "11" + data[14:]
    reject(malformed, "wait1040", "withdrawal with UDP next header")

    # Swapping two 16-bit words preserves the checksum and echo identity.
    changed = ip[:48] + ip[50:52] + ip[48:50] + ip[52:]
    assert changed != ip and decode_echo(changed, False)[:2] == (123, 5)
    rows[i] = rows[i].rsplit(" ", 1)[0] + " " + changed.hex()
    reject(rows, "wait1040", "changed reply payload")
    print("PASS  retirement rejects missing B rejection, reversed withdrawal order, UDP header and changed payload")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
