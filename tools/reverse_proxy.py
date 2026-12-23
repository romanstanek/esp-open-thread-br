"""Bracket an empty Thread browse with saved lab srp status backend rows.

The counters witness socket activity. They cannot identify the query or
exclude a reboot that happens to reproduce the same counters.
"""
import re

from mdns_wire import require

FIELDS = "bound open socket opened open_failed tx tx_dropped rx rx_dropped stale stops released".split()
ROW = re.compile(r"([1-9][0-9]{0,19}) mdns_lwip " +
                 " ".join(key + r"=(0|[1-9][0-9]{0,9})" for key in FIELDS))
WINDOW = 10 * 10**9


def verify_proxy(lines, empty, done):
    """Check two timestamped status lines against UTC nanosecond markers."""
    require(type(empty) is type(done) is int and 0 < empty < done, "invalid empty browse markers")
    rows = []
    for line in lines:
        require(len(rows) < 2 and isinstance(line, str), "unexpected proxy evidence")
        match = ROW.fullmatch(line.removesuffix("\n").removesuffix("\r"))
        require(match, "invalid timestamped mdns_lwip status")
        stamp, *counts = map(int, match.groups())
        require(max(counts) <= 0xffffffff, "invalid proxy counter")
        status = dict(zip(FIELDS, counts))
        require(status["bound"] == status["open"] == status["socket"] == 1
                and status["opened"] > 0 and status["released"] == 0, "inactive proxy socket")
        rows.append((stamp, status))
    require(len(rows) == 2, "need two proxy observations")
    (first, before), (last, after) = rows
    require(0 < empty - first <= WINDOW and 0 < last - done <= WINDOW,
            "proxy observations must closely bracket the empty browse")
    for key in ("opened", "open_failed", "tx_dropped", "rx_dropped", "stale", "stops"):
        require(before[key] == after[key], "proxy restart, error or counter reset")
    require(after["tx"] > before["tx"] and after["rx"] >= before["rx"],
            "missing proxy transmission or counter reset")
    return dict(tx_delta=after["tx"] - before["tx"], rx_delta=after["rx"] - before["rx"])
