"""Synthetic leader loss, survivor service edit and routed echo on one Ethernet tap.

The power checker requires an isolated ICMP address pair. The same LAN client
uses a second address for UDP to the same Thread peer. This tests correlation
of evidence. All grants and service traffic are simulated.
"""
from io import BytesIO
from ipaddress import IPv6Address
import json
from pathlib import Path
from runpy import run_path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
matrix = run_path(str(HERE / "power_matrix.py"))
case, gateways, S, BASE = (matrix[k] for k in ("case", "gateways", "S", "BASE"))
dns = run_path(str(HERE / "discovered_wire.py"))
from test_mdns_pcap import frame
from handoff_peers import qualified_candidate
from matter_ports import _mac
from mdns_pcap import _frames
from mdns_wire import require
import power_return

HOST, PEER = case["HOST"], case["PEER"]
CLIENT = IPv6Address(int(HOST) + 1)
LOCAL = _mac(case["MACS"][0])
PAIRS = (("mp10", "p4"), ("p4", "mp10"))


def fixture(directory, root, builds, pin, a="mp10", b="p4", day=0):
    row = matrix["cell"](directory, root, builds, pin, a, b, 8, day)
    with (directory / f"{a}-{b}-8/tap.pcap").open("rb") as tap:
        frames = dict(enumerate(_frames(tap)))
    cut = row["cut_ns"]

    def publish(key, board, offset, port, txt, indices=(0, 1, 2, 3)):
        gateway = gateways[board]
        data = (gateway["router"], "desk", "lab-node", str(port), txt, str(PEER))
        packet = dns["publication"](data, indices, ttl=180)[16:]
        frames[key] = cut + offset*S, packet[:6] + _mac(gateway["mac"]) + packet[12:]

    publish("original", a, -10, 12347, "v=1")
    publish("replacement", b, 144, 12347, "v=1")
    publish("srv", b, 145, 5540, "v=2", (1,))
    publish("txt", b, 146, 5540, "v=2", (2,))
    rows = dns["log"]()
    rows[0].update(host=str(CLIENT), peer=str(PEER))
    port, body = rows[0]["port"], rows[1]["nonce"].encode()
    gateway = _mac(gateways[b]["mac"])
    request = frame(body, CLIENT, PEER, (port, 5540), hops=64)
    reply = frame(body, PEER, CLIENT, (5540, port), hops=62)
    frames["request"] = cut + 147*S, gateway + LOCAL + request[12:]
    frames["reply"] = cut + 148*S, LOCAL + gateway + reply[12:]
    log = "".join(json.dumps(dict(r, time_ns=cut + 146*S + r["monotonic_ns"])) + "\n" for r in rows)
    path = directory / f"{a}-{b}-8/polls.jsonl"
    observations = [json.loads(line) for line in path.read_text().splitlines()]
    for sample in observations:
        if sample["board"] != b or sample["command"] != "lab status":
            continue
        stamp = sample["end"][0]
        remaining = (cut + 230*S - stamp) // 10**6
        stats = (f"manual_service=off service_requests={int(stamp >= frames['request'][0])} "
                 f"service_replies={int(stamp >= frames['reply'][0])} service_errors=0 service_unreachable=0\n"
                 f"auto_matter=1\nmatter_grants=1 matter_remaining_ms={remaining} matter_peers=1\n"
                 "manual_service_reports=0\n")
        sample["reply"] = sample["reply"].replace("election promotions=", stats + "election promotions=")
    path.write_text("".join(json.dumps(sample) + "\n" for sample in observations))
    return row, frames, log


def verify(directory, root, pin, row, frames, log):
    a, b = row["departing"], row["surviving"]
    require((a, b) in PAIRS and row["size"] == 8, "unexpected power trial")
    path = directory / f"{a}-{b}-8"
    macs = case["MACS"][0], gateways[a]["mac"], gateways[b]["mac"]
    routers = tuple(IPv6Address(gateways[name]["router"]) for name in (a, b))
    cut = row["cut_ns"]
    tap = BytesIO(case["pcap"](frames))
    with (path / "return.pcap").open("rb") as returned:
        power = power_return.verify(
            tap, returned, HOST, PEER, macs, (a, b), routers, 8, row["cut_count"], row["count"],
            cut, row["return_ns"], (path / "ping.log").read_text(), (path / "return-ping.log").read_text(),
            (path / "polls.jsonl").read_text().splitlines(), (path / "return.jsonl").read_text().splitlines(),
            build_root=root, btmf=True, report_sha256=pin,
            discovery_edit=(log, "desk", "lab-node", 12347, "v=1", "v=2"))
    return power["discovery"]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        if len(sys.argv) == 1:
            root = directory
            builds, pin = case["candidate"](root)
        elif len(sys.argv) == 5 and sys.argv[1] == "--fleet" and sys.argv[3] == "--report-sha256":
            root, pin = Path(sys.argv[2]).resolve(), sys.argv[4]
            builds = qualified_candidate(root, pin)["app_elf_sha256"]
        else:
            raise SystemExit("usage: power_discovery.py [--fleet ROOT --report-sha256 HASH]")
        for day, pair in enumerate(PAIRS):
            result = verify(directory, root, pin, *fixture(directory, root, builds, pin, *pair, day))
            require(result["first_complete_updated_ns"] == 146*S and result["echo"]["first_rtt_ns"] == S)
        print("PASS  two synthetic MP10/P4 power cuts, survivor SRV/TXT edits, UDP echoes and cold returns")


if __name__ == "__main__":
    main()
