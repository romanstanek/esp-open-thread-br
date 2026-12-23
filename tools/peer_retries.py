"""Check a single-probe handoff against sibling .peer and .ping captures.

The collector timestamps the peer command just after the survivor poll.
An asynchronous failure after Done belongs to the interval ending at the
next counter read. Report observed MAC destinations, never infer ownership
or ICMP sequence numbers from the timestamps.
"""
import argparse
from decimal import Decimal
from ipaddress import IPv6Address
from pathlib import Path
import re

import handoff


SKEW = Decimal("0.010")
HEADER = re.compile(rf"({handoff.TIME}) ot counters mac")
NOTE = r"I\(\d+\) OPENTHREAD:\[N\] MeshForwarder-: +"
FAILURE = re.compile(
    r"(?:open-br> )?" + NOTE + r"Failed to send IPv6 ICMP6 msg, len:(\d+), "
    r"chksum:[\da-fA-F]+, ecn:\w+, to:(0x[\da-fA-F]{4}), sec:yes, error:NoAck, prio:\w+\n"
    + NOTE + r"src:\[([\da-fA-F:]+)\]\n" + NOTE + r"dst:\[([\da-fA-F:]+)\]"
)


def observations(lines):
    """Yield timestamp, direct expiry count and intervening output since previous poll."""
    stamp = counter = None
    tail = []
    for line in lines:
        line = line.strip()
        header = HEADER.fullmatch(line)
        if header:
            now = Decimal(header[1])
            if stamp is not None and (now <= stamp or counter is not None):
                raise ValueError("unordered or incomplete peer poll")
            stamp, counter = now, {}
        elif counter is not None:
            if line == "Done":
                if "TxDirectMaxRetryExpiry" not in counter:
                    raise ValueError("missing direct retry expiry counter")
                yield stamp, counter["TxDirectMaxRetryExpiry"], "\n".join(tail)
                counter, tail = None, []
            else:
                field = re.fullmatch(r"(\w+): ([0-9]{1,10})", line)
                if not field or field[1] in counter or int(field[2]) > 0xffffffff:
                    raise ValueError("invalid or repeated MAC field")
                counter[field[1]] = int(field[2])
        elif line and line != "open-br>":
            tail.append(line)


def correlate(log, peer, ping):
    metrics = handoff.analyze(log)
    count = metrics["requests_before_reply_sample"]
    if not count or metrics["denied"]:
        raise ValueError("need unanswered requests and no denials")
    start = next(Decimal(line.split()[1]) for line in log if line.strip().startswith("reset "))
    end = start + metrics["reset_to_reply_s"]
    rows = [row for line in log if (row := handoff.SAMPLE.fullmatch(line.strip())) and Decimal(row[1]) <= end]
    # Include the last quiet sample and the first successful reply.
    window = rows[-count - 2:]
    if (len(window) != count + 2 or Decimal(window[0][1]) <= start
            or window[0][5] != rows[0][5]):
        raise ValueError("missing quiet post-reset baseline")
    header = re.fullmatch(r"PING6\(([0-9]+)=40\+8\+([0-9]+) bytes\) (\S+) --> (\S+)", ping.strip())
    if not header or int(header[1]) != 48 + int(header[2]):
        raise ValueError("invalid ping header")
    expected = (int(header[1]), IPv6Address(header[4]), IPv6Address(header[3]))
    polls = observations(peer)
    baseline = int(rows[0][5])
    hop = previous = None
    for i, row in enumerate(window):
        when = Decimal(row[1])
        if int(row[5]) != baseline + i:
            raise ValueError("need one new request per poll")
        for stamp, expiry, tail in polls:
            if i or stamp >= when:
                break
        else:
            raise ValueError("incomplete peer trace")
        if not 0 <= stamp - when <= SKEW:
            raise ValueError("unpaired peer and survivor polls")
        if i:
            missed = i <= count
            if expiry - previous != int(missed):
                raise ValueError("retry delta disagrees with request window")
            if missed:
                event = FAILURE.fullmatch(tail)
                if not event or (int(event[1]), IPv6Address(event[3]), IPv6Address(event[4])) != expected:
                    raise ValueError("expected one matching return-path ICMP6 NoAck")
                if hop and hop != event[2].lower():
                    raise ValueError("mixed next hops")
                hop = event[2].lower()
            elif tail:
                raise ValueError("unexpected peer output at first reply")
        previous = expiry
    return dict(direction=metrics["direction"], requests_before_reply_sample=count,
                direct_retry_expiries=count, matching_icmp6_noacks=count, next_hop=hop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    for i, path in enumerate(parser.parse_args().logs, 1):
        try:
            with path.with_suffix(".peer").open() as peer, path.with_suffix(".ping").open() as ping:
                result = correlate(path.read_text().splitlines(), peer, ping.readline())
        except (ValueError, OSError) as error:
            parser.error(f"trial {i}: {error}")
        print(f"trial={i}", *(f"{key}={value}" for key, value in result.items()))


if __name__ == "__main__":
    main()
