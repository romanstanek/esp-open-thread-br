"""Bracket Thread browse probes with saved lab srp status backend rows.

The counters witness socket activity. They cannot identify the query or
exclude a reboot that happens to reproduce the same counters.
"""
import re

from mdns_wire import require

FIELDS = "bound open socket opened open_failed tx tx_dropped rx rx_dropped stale stops released".split()
ROW = re.compile(r"([1-9][0-9]{0,19}) mdns_lwip " +
                 " ".join(key + r"=(0|[1-9][0-9]{0,9})" for key in FIELDS))
WINDOW = 10 * 10**9


def _rows(lines, count):
    rows = []
    for line in lines:
        require(len(rows) < count and isinstance(line, str), "unexpected proxy evidence")
        match = ROW.fullmatch(line.removesuffix("\n").removesuffix("\r"))
        require(match, "invalid timestamped mdns_lwip status")
        stamp, *counts = map(int, match.groups())
        require(max(counts) <= 0xffffffff, "invalid proxy counter")
        rows.append((stamp, dict(zip(FIELDS, counts))))
    require(len(rows) == count, "incorrect number of proxy observations")
    return rows


def _bracket(rows, start, end):
    require(type(start) is type(end) is int and 0 < start < end, "invalid browse markers")
    (first, before), (last, after) = rows
    require(0 < start - first <= WINDOW and 0 < last - end <= WINDOW,
            "proxy observations must closely bracket the browse")
    return before, after


def verify_disabled(lines, start, end):
    """Require a fully released, unchanged backend during a disabled probe."""
    _disabled(_rows(lines, 2), start, end)
    return dict(tx_delta=0, rx_delta=0)


def _disabled(rows, start, end):
    before, after = _bracket(rows, start, end)
    # The backend can retain its LAN binding after the socket closes.
    require(before["bound"] in (0, 1) and before["open"] == before["socket"] == 0
            and before["released"] == 1, "proxy socket not fully released")
    require(before == after, "proxy changed during disabled probe")


def _active(before, after):
    for status in (before, after):
        require(status["bound"] == status["open"] == status["socket"] == 1
                and status["opened"] > 0 and status["released"] == 0, "inactive proxy socket")
    for key in ("opened", "open_failed", "tx_dropped", "rx_dropped", "stale", "stops"):
        require(before[key] == after[key], "proxy restart, error or counter reset")
    require(after["tx"] >= before["tx"] and after["rx"] >= before["rx"], "proxy counter reset")


def _browse(before, after):
    _active(before, after)
    require(after["tx"] > before["tx"], "missing proxy transmission")
    return dict(tx_delta=after["tx"] - before["tx"], rx_delta=after["rx"] - before["rx"])


def verify_proxy(lines, empty, done):
    """Check two timestamped status lines against UTC nanosecond markers."""
    return _browse(*_bracket(_rows(lines, 2), empty, done))


def verify_continuity(lines, isolate, empty, done):
    """Also check the active socket from before isolation through the browse."""
    return _continuity(_rows(lines, 3), isolate, empty, done)


def _continuity(rows, isolate, empty, done):
    initial, first, last = rows
    before, after = _bracket((first, last), empty, done)
    require(type(isolate) is int and 0 < isolate - initial[0] <= WINDOW and isolate < first[0],
            "proxy observations must bracket isolation before the browse")
    _active(initial[1], before)
    return _browse(before, after)


def verify_silent(disabled, active, markers):
    """Link the released socket to one successful activation and a continuous trial."""
    off = _rows(disabled, 2)
    on = _rows(active, 3)
    _disabled(off, markers["disabled"], markers["disabled_done"])
    _continuity(on, markers["isolate"], markers["empty"], markers["done"])
    require(off[-1][0] < markers["desk"] and markers["lamp"] < on[0][0],
            "socket readings overlap discovery phases")
    before, after = off[-1][1], on[0][1]
    require(after["opened"] == before["opened"] + 1 and after["tx"] > before["tx"]
            and after["rx"] > before["rx"], "missing single active discovery session")
    for key in ("open_failed", "tx_dropped", "rx_dropped", "stale", "stops"):
        require(before[key] == after[key], "proxy error during activation or discovery")
