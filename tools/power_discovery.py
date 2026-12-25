"""Correlate a staggered DNS-SD edit and one UDP exchange with a verified power trial."""
from io import StringIO
import json

from discovery_gap import report
from discovery_trial import link_senders
from discovered_wire import trial
from echo_endpoints import require_routed_pair
from leader_wire import switched_packets
from matter_ports import _mac, _udp
from mdns_pcap import _frames
from mdns_wire import require
from matter_stats import _counters
from power_survivor import CLOCK_ERROR, STATUS


def service_window(polls, survivor, sent, received):
    """Require one grant and one counter advance per direction on the verified survivor."""
    baseline = previous = grant = expiry = None
    bracketed = expired = False
    for line in polls:
        row = json.loads(line)  # power_survivor has already checked order, clocks and duplicate keys.
        if row["board"] != survivor or row["command"] != STATUS:
            continue
        lines = row["reply"].splitlines()

        def fields(prefix, names, start=""):
            matches = [line for line in lines if line.startswith(prefix)]
            require(len(matches) == 1, "missing or ambiguous service status")
            return tuple(_counters(matches[0], names, prefix=start).values())

        totals = fields("manual_service=", "service_requests service_replies service_errors service_unreachable",
                        "manual_service=off ")
        active, = fields("auto_matter=", "auto_matter")
        grants, remaining, peers = fields("matter_grants=", "matter_grants matter_remaining_ms matter_peers")
        reports, = fields("manual_service_reports=", "manual_service_reports")
        early, late = row["start"][0] - CLOCK_ERROR, row["end"][0] + CLOCK_ERROR
        if baseline is None:
            require(late < sent and grants > 0, "missing service baseline")
            baseline, previous, grant = totals, totals, grants
        require(grants == grant and not reports and totals[2:] == baseline[2:], "grant change or service error")
        if active:
            require(not expired and active == peers == 1 and 0 < remaining <= 300_000, "invalid single-peer grant")
            # Project each live countdown onto the tap clock. All polls
            # must be consistent with a single expiry, allowing tick rounding.
            low = early + (remaining - 1) * 10**6
            high = late + (remaining + 1) * 10**6
            expiry = (low, high) if expiry is None else (max(expiry[0], low), min(expiry[1], high))
            require(expiry[0] <= expiry[1], "inconsistent service timer")
            bracketed |= early > received
        else:
            require(bracketed and not remaining and not peers, "inactive service during exchange")
            expired = True
        for i, stamp in enumerate((sent, received)):
            require(previous[i] <= totals[i] <= baseline[i] + 1, "service count reset or extra traffic")
            if late < stamp or early > stamp:
                require(totals[i] == baseline[i] + int(early > stamp), "service traffic outside echo window")
        previous = totals
    require(bracketed, "missing active service poll after reply")
    return dict(requests=1, replies=1, single_peer=True)


def correlate(tap, power, host, peer, macs, routers, cut, returned_ns,
              polls, survivor, log, instance, hostname, old_port, old_txt, new_txt):
    """Use the original cut tap, clock and router order from power_return.verify."""
    client, target, *_ = trial(StringIO(log))
    require(target == peer, "wrong UDP endpoint")
    require_routed_pair(client, peer)
    require(host != client and host.packed[:8] == client.packed[:8], "need a distinct LAN alias")
    local = _mac(macs[0])
    tap.seek(0)
    _, sources = link_senders(tap, routers)
    require(sources == {r.packed: _mac(m) for r, m in zip(routers, macs[1:])},
            "publisher differs from power gateway")
    for _, packet in _frames(tap):
        udp = _udp(packet, client.packed, {peer.packed: True})
        if udp:
            require((packet[6:12] if udp[1] == "outbound" else packet[:6]) == local, "wrong UDP client MAC")
    tap.seek(0)
    result = report(tap, cut, *routers, instance, hostname, old_txt, peer, port=old_port,
                    updated_port=5540, updated_txt=new_txt, echo_log=StringIO(log), require_survivor=True)
    tap.seek(0)
    last = max(stamp for stamp, request, *_ in switched_packets(tap, host, peer, macs) if not request)
    echo = result["echo"]
    times = (power["cut"]["promotion_window_after_cut_ns"][1], result["first_complete_replacement_ns"],
             result["first_mixed_replacement_ns"], result["first_complete_updated_ns"],
             echo["first_request_ns"], echo["first_reply_ns"], last - cut, returned_ns - cut)
    require(echo["count"] == 1 and all(type(t) is int for t in times)
            and all(x < y for x, y in zip(times, times[1:])), "edit or echo outside survivor window")
    result["service"] = service_window(polls, survivor, cut + echo["first_request_ns"], cut + echo["first_reply_ns"])
    return result
