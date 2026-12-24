"""Offline timing of a sleepy child's new address during an ESP gateway EID query."""
import argparse
from hashlib import sha256
from ipaddress import IPv6Address
import json
from pathlib import Path
import re

from fleet_endurance import HOST_LINKS, build_directory
from handoff_peers import boot_capable, qualified_candidate
from handoff_topology import parse_status
from power_survivor import CLOCK_ERROR, SECOND, STATUS, check_records
from qualify import digest
from qualify_fleet import regular
from restore_trial import check_commands
from sleepy_child import Parser, parent_build, require, snapshot
from soak_report import unique_fields

CACHE, TABLE, IPS = "ot eidcache", "ot child table", "ot childip"
ENTRY = re.compile(r"([0-9a-f:]+) ([0-9a-f]{4}) (cache canEvict=1(?: transTime=([0-9]{1,10}) eid=([0-9a-f:]+))?|"
                   r"(?:query|snoop) canEvict=[01] timeout=([0-9]{1,5})|"
                   r"retry canEvict=[01] timeout=([0-9]{1,5}) retryDelay=([0-9]{1,5}) rampDown=[01])")


def cache(reply, target):
    lines = reply.strip().splitlines()
    require(lines and lines[-1] == "Done")
    entries = {}
    for line in lines[:-1]:
        m = ENTRY.fullmatch(line)
        require(m)
        addr = IPv6Address(m[1])
        require(addr not in entries)
        if m[4]:
            require(int(m[4]) <= 0xffffffff)
            IPv6Address(m[5])
        require(all(int(value) <= 0xffff for value in m.groups()[5:] if value))
        entries[addr] = m[2] + " " + m[3]
    return entries.get(target)


def status(row):
    lines = row["reply"].splitlines()
    check_commands(lines)
    require(not any(re.search(r"\b(?:ot|lab)\s+(?!enabled=)|open-br>", line) for line in lines))
    return parse_status(row["reply"])


def trace_ingress(path, root, rows, gateway, records):
    """Check that the only matching ingress is consistent with the third echo."""
    from report_clock import bracket

    board = rows[0]["board"]
    elf = regular(Path(root).resolve() / build_directory(board, True), "open_br_ping.elf").read_bytes()
    require(sha256(elf).hexdigest() == gateway.elf and b"report_trace=armed\x00" in elf and
            b"report_trace=end seen=%u admitted=%u first_us=%u elapsed_us=%u conflict=%u\n\x00" in elf)
    with Path(path).open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536)
    arm, end, closing = [json.loads(line, object_pairs_hook=unique_fields) for line in raw.splitlines()]
    start, sent, echo = records[0], records[7], records[8]
    command = f"lab reporttrace {start['host']} {start['peer']}"
    check_records([rows[2], arm, rows[3]], [(rows[2]["board"], TABLE), (board, command), (board, CACHE)],
                  max_interval_ns=SECOND)
    check_records([end, closing], [(board, "lab reporttrace end"), (board, STATUS)], max_interval_ns=SECOND)
    require(arm["reply"].strip() == "report_trace=armed")
    m = re.fullmatch(r"report_trace=end seen=1 admitted=1 first_us=([1-9]\d{0,7}) "
                     r"elapsed_us=([1-9]\d{0,7}) conflict=0", end["reply"].strip(), re.ASCII)
    require(m)
    last = status(closing)
    require(last.router == gateway.router and last.routes == gateway.routes)
    offset = rows[0]["start"][0] - rows[0]["start"][1]
    for row in (arm, end, closing):
        for wall, mono in (row["start"], row["end"]):
            require(abs(wall - mono - offset) <= CLOCK_ERROR)
    for axis, key in enumerate(("time_ns", "monotonic_ns")):
        require(rows[2]["end"][axis] < arm["start"][axis] and arm["end"][axis] < rows[3]["start"][axis])
        require(echo[key] < end["start"][axis] and end["end"][axis] < records[9][key])
        require(end["end"][axis] < closing["start"][axis])
    arrival = bracket(arm, end, sent, echo, int(m[1]), int(m[2]))
    return dict(seen=1, admitted=1, ingress_after_third_send_ns=arrival)


def correlate(udp_log, tap, macs, rows, gateway, new, remaining, latest_timeout):
    """Bracket the entire first socket send on the console host's clocks."""
    from cold_udp import verify as verify_udp
    with Path(udp_log).open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536)
    lines = raw.decode("utf-8").splitlines()
    with Path(tap).open("rb") as stream:
        result = verify_udp(stream, lines, macs=macs)
    records = [json.loads(line, object_pairs_hook=unique_fields) for line in lines]
    start, sent = records[:2]
    require(IPv6Address(start["host"]) in gateway.routes[0] and IPv6Address(start["peer"]) == new)
    require(start["monotonic_ns"] + 2 * SECOND <= latest_timeout + CLOCK_ERROR)
    offset = rows[0]["start"][0] - rows[0]["start"][1]
    for record in records:
        require(abs(record["time_ns"] - record["monotonic_ns"] - offset) <= CLOCK_ERROR)
    for axis, key in enumerate(("time_ns", "monotonic_ns")):
        require(rows[3]["end"][axis] < start[key] <= sent[key] < rows[4]["start"][axis])
        require(rows[-1]["end"][axis] < records[2][key])
        # A nominal countdown of N ticks has between N-1 and N seconds
        # left. The previous window closes before the next sendto begins.
        earliest = rows[-4]["start"][axis] + (remaining - 1) * SECOND
        latest = rows[-4]["end"][axis] + remaining * SECOND
        require(records[4][key] + CLOCK_ERROR < earliest and records[6][key] > latest + CLOCK_ERROR)
    result["first_send_before_query_read_ns"] = rows[4]["start"][1] - sent["monotonic_ns"]
    return result, records


def verify(path, known, new, root, pin, *, udp_log=None, tap=None, macs=None, report_trace=None):
    require((udp_log is None) == (tap is None) == (macs is None))
    require(report_trace is None or udp_log is not None)
    known, new = IPv6Address(known), IPv6Address(new)
    require(known != new and all(not ip.scope_id and ip.packed[0] == 0xfd and any(ip.packed[8:])
                                 for ip in (known, new)))
    with Path(path).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    lines = raw.splitlines()
    require(len(raw) <= 1024 * 1024 and 12 <= len(lines) <= 128)
    rows = [json.loads(line, object_pairs_hook=unique_fields) for line in lines]
    require(all(type(row) is dict for row in rows))
    gateway, parent = (row["board"] for row in rows[:2])
    require(gateway != parent and gateway in HOST_LINKS and parent in HOST_LINKS)
    # G status, P status/table, G absent/query, P childip observations,
    # G still querying then retry, P table/status, G status.
    split = 5
    while split < len(rows) and rows[split]["command"] == IPS:
        split += 1
    require(7 <= split <= len(rows) - 5)
    expected = [(gateway, STATUS), (parent, STATUS), (parent, TABLE), (gateway, CACHE), (gateway, CACHE)]
    expected += [(parent, IPS)] * (split - 5) + [(gateway, CACHE)] * (len(rows) - split - 3)
    expected += [(parent, TABLE), (parent, STATUS), (gateway, STATUS)]
    check_records(rows, expected, max_interval_ns=SECOND)
    require(all(a < b and b - a <= 10 * SECOND for a, b in zip(rows[0]["start"], rows[-1]["end"])))
    for left, right in zip(rows, rows[1:]):
        require(all(a < b for a, b in zip(left["end"], right["start"])))

    images = qualified_candidate(root, pin)["app_elf_sha256"]
    report = Path(root) / "build-fleet-qualification/report.json"
    require(digest(report) == pin)
    profiles = {r["board"]: r for r in json.loads(report.read_text(), object_pairs_hook=unique_fields)["builds"]}
    _, flags = parent_build(root, profiles, gateway)
    require([flags["OPENTHREAD_ADDRESS_QUERY_" + key] for key in
             ("TIMEOUT", "RETRY_DELAY", "MAX_RETRY_DELAY")] == ["3", "15", "120"])

    def router(board, first, last):
        a, b = (status(rows[i]) for i in (first, last))
        require(a.router == b.router and a.routes == b.routes and a.boot_id and a.host == HOST_LINKS[board]
                and a.elf == images[board] and boot_capable(root, board, True))
        return a

    g, p = router(gateway, 0, -1), router(parent, 1, -2)
    require(g.ready and new in g.routes[1] and g.channel == p.channel and g.partition == p.partition
            and g.locator != p.locator and not (g.role == p.role == "leader"))
    build = parent_build(root, profiles, parent)
    require(build[0] == p.elf)
    missing = present = identity = None
    for row in rows[5:split]:
        excerpt = []
        for r in (rows[1], rows[2], row, rows[-3], rows[-2]):
            excerpt.append(r["command"])
            if r["command"] == STATUS:
                excerpt.extend(line for line in r["reply"].splitlines()
                               if line.startswith(("app_elf_sha256=", "host=", "thread_router ")))
            else:
                excerpt.append(r["reply"])
        child = snapshot("\n".join(excerpt), build, known, p.partition, p.channel)
        identity = identity or child[:2]
        require(child[:2] == identity)
        matches = [int(loc, 16) for loc, ip in re.findall(r"([0-9a-f]{4}): ([0-9a-f:]+)", row["reply"])
                   if IPv6Address(ip) == new]
        if matches:
            require(matches == [child[1]])
            present = present or row
        else:
            require(present is None)
            missing = row
    require(missing and present)
    # Each table was validated above. Reserve the unobserved fraction
    # of a whole second of age, even if no later poll renews the lease.
    for table in (rows[2], rows[-3]):
        fields = next(line.split("|") for line in table["reply"].splitlines()
                      if line.lstrip().startswith("|") and line.split("|")[2].strip() == f"0x{identity[1]:04x}")
        timeout, age = map(int, fields[3:5])
        require(timeout == child[3] and rows[-1]["end"][1] - table["start"][1] <= (timeout - age - 1) * SECOND)

    # The pinned ESP timers count one-second ticks. Bound the possible
    # timeout using command intervals, never a point estimate of CLI latency.
    require(cache(rows[3]["reply"], new) is None)
    first, retry = rows[4], rows[-4]
    low, high = rows[3]["start"][1] + 2 * SECOND, first["end"][1] + 3 * SECOND
    previous = 3
    for r in (first, *rows[split:-4]):
        m = re.fullmatch(r"fffe query canEvict=0 timeout=([1-3])", cache(r["reply"], new) or "")
        require(m and int(m[1]) <= previous)
        previous = int(m[1])
        low = max(low, r["start"][1] + (previous - 1) * SECOND)
        high = min(high, r["end"][1] + previous * SECOND)
    # On the first timeout the current delay is 15 s. retryDelay
    # has already doubled to 30 s for a possible subsequent failure.
    m = re.fullmatch(r"fffe retry canEvict=1 timeout=(1[0-5]|[1-9]) retryDelay=30 rampDown=0",
                     cache(retry["reply"], new) or "")
    require(m)
    ticks = 15 - int(m[1])
    low = max(low, retry["start"][1] - (ticks + 1) * SECOND)
    high = min(high, retry["end"][1] - ticks * SECOND)
    require(low <= high + CLOCK_ERROR)
    origin = first["start"][1]

    def interval(left, right):
        return [left["start"][1] - origin, right["end"][1] - origin]

    result = dict(diagnostic_only=True, registration_bracket_ns=interval(missing, present),
                  query_timeout_bracket_ns=interval(rows[-5], retry), retry_remaining_s=int(m[1]))
    if udp_log is not None:
        result["udp"], records = correlate(udp_log, tap, macs, rows, g, new, int(m[1]), high)
        if report_trace is not None:
            result["report_trace"] = trace_ingress(report_trace, root, rows, g, records)
    return result


if __name__ == "__main__":
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("log", type=Path)
    parser.add_argument("known")
    parser.add_argument("new")
    parser.add_argument("--build-root", required=True, type=Path)
    parser.add_argument("--report-sha256", required=True)
    parser.add_argument("--udp-log", type=Path, help="three 10-second windows on the console host, requires --tap")
    parser.add_argument("--tap", type=Path, help="independent Ethernet pcap for --udp-log")
    parser.add_argument("--report-trace", type=Path, help="gateway arm, end and status JSONL for --udp-log")
    parser.add_argument("--macs", nargs=2, metavar=("HOST", "GATEWAY"), help="wired MAC addresses for --udp-log")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.log, args.known, args.new, args.build_root, args.report_sha256,
                                udp_log=args.udp_log, tap=args.tap, macs=args.macs,
                                report_trace=args.report_trace)))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.error("invalid timing evidence")
