"""Standalone offline fixtures for macOS netstat and pcap/RA packet parsing."""
import contextlib
import io
import ipaddress
import runpy
import struct
import sys
import unittest
from pathlib import Path

TOOL_PATH = Path(__file__).resolve().parents[1] / "tools/route-expiry.py"
sys.path.insert(0, str(TOOL_PATH.parent))
tool = runpy.run_path(str(TOOL_PATH))
gateways = tool["gateways"]
frames = tool["frames"]
routes = tool["routes"]
report = tool["report"]

PREFIX = ipaddress.IPv6Network("fd12:3456:789a:bcde::/64")
OTHER_PREFIX = ipaddress.IPv6Network("fd12:3456:789a:bcdf::/64")
AIL_PREFIX = ipaddress.IPv6Network("fd99:8877:6655:4433::/64")
BR_A = "fe80::a0b1:c2ff:fed3:e401"
BR_B = "fe80::a0b1:c2ff:fed3:e402"
OTHER_HOST = "fe80::1234:56ff:fe78:9abc"
MAC_MCAST_ALL_NODES = bytes.fromhex("333300000001")
MAC_BR_A = bytes.fromhex("a2b1c2d3e401")
MAC_BR_B = bytes.fromhex("a2b1c2d3e402")
MAC_HOST = bytes.fromhex("a483e7112233")


def icmpv6_checksum(src_bytes, dst_bytes, payload):
    pseudo = src_bytes + dst_bytes + struct.pack("!II", len(payload), 58)
    data = pseudo + payload
    if len(data) % 2:
        data += b"\x00"
    total = sum(word for word, in struct.iter_unpack("!H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def eth_frame(payload, ethertype=0x86DD, vlans=(), dst_mac=MAC_MCAST_ALL_NODES,
              src_mac=MAC_BR_A, fcs=b""):
    tags = b"".join(struct.pack("!HH", tpid, tci) for tpid, tci in vlans)
    return dst_mac + src_mac + tags + struct.pack("!H", ethertype) + payload + fcs


def ipv6_packet(src, dst, next_header, payload, hop_limit=255, traffic_class=0,
                flow_label=0, payload_len=None, version=6, trailing=b""):
    ver_tc_fl = ((version & 0xF) << 28) | ((traffic_class & 0xFF) << 20) | (flow_label & 0xFFFFF)
    length = len(payload) if payload_len is None else payload_len
    header = (struct.pack("!IHBB", ver_tc_fl, length, next_header, hop_limit)
              + ipaddress.IPv6Address(src).packed
              + ipaddress.IPv6Address(dst).packed)
    return header + payload + trailing


def sllao_option(mac=MAC_BR_A):
    return struct.pack("!BB", 1, 1) + mac


def mtu_option(mtu=1500):
    return struct.pack("!BBHI", 5, 1, 0, mtu)


def pio_option(prefix, valid_lifetime=1800, preferred_lifetime=900, flags=0xC0):
    return (struct.pack("!BBBBIII", 3, 4, prefix.prefixlen, flags,
                        valid_lifetime, preferred_lifetime, 0)
            + prefix.network_address.packed)


def rdnss_option(server="fd12:3456:789a:bcde::53", lifetime=1800):
    return struct.pack("!BBHI", 25, 3, 0, lifetime) + ipaddress.IPv6Address(server).packed


def pref64_option(prefix="64:ff9b::", scaled_lifetime_plc=0x0E08):
    return (struct.pack("!BBH", 38, 2, scaled_lifetime_plc)
            + ipaddress.IPv6Address(prefix).packed[:12])


def rio_option(prefix, lifetime, prefix_len=None, length=2, prf=0,
               reserved_bits=0, trailing_prefix=b""):
    """Build an RFC 4191 Route Information Option (Type 24)."""
    plen = prefix.prefixlen if prefix_len is None else prefix_len
    flags = ((prf & 0x3) << 3) | (reserved_bits & 0xE7)
    header = struct.pack("!BBBBI", 24, length, plen, flags, lifetime)
    body_size = max(length * 8 - 8, 0)
    if body_size == 0:
        return header
    packed = prefix.network_address.packed
    if trailing_prefix:
        body = (packed[:8] + trailing_prefix)[:body_size].ljust(body_size, b"\x00")
    else:
        body = packed[:body_size].ljust(body_size, b"\x00")
    return header + body


def ra_frame(src=BR_A, options=(), dst="ff02::1", router_lifetime=0, cur_hop_limit=64,
             ra_flags=0, reachable_time=0, retrans_timer=0, code=0, hop_limit=255,
             traffic_class=0xC0, flow_label=0x12345, vlans=(), fcs=b"",
             dst_mac=MAC_MCAST_ALL_NODES, src_mac=MAC_BR_A, payload_len=None,
             bad_checksum=False, force_checksum=None, trailing_ip=b""):
    body = b"".join(options)
    ra_wo_cksum = struct.pack("!BBHBBHII", 134, code, 0, cur_hop_limit, ra_flags,
                              router_lifetime, reachable_time, retrans_timer) + body
    src_b = ipaddress.IPv6Address(src).packed
    dst_b = ipaddress.IPv6Address(dst).packed
    cksum = icmpv6_checksum(src_b, dst_b, ra_wo_cksum) if force_checksum is None else force_checksum
    if bad_checksum:
        cksum ^= 0x0001
    ra = ra_wo_cksum[:2] + struct.pack("!H", cksum) + ra_wo_cksum[4:]
    ip = ipv6_packet(src, dst, 58, ra, hop_limit=hop_limit, traffic_class=traffic_class,
                     flow_label=flow_label, payload_len=payload_len, trailing=trailing_ip)
    return eth_frame(ip, vlans=vlans, dst_mac=dst_mac, src_mac=src_mac, fcs=fcs)


def build_pcap(records, endian="<", nano=False, version=(2, 4), snaplen=65535,
               linktype=1, raw_tail=b""):
    magic = 0xA1B23C4D if nano else 0xA1B2C3D4
    out = bytearray(struct.pack(endian + "IHHIIII", magic, version[0], version[1],
                                0, 0, snaplen, linktype))
    for item in records:
        if len(item) == 3:
            sec, frac, frame = item
            incl, orig = len(frame), len(frame)
        else:
            sec, frac, incl, orig, frame = item
        out += struct.pack(endian + "4I", sec, frac, incl, orig) + frame
    out += raw_tail
    return bytes(out)


REALISTIC_MACOS_NETSTAT = f"""Routing tables

Internet6:
Destination                             Gateway                         Flags               Netif Expire
default                                 fe80::99%en0                    UGcg                  en0
default                                 fe80::aa%en7                    UGcIg                 en7
::1                                     ::1                             UHL                   lo0
{PREFIX}                {BR_A}%en0      UGc                   en0   1794
{PREFIX}                {BR_B}%en0      UGcI                  en0
{PREFIX}                utun4                           USc                 utun4
{PREFIX}                fe80::77%en01                   UGc                  en01
{PREFIX}                fe80::88%en10                   UGc                  en10
fd12:3456:789a::/48                     fe80::99%en0                    UGc                   en0
fd12:3456:789a:bcde::/63                fe80::99%en0                    UGc                   en0
fd12:3456:789a:bcde::/65                fe80::99%en0                    UGc                   en0
fd12:3456:789a:bcde::/128               fe80::99%en0                    UGc                   en0
{OTHER_PREFIX}          fe80::99%en0                    UGc                   en0
fd12:3456:789a:bcde::1                  a4:83:e7:11:22:33               UHLWIi                en0   1198
fd12:3456:789a:bcde::2                  (incomplete)                    UHLWIi                en0
fe80::%lo0/64                           fe80::1%lo0                     UcI                   lo0
fe80::1%lo0                             link#1                          UHLI                  lo0
fe80::%en0/64                           link#14                         UCI                   en0
fe80::a483:e7ff:fe11:2233%en0           a4:83:e7:11:22:33               UHLI                  lo0
ff00::/8                                ::1                             UmCI                  lo0
ff01::%lo0/32                           fe80::1%lo0                     UmCI                  lo0
ff01::%en0/32                           link#14                         UmCI                  en0
ff02::%en0/32                           link#14                         UmCI                  en0
"""


class RouteTableTests(unittest.TestCase):
    def test_realistic_macos_table_extracts_only_target_slash64_gateways(self):
        self.assertEqual(gateways(REALISTIC_MACOS_NETSTAT, "en0", PREFIX), sorted([BR_A, BR_B]))
        self.assertEqual(gateways(REALISTIC_MACOS_NETSTAT, "en7", PREFIX), [])
        self.assertEqual(gateways(REALISTIC_MACOS_NETSTAT, "en01", PREFIX), ["fe80::77"])
        self.assertEqual(gateways(REALISTIC_MACOS_NETSTAT, "en10", PREFIX), ["fe80::88"])

    def test_canonicalizes_uppercase_and_expanded_ipv6(self):
        table = """Routing tables

Internet6:
Destination                             Gateway                         Flags               Netif Expire
FD12:3456:789A:BCDE:0000:0000:0000:0000/64  FE80:0:0:0:A0B1:C2FF:FED3:E401%en0  UGSc        en0   !
"""
        self.assertEqual(gateways(table, "en0", PREFIX), [BR_A])

    def test_on_link_prefix_is_reported_explicitly(self):
        table = f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           link#14            UCI                   en0
"""
        self.assertEqual(gateways(table, "en0", PREFIX), ["on-link"])

    def test_combined_ipv4_and_ipv6_netstat_table(self):
        combined = f"""Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
default            192.168.1.1        UGScg                 en0
127.0.0.1          127.0.0.1          UH                    lo0
192.168.1          link#14            UCS                   en0

Internet6:
Destination                             Gateway                         Flags               Netif Expire
default                                 fe80::99%en0                    UGcg                  en0
{PREFIX}                {BR_A}%en0      UGc                   en0
"""
        self.assertEqual(gateways(combined, "en0", PREFIX), [BR_A])

    def test_rejects_unrecognized_and_malformed_tables(self):
        bad_tables = [
            "",
            "Routing tables\n\nInternet6:\n",
            # macOS `netstat -rnl -f inet6` adds Refs/Use/Mtu before Netif.
            f"""Internet6:
Destination        Gateway            Flags     Refs      Use     Mtu    Netif Expire
{PREFIX}           {BR_A}%en0         UGc          0        0    1500      en0
""",
            # Incomplete matching row (missing Netif).
            f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           {BR_A}%en0         UGc
""",
            # Gateway scope zone does not match Netif.
            f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           {BR_A}%en1         UGc                   en0
""",
            # Non-IPv6 MAC/interface gateway on the target interface.
            f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           a4:83:e7:11:22:33  UGc                   en0
""",
            f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           utun4              USc                   en0
""",
        ]
        for table in bad_tables:
            with self.subTest(table=table.splitlines()[0] if table else "<empty>"):
                with self.assertRaises(ValueError):
                    gateways(table, "en0", PREFIX)

    def test_rejects_ipv4_only_netstat_table(self):
        # Negative control: IPv4 `netstat -rn -f inet` shares column names
        # with inet6, but has no Internet6 section and must not look like expiry.
        ipv4_only = """Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
default            192.168.1.1        UGScg                 en0
192.168.1          link#14            UCS                   en0
"""
        with self.assertRaises(ValueError):
            gateways(ipv4_only, "en0", PREFIX)

    def test_ignores_reject_blackhole_and_down_routes(self):
        # Negative control: BSD/macOS reject (R), blackhole (B), and non-UP
        # (missing U) routes are not active forwarding routes.
        for label, flags in (("reject", "UGRc"), ("blackhole", "UGBc"),
                             ("host", "UGH"), ("down", "Gc")):
            table = f"""Internet6:
Destination        Gateway            Flags               Netif Expire
{PREFIX}           {BR_A}%en0         {flags}               en0
"""
            with self.subTest(case=label, flags=flags):
                self.assertEqual(gateways(table, "en0", PREFIX), [])

    def test_does_not_match_host_bits_in_destination_prefix(self):
        # Negative control: `fd12:3456:789a:bcde::1/64` has non-zero host bits
        # and is not a canonical /64 network route destination.
        table = f"""Internet6:
Destination                  Gateway            Flags               Netif Expire
fd12:3456:789a:bcde::1/64    {BR_A}%en0         UGc                   en0
"""
        try:
            hops = gateways(table, "en0", PREFIX)
        except ValueError:
            return
        self.assertEqual(hops, [], "matched non-canonical destination with host bits set")

    def test_does_not_match_destination_scope_mismatch(self):
        # Negative control: destination scoped to en1 must not match on en0.
        table = f"""Internet6:
Destination                       Gateway            Flags               Netif Expire
fd12:3456:789a:bcde::%en1/64      {BR_A}%en0         UGc                   en0
"""
        try:
            hops = gateways(table, "en0", PREFIX)
        except ValueError:
            return
        self.assertEqual(hops, [], "matched destination scoped to a different interface")


class PcapParserTests(unittest.TestCase):
    def test_all_four_classic_pcap_endian_and_precision_variants(self):
        frame = ra_frame(BR_A, [rio_option(PREFIX, 1800)])
        for endian in ("<", ">"):
            for nano, frac, expected in ((False, 250_000, 1700000001.25),
                                         (True, 500_000_000, 1700000001.5)):
                raw = build_pcap([(1700000001, frac, frame)], endian=endian, nano=nano)
                with self.subTest(endian=endian, nano=nano):
                    parsed = list(frames(io.BytesIO(raw)))
                    self.assertEqual(len(parsed), 1)
                    self.assertAlmostEqual(parsed[0][0], expected, places=6)
                    self.assertEqual(parsed[0][1], frame)

    def test_empty_pcap_and_ethernet_fcs_linktype_flag(self):
        self.assertEqual(list(frames(io.BytesIO(build_pcap([])))), [])
        frame_with_fcs = ra_frame(BR_A, [rio_option(PREFIX, 60)], fcs=b"\xde\xad\xbe\xef")
        # Upper bits 0x50000000: FCS present (f=1) with 2*2=4 bytes FCS.
        raw = build_pcap([(10, 0, frame_with_fcs)], linktype=0x50000001)
        parsed = list(frames(io.BytesIO(raw)))
        self.assertEqual(parsed, [(10.0, frame_with_fcs)])
        self.assertEqual(list(routes(parsed[0][1], PREFIX)), [(BR_A, 60)])

    def test_rejects_pcapng_non_ethernet_and_corrupt_pcaps(self):
        valid = ra_frame(BR_A, [rio_option(PREFIX, 30)])
        pcapng = struct.pack("<II", 0x0A0D0D0A, 28) + b"\x00" * 20
        bad_streams = [
            ("empty", b""),
            ("short_header", b"\xd4\xc3\xb2\xa1" + b"\x00" * 10),
            ("pcapng", pcapng),
            ("bad_version", build_pcap([], version=(2, 3))),
            ("zero_snaplen", build_pcap([], snaplen=0)),
            ("tiny_snaplen", build_pcap([], snaplen=13)),
            ("linktype_null_lo0", build_pcap([], linktype=0)),
            ("linktype_raw", build_pcap([], linktype=101)),
            ("linktype_loop", build_pcap([], linktype=108)),
            ("linktype_radiotap", build_pcap([], linktype=127)),
            ("linktype_macos_pktap", build_pcap([], linktype=258)),
            ("bad_usec_fraction", build_pcap([(10, 1_000_000, valid)], nano=False)),
            ("bad_nsec_fraction", build_pcap([(10, 1_000_000_000, valid)], nano=True)),
            ("snapped_truncated", build_pcap([(10, 0, len(valid) - 8, len(valid), valid[:-8])])),
            ("incl_gt_orig", build_pcap([(10, 0, len(valid), len(valid) - 4, valid)])),
            ("gt_snaplen", build_pcap([(10, 0, valid)], snaplen=len(valid) - 1)),
            ("oversized_1mib", build_pcap([(10, 0, (1 << 20) + 1, (1 << 20) + 1, b"")], snaplen=1 << 21)),
            ("runt_frame_13b", build_pcap([(10, 0, 13, 13, b"\x00" * 13)])),
            ("zero_len_record", build_pcap([(10, 0, 0, 0, b"")])),
            ("partial_record_hdr", build_pcap([], raw_tail=b"\x01" * 10)),
            ("partial_packet_body", build_pcap([(10, 0, len(valid), len(valid), valid[:-1])])),
        ]
        for label, payload in bad_streams:
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    list(frames(io.BytesIO(payload)))


class PacketParserTests(unittest.TestCase):
    def test_requires_slash64_even_when_first_eight_bytes_match(self):
        frame = ra_frame(BR_A, [rio_option(PREFIX, 1800)])
        with self.assertRaises(ValueError):
            list(routes(frame, ipaddress.IPv6Network((PREFIX.network_address, 80))))

    def test_realistic_otbr_stub_ra_with_mixed_nd_options(self):
        # Typical OpenThread Border Router RA: Router Lifetime 0, CS6 traffic
        # class, SLLAO, MTU, AIL PIO, RDNSS, PREF64, non-/64 RIOs, and OMR RIO.
        frame = ra_frame(
            BR_A,
            options=[
                sllao_option(MAC_BR_A),
                mtu_option(1500),
                pio_option(AIL_PREFIX, valid_lifetime=1800, preferred_lifetime=900),
                rdnss_option(),
                pref64_option(),
                rio_option(ipaddress.IPv6Network("::/0"), 1800, prefix_len=0, length=1),
                rio_option(ipaddress.IPv6Network("fd12:3456:789a::/48"), 1800, prefix_len=48, length=2),
                rio_option(OTHER_PREFIX, 1200, prefix_len=64, length=2),
                rio_option(PREFIX, 1800, prefix_len=64, length=2, prf=1),
            ],
            router_lifetime=0,
            traffic_class=0xC0,
            flow_label=0xABCDE,
        )
        self.assertEqual(list(routes(frame, PREFIX)), [(BR_A, 1800)])

    def test_24_byte_slash64_rio_and_valid_preferences_and_lifetimes(self):
        # RFC 4191 §2.3 allows Length=3 (24 bytes) for a /64; trailing prefix
        # bits and reserved flag bits outside Prf MUST be ignored on receipt.
        for prf in (0, 1, 3):  # Medium (00), High (01), Low (11)
            for lifetime in (0, 1, 1800, 0xFFFFFFFF):
                frame = ra_frame(
                    BR_B,
                    options=[
                        sllao_option(MAC_BR_B),
                        rio_option(PREFIX, lifetime, prefix_len=64, length=3, prf=prf,
                                   reserved_bits=0xA5, trailing_prefix=b"\xde\xad\xbe\xef\x01\x02\x03\x04"),
                    ],
                    router_lifetime=1800,
                    ra_flags=0x48,
                )
                with self.subTest(prf=prf, lifetime=lifetime):
                    self.assertEqual(list(routes(frame, PREFIX)), [(BR_B, lifetime)])
                    self.assertEqual(list(routes(frame, PREFIX, with_preference=True)),
                                     [(BR_B, lifetime, {0: 0, 1: 1, 3: -1}[prf])])

    def test_vlan_qinq_and_multiple_matching_rios_in_wire_order(self):
        options = [
            rio_option(PREFIX, 10, length=2),
            sllao_option(MAC_BR_A),
            rio_option(PREFIX, 0, length=3),
        ]
        for vlans in ([(0x8100, 100)], [(0x88A8, 200)], [(0x88A8, 200), (0x8100, 100)]):
            frame = ra_frame(BR_A, options=options, vlans=vlans, fcs=b"\x11\x22\x33\x44")
            with self.subTest(vlans=vlans):
                self.assertEqual(list(routes(frame, PREFIX)), [(BR_A, 10), (BR_A, 0)])

    def test_zero_checksum_valid_ra_and_optionless_ra(self):
        # Craft a valid RA whose 16-bit one's-complement checksum is exactly 0x0000.
        base_rio = rio_option(PREFIX, 42, length=2)
        ra_probe = struct.pack("!BBHBBHII", 134, 0, 0, 64, 0, 0, 0, 0) + base_rio
        src_b = ipaddress.IPv6Address(BR_A).packed
        dst_b = ipaddress.IPv6Address("ff02::1").packed
        cksum = icmpv6_checksum(src_b, dst_b, ra_probe)
        # Put `cksum` into the router_lifetime field so the sum of non-checksum words folds to 0xFFFF.
        frame = ra_frame(BR_A, options=[base_rio], router_lifetime=cksum)
        # Verify the transmitted ICMPv6 checksum field is literally 0x0000.
        self.assertEqual(frame[14 + 40 + 2:14 + 40 + 4], b"\x00\x00")
        self.assertEqual(list(routes(frame, PREFIX)), [(BR_A, 42)])

        # Valid RA with no options at all (16-byte ICMPv6 payload).
        empty_ra = ra_frame(BR_A, options=[], router_lifetime=1800)
        self.assertEqual(list(routes(empty_ra, PREFIX)), [])

    def test_ignores_pio_non_matching_rios_and_bench_background_traffic(self):
        # PIO (Type 3) carrying the exact target /64 must never be treated as a RIO.
        pio_only = ra_frame(BR_A, options=[sllao_option(), pio_option(PREFIX, valid_lifetime=1800)])
        self.assertEqual(list(routes(pio_only, PREFIX)), [])

        # Non-/64 RIOs overlapping PREFIX and adjacent /64 RIOs must be ignored.
        non_matching_rios = ra_frame(BR_A, options=[
            rio_option(ipaddress.IPv6Network("::/0"), 60, prefix_len=0, length=1),
            rio_option(ipaddress.IPv6Network("fd12:3456:789a::/48"), 60, prefix_len=48, length=2),
            rio_option(ipaddress.IPv6Network("fd12:3456:789a:bcde::/63", strict=False), 60, prefix_len=63, length=2),
            rio_option(ipaddress.IPv6Network("fd12:3456:789a:bcde::/65"), 60, prefix_len=65, length=3),
            rio_option(ipaddress.IPv6Network("fd12:3456:789a:bcde::1/128"), 60, prefix_len=128, length=3),
            rio_option(OTHER_PREFIX, 60, prefix_len=64, length=2),
        ])
        self.assertEqual(list(routes(non_matching_rios, PREFIX)), [])

        # Embedded valid RA quoted inside an ICMPv6 Destination Unreachable (Type 1).
        valid_ra_ip = ra_frame(BR_A, [rio_option(PREFIX, 60)])[14:]
        icmp_err = struct.pack("!BBHI", 1, 0, 0, 0) + valid_ra_ip
        err_cksum = icmpv6_checksum(ipaddress.IPv6Address(BR_A).packed,
                                    ipaddress.IPv6Address(OTHER_HOST).packed, icmp_err)
        icmp_err = icmp_err[:2] + struct.pack("!H", err_cksum) + icmp_err[4:]
        quoted_err = eth_frame(ipv6_packet(BR_A, OTHER_HOST, 58, icmp_err))

        # Fragmented RA (Next Header = 44, forbidden by RFC 6980) & Hop-by-Hop RA (Next Header = 0).
        raw_ra_icmp = valid_ra_ip[40:]
        frag_hdr = struct.pack("!BBHI", 58, 0, 0, 0x01020304)
        frag_ra = eth_frame(ipv6_packet(BR_A, "ff02::1", 44, frag_hdr + raw_ra_icmp))
        hbh_hdr = struct.pack("!BBBBBBBB", 58, 0, 1, 4, 0, 0, 0, 0)
        hbh_ra = eth_frame(ipv6_packet(BR_A, "ff02::1", 0, hbh_hdr + raw_ra_icmp))

        noise = [
            ("short_10b", b"\x00" * 10),
            ("short_vlan", eth_frame(b"", ethertype=0x8100)),
            ("ipv4", eth_frame(b"\x45" + b"\x00" * 45, ethertype=0x0800)),
            ("arp", eth_frame(b"\x00" * 28, ethertype=0x0806)),
            ("lldp", eth_frame(b"\x00" * 32, ethertype=0x88CC)),
            ("ieee_802_3", eth_frame(b"\x00" * 60, ethertype=0x003C)),
            ("vlan_ipv4", eth_frame(b"\x45" + b"\x00" * 45, ethertype=0x0800, vlans=[(0x8100, 10)])),
            ("bad_ipv6_ver", eth_frame(ipv6_packet(BR_A, "ff02::1", 58, raw_ra_icmp, version=4))),
            ("short_ipv6_40b", eth_frame(ipv6_packet(BR_A, "ff02::1", 58, b""))),
            ("ipv6_udp_mdns", eth_frame(ipv6_packet(BR_A, "ff02::fb", 17, b"\x00" * 24))),
            ("ipv6_tcp", eth_frame(ipv6_packet(BR_A, OTHER_HOST, 6, b"\x00" * 24))),
            ("icmpv6_echo", eth_frame(ipv6_packet(BR_A, "ff02::1", 58, bytes([128]) + b"\x00" * 15))),
            ("icmpv6_rs", eth_frame(ipv6_packet(OTHER_HOST, "ff02::2", 58, bytes([133]) + b"\x00" * 15))),
            ("icmpv6_ns", eth_frame(ipv6_packet(OTHER_HOST, "ff02::1:ff00:1", 58, bytes([135]) + b"\x00" * 23))),
            ("icmpv6_na", eth_frame(ipv6_packet(BR_A, "ff02::1", 58, bytes([136]) + b"\x00" * 23))),
            ("icmpv6_redirect", eth_frame(ipv6_packet(BR_A, OTHER_HOST, 58, bytes([137]) + b"\x00" * 39))),
            ("icmpv6_mldv2", eth_frame(ipv6_packet(BR_A, "ff02::16", 58, bytes([143]) + b"\x00" * 19))),
            ("icmpv6_err_quoting_ra", quoted_err),
            ("fragmented_ra", frag_ra),
            ("hop_by_hop_ra", hbh_ra),
        ]
        for label, frame in noise:
            with self.subTest(case=label):
                self.assertEqual(list(routes(frame, PREFIX)), [])

    def test_rejects_malformed_router_advertisements(self):
        good_rio = rio_option(PREFIX, 60, length=2)
        truncated = ra_frame(BR_A, [good_rio])[:-4]
        short_ra = eth_frame(ipv6_packet(BR_A, "ff02::1", 58, bytes([134]) + b"\x00" * 7))
        unaligned_ra_body = bytes([134]) + b"\x00" * 19
        unaligned_cksum = icmpv6_checksum(ipaddress.IPv6Address(BR_A).packed,
                                          ipaddress.IPv6Address("ff02::1").packed,
                                          unaligned_ra_body)
        unaligned_ra_body = unaligned_ra_body[:2] + struct.pack("!H", unaligned_cksum) + unaligned_ra_body[4:]
        unaligned_ra = eth_frame(ipv6_packet(BR_A, "ff02::1", 58, unaligned_ra_body))

        malformed = [
            ("hop_limit_64", ra_frame(BR_A, [good_rio], hop_limit=64)),
            ("hop_limit_254", ra_frame(BR_A, [good_rio], hop_limit=254)),
            ("hop_limit_0", ra_frame(BR_A, [good_rio], hop_limit=0)),
            ("src_ula", ra_frame("fd12:3456:789a:bcde::1", [good_rio])),
            ("src_global", ra_frame("2001:db8::1", [good_rio])),
            ("src_unspecified", ra_frame("::", [good_rio])),
            ("src_multicast", ra_frame("ff02::1", [good_rio])),
            ("icmp_code_nonzero", ra_frame(BR_A, [good_rio], code=1)),
            ("bad_checksum", ra_frame(BR_A, [good_rio], bad_checksum=True)),
            ("truncated_payload", truncated),
            ("ra_shorter_than_16b", short_ra),
            ("ra_not_multiple_of_8b", unaligned_ra),
            ("option_len_zero", ra_frame(BR_A, [struct.pack("!BB6x", 24, 0)])),
            ("option_overflow", ra_frame(BR_A, [struct.pack("!BB6x", 1, 3)])),
            ("rio64_len_1", ra_frame(BR_A, [rio_option(PREFIX, 60, prefix_len=64, length=1)])),
            ("rio64_len_4", ra_frame(BR_A, [rio_option(PREFIX, 60, prefix_len=64, length=4)])),
        ]
        for label, frame in malformed:
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    list(routes(frame, PREFIX))

    def test_ignores_reserved_rio_preference_rfc4191(self):
        # RFC 4191 §2.3: Prf == 10 (binary, value 2 -> 0x10) is reserved and
        # the Route Information Option MUST be ignored by receivers (including macOS).
        for reserved_bits in (0x00, 0x07, 0x20):
            frame = ra_frame(BR_A, [
                rio_option(PREFIX, 1800, prefix_len=64, length=2, prf=2, reserved_bits=reserved_bits),
            ])
            with self.subTest(reserved_bits=hex(reserved_bits)):
                self.assertEqual(list(routes(frame, PREFIX)), [])

        # A reserved-Prf RIO alongside a valid RIO must ignore only the reserved one.
        mixed = ra_frame(BR_A, [
            rio_option(PREFIX, 1800, prefix_len=64, length=2, prf=2),
            rio_option(PREFIX, 60, prefix_len=64, length=2, prf=0),
        ])
        self.assertEqual(list(routes(mixed, PREFIX)), [(BR_A, 60)])

    def test_rejects_or_ignores_invalid_ra_destinations(self):
        # RFC 4861 §4.2: RA destination must be all-nodes multicast (ff02::1)
        # or a unicast address, never all-routers/solicited-node/global multicast or ::.
        for label, dst in (("all_routers", "ff02::2"),
                           ("solicited_node", "ff02::1:ff00:1"),
                           ("global_multicast", "ff0e::1"),
                           ("unspecified", "::")):
            frame = ra_frame(BR_A, [rio_option(PREFIX, 1800)], dst=dst)
            with self.subTest(case=label, dst=dst):
                try:
                    found = list(routes(frame, PREFIX))
                except ValueError:
                    continue
                self.assertEqual(found, [], f"accepted RA with invalid destination {dst}")

    def test_validates_all_ra_options_before_yielding(self):
        # RFC 4861 §6.1.2: an RA with any zero-length or overflowing option
        # is invalid as a whole; a matching earlier RIO must not be yielded first.
        for label, bad_opt in (("zero_length_tail", struct.pack("!BB6x", 3, 0)),
                               ("overflowing_tail", struct.pack("!BB6x", 1, 4))):
            frame = ra_frame(BR_A, [rio_option(PREFIX, 1800, length=2), bad_opt])
            with self.subTest(case=label):
                with self.assertRaises(ValueError):
                    next(iter(routes(frame, PREFIX)))


class EndToEndPcapReportTests(unittest.TestCase):
    def test_both_prefix_reports_require_one_link(self):
        # Each /64 on its own would look like a clean expiry. Bind both
        # reports to the same VLAN even when no individual RA has both RIOs.
        original = [(0x88A8, 200), (0x8100, 100)]
        old = ra_frame(BR_A, [rio_option(PREFIX, 10)], vlans=original)
        for tags in ([], [(0x8100, 100)], [(0x88A8, 201), (0x8100, 100)],
                     [(0x88A8, 200), (0x8100, 101)], [(0x8100, 200), (0x8100, 100)]):
            new = ra_frame(BR_B, [rio_option(OTHER_PREFIX, 10)], vlans=tags)
            raw = build_pcap([(1, 0, old), (2, 0, new)])
            for prefix, gateway, expires in ((PREFIX, BR_A, 11), (OTHER_PREFIX, BR_B, 12)):
                rows = [dict(at=i, prefix=str(prefix), interface="en0",
                             gateways=[gateway] if i < expires else []) for i in range(16)]
                with self.subTest(tags=tags, prefix=prefix), self.assertRaisesRegex(ValueError, "mixed IPv6 VLANs"):
                    report(rows, frames(io.BytesIO(raw)), 2)

    def test_realistic_bench_capture_with_noise_and_expiry(self):
        # Big-endian nanosecond pcap with realistic OTBR RAs (24-byte RIO,
        # QinQ VLAN, trailing FCS, mixed options) interleaved with noise.
        ra1 = ra_frame(
            BR_A,
            options=[sllao_option(MAC_BR_A), pio_option(AIL_PREFIX), rdnss_option(),
                     rio_option(PREFIX, 4, length=2)],
            router_lifetime=0,
            vlans=[(0x88A8, 200), (0x8100, 100)],
        )
        ra2 = ra_frame(
            BR_A,
            options=[sllao_option(MAC_BR_A), mtu_option(), pref64_option(),
                     rio_option(OTHER_PREFIX, 600, length=2),
                     rio_option(PREFIX, 10, length=3, prf=1)],
            # PCP/DEI changes leave the VLAN IDs unchanged.
            vlans=[(0x88A8, 0xE000 | 200), (0x8100, 0x1000 | 100)],
            fcs=b"\xca\xfe\xba\xbe",
        )
        noise_arp = eth_frame(b"\x00" * 46, ethertype=0x0806)
        noise_pio = ra_frame(BR_B, options=[sllao_option(MAC_BR_B), pio_option(PREFIX, 600)],
                             vlans=[(0x88A8, 200), (0x8100, 100)])
        raw = build_pcap([
            (1, 100_000_000, noise_arp),
            (1, 200_000_000, ra1),
            (2, 0, noise_pio),
            (2, 500_000_000, ra2),
        ], endian=">", nano=True, linktype=0x50000001)
        samples = [
            dict(at=i, prefix=str(PREFIX), interface="en0",
                 gateways=[BR_A] if i < 13 else [])
            for i in range(18)
        ]
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            rc = report(samples, frames(io.BytesIO(raw)), 2)
        self.assertEqual(rc, 0, log.getvalue())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print("PASS  realistic macOS route tables, pcap formats, RA/RIO parsing and negative controls")
