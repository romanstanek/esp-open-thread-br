"""Synthetic four-board console records and ping responses for offline tests."""

TASKS = {"s3": "w5500_tsk=900", "waveshare": "w5500_tsk=900", "mp10": "ch390_tsk=900",
         "p4": "emac_rx=900 usb_events=900 USB-CDC=900"}


def record(board, i, interval=900, *, uptime_s=None):
    t = i * interval if uptime_s is None else uptime_s
    uptime = f"{t//86400}d{t//3600%24:02}h{t//60%60:02}m{t%60:02}s"
    return f"""health uptime_s={t} uptime={uptime} reset=poweron reset_code=1
heap_internal free=90000 min_free=80000 largest=45000 alloc=90000 free_blocks=10 alloc_blocks=20
stack_min_bytes caller=console:900 ot_main=900 infra=900 tcpip=900 sys_evt=900 {TASKS[board]} esp_timer=900
ot_buffers total=65 free=60 used=5 max_used=8 ip6_mb=1/1 6lo_tx_mb=1/1 6lo_rx_mb=0/0 mpl_mb=0/0 mle_mb=0/0 coap_mb=0/0 coap_sec_mb=0/0 app_coap_mb=0/0
ot_children role=router active=0 restoring=0 total=0 max=10 free=10 sleepy=0 queued_msgs=0
ot_counters ip_tx_ok={i} ip_tx_err=0 ip_rx_ok={i} ip_rx_err=0 mle_attach=1 mle_part_chg=0 mle_parent_chg=0 mle_detached=0 mle_child=0 mle_router=1 mle_leader=0 sample_s={t}
"""


def wired(t, peer, size):
    return f"""PING6({size+48}=40+8+{size} bytes) fd11::1 --> {peer}
12:00:{t:02}.000000 {size+8} bytes from {peer}, icmp_seq=0 hlim=254 time=30.000 ms
12:00:{t+1:02}.000000 {size+8} bytes from {peer}, icmp_seq=1 hlim=254 time=32.000 ms

--- {peer} ping6 statistics ---
2 packets transmitted, 2 packets received, 0.0% packet loss
round-trip min/avg/max/std-dev = 30.000/31.000/32.000/1.000 ms
"""


def mesh(peer, seq):
    return f"""ot ping {peer} 32 1 1 64 1
40 bytes from {peer}: icmp_seq={seq} hlim=255 time=32ms
1 packets transmitted, 1 packets received. Packet loss = 0.0%. Round-trip min/avg/max = 32/32.000/32 ms.
Done
open-br> """


def add_echo_history(text, build, *, count=0):
    """Match the retained firmware's health format without accessing a board."""
    from pathlib import Path
    from endurance import ECHO_DEPTH, ECHO_TIMES, HISTORY, echo_marker, echo_outcome_layout
    from fleet_endurance import extended_mac, router_history

    image = (Path(build) / "open_br_ping.elf").read_bytes()
    if extended_mac(image):
        if " mac_counters=unavailable" in text:
            text = text.replace(" mac_counters=unavailable",
                                " mac_tx=1000 mac_rx=1000 mac_ack_req=900 mac_acked=900"
                                " mac_direct_exp=0 mac_indirect_exp=0 mac_cca=0 mac_abort=0"
                                " mac_busy=0 mac_dup=0 mac_fcs=0")
        assert text.count(" mac_fcs=0") == 1 and " mac_unknown=" not in text
        text = text.replace(" mac_fcs=0", " mac_fcs=0 mac_unknown=0 mac_sec=0")
    if not echo_marker(image, HISTORY[0]):
        return text
    assert text.count(" sample_s=") == 1 and " echo32_req=" not in text
    assert 0 <= count <= ECHO_DEPTH
    fields = f" echo32_req={count} echo32_reply={count}"
    for i, key in enumerate(HISTORY):
        seq = "".join(f"{(65528 + j + i) % 65536:04x}" for j in range(count))
        fields += f" {key}={seq or '-'}"
    if echo_marker(image, ECHO_TIMES[0]):
        for i, key in enumerate(ECHO_TIMES):
            ticks = "".join(f"{100 * (j + 1) + i:08x}" for j in range(count))
            fields += f" {key}={ticks or '-'}"
    if router_history(image):
        fields += " router_events=0 router_log=-"
    if echo_outcome_layout(image):
        outcomes = "".join(f"{(65528 + j) % 65536:04x}q" for j in range(count))
        fields += f" echo32_attempts={count} echo32_outcomes={outcomes or '-'}"
    return text.replace(" sample_s=", fields + " sample_s=")


def lose_first_wave(root):
    """Drop sequence zero of the second smoke round on Waveshare."""
    timeline = root / "timeline.jsonl"
    timeline.write_text(timeline.read_text().replace('"w1232": true', '"w1232": false'))
    lan = root / "wired.txt"
    lines = lan.read_text().splitlines()
    lines[-6] = "12:00:38.000000 Request timeout for seq 0"
    lines[-5] = lines[-5].replace("38.000000", "38.032000")
    lines[-2] = "2 packets transmitted, 1 packets received, 50.0% packet loss"
    lines[-1] = "round-trip min/avg/max/std-dev = 32.000/32.000/32.000/nan ms"
    lan.write_text("\n".join(lines) + "\n")
    gateway = root / "mp10.log"
    gateway.write_text(gateway.read_text().replace("replies=8", "replies=7"))
