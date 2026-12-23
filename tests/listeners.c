#include <assert.h>
#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "listeners.h"
#include "mcast_fixture.h"

static void parse_ip6(uint8_t out[16], const char *text)
{
    assert(inet_pton(AF_INET6, text, out) == 1);
}

static void set_icmp_checksum(uint8_t *pkt, size_t payload_len)
{
    assert(payload_len >= 4u);
    pkt[42] = 0;
    pkt[43] = 0;
    uint16_t ck = compute_ip6_checksum(pkt + 8, pkt + 24, 58u, pkt + 40, payload_len);
    pkt[42] = (uint8_t)(ck >> 8);
    pkt[43] = (uint8_t)(ck & 0xffu);
}

static size_t build_udp_packet(uint8_t *buf, size_t cap, const char *src, const char *dst,
                               uint8_t hop_limit, uint16_t src_port, uint16_t dst_port,
                               const uint8_t *data, size_t data_len)
{
    size_t payload_len = 8u + data_len;
    size_t total = 40u + payload_len;
    assert(total <= cap);
    memset(buf, 0, total);
    buf[0] = 0x60;
    buf[4] = (uint8_t)(payload_len >> 8);
    buf[5] = (uint8_t)(payload_len & 0xffu);
    buf[6] = 17u; // UDP
    buf[7] = hop_limit;
    parse_ip6(buf + 8, src);
    parse_ip6(buf + 24, dst);

    buf[40] = (uint8_t)(src_port >> 8);
    buf[41] = (uint8_t)(src_port & 0xffu);
    buf[42] = (uint8_t)(dst_port >> 8);
    buf[43] = (uint8_t)(dst_port & 0xffu);
    buf[44] = (uint8_t)(payload_len >> 8);
    buf[45] = (uint8_t)(payload_len & 0xffu);
    if (data_len > 0) memcpy(buf + 48, data, data_len);
    set_udp_checksum(buf, payload_len);
    return total;
}

static size_t build_icmp_packet_data(uint8_t *buf, size_t cap, const char *src, const char *dst,
                                     uint8_t hop_limit, uint8_t type, uint8_t code,
                                     uint16_t id, uint16_t seq,
                                     const uint8_t *data, size_t data_len)
{
    size_t payload_len = 8u + data_len;
    size_t total = 40u + payload_len;
    assert(total <= cap);
    memset(buf, 0, total);
    buf[0] = 0x60;
    buf[4] = (uint8_t)(payload_len >> 8);
    buf[5] = (uint8_t)(payload_len & 0xffu);
    buf[6] = 58u; // ICMPv6
    buf[7] = hop_limit;
    parse_ip6(buf + 8, src);
    parse_ip6(buf + 24, dst);
    buf[40] = type;
    buf[41] = code;
    buf[44] = (uint8_t)(id >> 8);
    buf[45] = (uint8_t)(id & 0xffu);
    buf[46] = (uint8_t)(seq >> 8);
    buf[47] = (uint8_t)(seq & 0xffu);
    if (data_len > 0) memcpy(buf + 48, data, data_len);
    set_icmp_checksum(buf, payload_len);
    return total;
}

static size_t build_icmp_packet(uint8_t *buf, size_t cap, const char *src, const char *dst,
                                uint8_t hop_limit, uint8_t type, uint8_t code,
                                uint16_t id, uint16_t seq)
{
    return build_icmp_packet_data(buf, cap, src, dst, hop_limit, type, code, id, seq, NULL, 0);
}

static uint64_t sum_decisions(const struct mcast_stats *s)
{
    return (uint64_t)s->forwarded_to_thread + s->forwarded_to_ethernet +
           s->denied_disabled + s->denied_malformed + s->denied_scope +
           s->denied_source + s->denied_hop_limit + s->denied_protocol +
           s->denied_no_listener + s->denied_duplicate;
}

static void test_init_and_fail_closed(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg;
    uint8_t group[16], pkt[64];
    parse_ip6(group, "ff35:0040:fd12:3456:789a::1");
    size_t len = build_udp_packet(pkt, sizeof(pkt), "fd5a:33b4:1701:1::2",
                                  "ff35:0040:fd12:3456:789a::1", 64, 5540, 5540,
                                  (const uint8_t *)"cmd1", 4);

    assert(mcast_tracker_init(NULL, NULL) == MCAST_ERR_INVALID_ARG);

    // Zeroed uninitialized tracker fails closed even if enabled is attempted.
    memset(&t, 0, sizeof(t));
    mcast_set_enabled(&t, true);
    assert(!mcast_is_enabled(&t));
    assert(mcast_join(&t, MCAST_LINK_THREAD, group, 0, 1000, 0) == MCAST_ERR_INVALID_ARG);
    struct mcast_decision d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 0);
    assert(d.egress == MCAST_LINK_NONE && d.reason == MCAST_DENY_DISABLED);

    // Unsafe scopes rejected by init; tracker left fail-closed.
    const uint8_t bad_scopes[] = {0x0, 0x1, 0x2, 0x3, 0x6, 0x7, 0x9, 0xa, 0xb, 0xc, 0xd, 0xf};
    for (size_t i = 0; i < sizeof(bad_scopes); i++) {
        cfg = mcast_config_default();
        cfg.max_scope = bad_scopes[i];
        assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_BAD_SCOPE);
        assert(!t.initialized && !mcast_is_enabled(&t));
    }

    // Invalid bounds rejected.
    cfg = mcast_config_default();
    cfg.max_listeners = 0;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
    cfg.max_listeners = MCAST_MAX_LISTENERS + 1;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);

    cfg = mcast_config_default();
    cfg.max_per_link = 0;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
    cfg.max_per_link = cfg.max_listeners + 1;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);

    cfg = mcast_config_default();
    cfg.dedup_capacity = 0;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
    cfg.dedup_capacity = MCAST_DEDUP_CAPACITY + 1;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);

    cfg = mcast_config_default();
    cfg.max_ttl_ms = 0;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_TTL);
    cfg = mcast_config_default();
    cfg.dedup_window_ms = 0;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_TTL);

    // Invalid configured OMR / mesh-local prefixes and contradictory equal prefixes rejected.
    const char *bad_prefixes[] = {
        "::", "fe80::", "fec0::", "ff05::", "1000::",
    };
    uint8_t pbuf[16];
    for (size_t i = 0; i < sizeof(bad_prefixes) / sizeof(bad_prefixes[0]); i++) {
        parse_ip6(pbuf, bad_prefixes[i]);
        cfg = mcast_config_default();
        cfg.has_omr_prefix = true;
        memcpy(cfg.omr_prefix, pbuf, 8);
        assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
        assert(!t.initialized && !mcast_is_enabled(&t));

        cfg = mcast_config_default();
        cfg.has_mesh_local_prefix = true;
        memcpy(cfg.mesh_local_prefix, pbuf, 8);
        assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
        assert(!t.initialized && !mcast_is_enabled(&t));
    }
    parse_ip6(pbuf, "fd11:2233:4455:6677::");
    cfg = mcast_config_default();
    cfg.has_omr_prefix = true;
    cfg.has_mesh_local_prefix = true;
    memcpy(cfg.omr_prefix, pbuf, 8);
    memcpy(cfg.mesh_local_prefix, pbuf, 8);
    assert(mcast_tracker_init(&t, &cfg) == MCAST_ERR_INVALID_ARG);
    assert(!t.initialized);

    // Unused prefix bytes are ignored and zeroed when their flag is false.
    cfg = mcast_config_default();
    memset(cfg.omr_prefix, 0xff, sizeof(cfg.omr_prefix));
    memset(cfg.mesh_local_prefix, 0xfe, sizeof(cfg.mesh_local_prefix));
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    for (size_t i = 0; i < 8u; i++) {
        assert(t.cfg.omr_prefix[i] == 0 && t.cfg.mesh_local_prefix[i] == 0);
    }

    // Default init succeeds and starts disabled.
    assert(mcast_tracker_init(&t, NULL) == MCAST_OK);
    assert(!mcast_is_enabled(&t));
    assert(mcast_join(&t, MCAST_LINK_THREAD, group, 0, 5000, 100) == MCAST_OK);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 100);
    assert(d.egress == MCAST_LINK_NONE && d.reason == MCAST_DENY_DISABLED);

    mcast_set_enabled(&t, true);
    assert(mcast_is_enabled(&t));
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 100);
    assert(d.egress == MCAST_LINK_THREAD && d.reason == MCAST_ALLOW && d.scope == MCAST_SCOPE_SITE_LOCAL);

    for (int r = MCAST_ALLOW; r <= MCAST_DENY_DUPLICATE + 1; r++) {
        assert(mcast_reason_str((enum mcast_reason)r) != NULL);
    }
    for (int s = MCAST_OK; s <= MCAST_ERR_NOT_FOUND + 1; s++) {
        assert(mcast_status_str((enum mcast_status)s) != NULL);
    }
    puts("PASS  init validation, fail-closed defaults and string helpers");
}

static void test_scope_and_group_restrictions(void)
{
    uint8_t addr[16];

    // Non-multicast rejected.
    const char *non_mcast[] = {
        "::", "::1", "fe80::1", "fd5a:33b4:1701:2::1", "2001:db8::1", "feff::1",
    };
    for (size_t i = 0; i < sizeof(non_mcast) / sizeof(non_mcast[0]); i++) {
        parse_ip6(addr, non_mcast[i]);
        assert(mcast_validate_group(addr, MCAST_SCOPE_GLOBAL) == MCAST_ERR_NOT_MULTICAST);
    }
    assert(mcast_validate_group(NULL, MCAST_SCOPE_SITE_LOCAL) == MCAST_ERR_INVALID_ARG);

    // Exhaustive check across all 16 scope nibbles under every allowed max_scope.
    const uint8_t caps[] = {
        MCAST_SCOPE_ADMIN_LOCAL,
        MCAST_SCOPE_SITE_LOCAL,
        MCAST_SCOPE_ORG_LOCAL,
        MCAST_SCOPE_GLOBAL,
    };
    for (size_t c = 0; c < sizeof(caps); c++) {
        for (uint8_t scope = 0; scope <= 0xfu; scope++) {
            memset(addr, 0, sizeof(addr));
            addr[0] = 0xff;
            addr[1] = scope; // flags=0, scope=scope
            addr[15] = 1;
            bool legal = (scope == 0x4 || scope == 0x5 || scope == 0x8 || scope == 0xe);
            enum mcast_status expected = (legal && scope <= caps[c]) ? MCAST_OK : MCAST_ERR_BAD_SCOPE;
            assert(mcast_validate_group(addr, caps[c]) == expected);
        }
    }

    // Specific link-local and realm-local groups always rejected even with GLOBAL cap.
    const char *blocked_scoped[] = {
        "ff00::1",
        "ff01::1",
        "ff02::1",                      // all-nodes
        "ff02::2",                      // all-routers
        "ff02::fb",                     // mDNS
        "ff02::16",                     // MLDv2
        "ff02::1:ff00:1",               // solicited-node
        "ff03::1",                      // Thread mesh-local all-nodes
        "ff03::fc",                     // Thread MPL forwarders
        "ff33:0040:fd12:3456:789a::1",  // Thread realm-local prefix multicast
        "ff0f::1",                      // reserved scope F
    };
    for (size_t i = 0; i < sizeof(blocked_scoped) / sizeof(blocked_scoped[0]); i++) {
        parse_ip6(addr, blocked_scoped[i]);
        assert(mcast_validate_group(addr, MCAST_SCOPE_GLOBAL) == MCAST_ERR_BAD_SCOPE);
    }

    // Exhaustive check across all 16 flags nibbles on a site-local group.
    for (uint8_t flags = 0; flags <= 0xfu; flags++) {
        memset(addr, 0, sizeof(addr));
        addr[0] = 0xff;
        addr[1] = (uint8_t)((flags << 4) | MCAST_SCOPE_SITE_LOCAL);
        if (flags == 0x3u) {
            addr[2] = 0x00;
            addr[3] = 0x40;
            addr[4] = 0xfd;
        } else if (flags == 0x7u) {
            addr[2] = 0x01; // riid = 1
            addr[3] = 0x40;
            addr[4] = 0x20;
        }
        addr[15] = 1;
        bool valid_flags = (flags == 0x0 || flags == 0x1 || flags == 0x3 || flags == 0x7);
        assert(mcast_validate_group(addr, MCAST_SCOPE_SITE_LOCAL) ==
               (valid_flags ? MCAST_OK : MCAST_ERR_BAD_GROUP));
    }

    // Valid RFC 3306 (Matter) and RFC 3956 groups.
    const char *valid_groups[] = {
        "ff04::1",
        "ff14::1234",
        "ff05::100",
        "ff34:0040:fd12:3456:789a::1",
        "ff35:0040:fd12:3456:789a::1",
        "ff35:0030:fd12:3456:789a::1",       // plen=48, trailing 16 bits zero
        "ff35:0034:fd12:3456:789a:b000::1",  // plen=52, trailing 12 bits zero
        "ff35:0003:2000::1",                 // GUA /3 exact minimum length
        "ff35:0007:fc00::1",                 // ULA /7 exact minimum length
        "ff75:0140:2001:db8:1234:5678::1",   // embedded RP riid=1, plen=64
        "ff75:0103:2000::1",                 // embedded RP GUA /3
        "ff75:0107:fc00::1",                 // embedded RP ULA /7
    };
    for (size_t i = 0; i < sizeof(valid_groups) / sizeof(valid_groups[0]); i++) {
        parse_ip6(addr, valid_groups[i]);
        assert(mcast_validate_group(addr, MCAST_SCOPE_SITE_LOCAL) == MCAST_OK);
    }

    // Invalid group IDs and malformed RFC 3306 / 3956 fields (including non-routable embedded prefixes).
    const char *bad_groups[] = {
        "ff35:0000::1",                       // SSM requires per-source state
        "ff04::",                             // zero group ID
        "ff15::",                             // zero group ID
        "ff35:0040:fd12:3456:789a::",         // zero 32-bit group ID
        "ff35:0140:fd12:3456:789a::1",        // non-zero reserved byte
        "ff35:0041:fd12:3456:789a::1",        // plen=65 > 64
        "ff35:0030:fd12:3456:789a:0001::1",   // non-zero bit past plen=48
        "ff35:0034:fd12:3456:789a:b100::1",   // non-zero nibble past plen=52
        "ff35:0040::1",                       // unspecified ::/64 prefix
        "ff35:0040:fe80::1",                  // link-local prefix in site-local multicast
        "ff35:0040:fec0::1",                  // deprecated site-local prefix
        "ff35:0040:ff02::1",                  // multicast prefix embedded in RFC 3306
        "ff35:0040:1000::1",                  // unassigned non-routable prefix
        "ff35:0006:fc00::1",                  // /6 spans link-local (fe80::/10) and multicast (ff00::/8)
        "ff75:0040:2001:db8:1234:5678::1",    // embedded RP riid=0
        "ff75:1140:2001:db8:1234:5678::1",    // embedded RP reserved upper nibble
        "ff75:0100::1",                       // embedded RP plen=0
        "ff75:0140:2001:db8:1234:5678::",     // embedded RP zero group ID
        "ff75:0140::1",                       // embedded RP resolves to loopback ::1
        "ff75:0140:fe80::1",                  // embedded RP resolves to link-local fe80::1
        "ff75:0140:fec0::1",                  // embedded RP resolves to deprecated site-local
        "ff75:0140:ff05::1",                  // embedded RP resolves to multicast
        "ff75:0106:fc00::1",                  // embedded RP /6 spans link-local and multicast
    };
    for (size_t i = 0; i < sizeof(bad_groups) / sizeof(bad_groups[0]); i++) {
        parse_ip6(addr, bad_groups[i]);
        assert(mcast_validate_group(addr, MCAST_SCOPE_SITE_LOCAL) == MCAST_ERR_BAD_GROUP);
    }

    // Tracker rejects unsafe joins and packets with org/global scopes under default site-local cap.
    struct mcast_tracker t;
    assert(mcast_tracker_init(&t, NULL) == MCAST_OK);
    mcast_set_enabled(&t, true);
    parse_ip6(addr, "ff02::fb");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    parse_ip6(addr, "ff03::1");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    parse_ip6(addr, "ff08::1");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    parse_ip6(addr, "ff0e::1");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    assert(mcast_get_stats(&t).join_rejected == 4);

    // Raising max_scope to GLOBAL allows ff08::1 and ff0e::1 while still blocking ff02/ff03/ff0f.
    struct mcast_config cfg = mcast_config_default();
    cfg.max_scope = MCAST_SCOPE_GLOBAL;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    parse_ip6(addr, "ff08::1");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_OK);
    parse_ip6(addr, "ff0e::1");
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, addr, 0, 5000, 0) == MCAST_OK);
    parse_ip6(addr, "ff02::1");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    parse_ip6(addr, "ff03::fc");
    assert(mcast_join(&t, MCAST_LINK_THREAD, addr, 0, 5000, 0) == MCAST_ERR_BAD_SCOPE);
    puts("PASS  safe scope restrictions, RFC 3306/3956 flags and prefix checks");
}

static void test_joins_leaves_expiry_and_clock(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.max_ttl_ms = 10000; // 10 s cap
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);

    uint8_t g1[16], g2[16];
    parse_ip6(g1, "ff35:0040:fd12:3456:789a::1");
    parse_ip6(g2, "ff04::42");

    // Invalid link and zero TTL rejected.
    assert(mcast_join(&t, MCAST_LINK_NONE, g1, 1, 1000, 0) == MCAST_ERR_INVALID_LINK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 1, 0, 0) == MCAST_ERR_INVALID_TTL);

    // Multi-listener joins on the same (link, group).
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 101, 2000, 1000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 102, 5000, 1000) == MCAST_OK);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 1000) == 2);
    assert(mcast_active_count(&t, MCAST_LINK_ETHERNET, 1000) == 0);
    assert(mcast_active_count(&t, MCAST_LINK_NONE, 1000) == 2);

    uint64_t delay = 0;
    assert(mcast_next_expiry_delay_ms(&t, 1000, &delay) && delay == 2000);
    assert(mcast_next_expiry_delay_ms(&t, 2500, &delay) && delay == 500);

    // Refreshing listener 101 extends its lifetime in place without duplicating the slot.
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 101, 4000, 2500) == MCAST_OK);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 2500) == 2);
    assert(mcast_get_stats(&t).joins == 2 && mcast_get_stats(&t).refreshes == 1);
    // Now 102 expires at 6000 (3500 ms left), 101 expires at 6500 (4000 ms left).
    assert(mcast_next_expiry_delay_ms(&t, 2500, &delay) && delay == 3500);

    // Listener 102 leaves explicitly; listener 101 keeps group active.
    assert(mcast_leave(&t, MCAST_LINK_THREAD, g1, 102, 3000) == MCAST_OK);
    assert(mcast_leave(&t, MCAST_LINK_THREAD, g1, 102, 3000) == MCAST_ERR_NOT_FOUND);
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 3000));
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 3000) == 1);

    // Exact millisecond expiry boundary for listener 101 (joined 2500 + 4000 = 6500).
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 6499));
    assert(mcast_next_expiry_delay_ms(&t, 6499, &delay) && delay == 1);
    assert(mcast_next_expiry_delay_ms(&t, 6500, &delay) && delay == 0);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 6500) == 0);
    assert(mcast_prune(&t, 6500) == 1);
    assert(!mcast_next_expiry_delay_ms(&t, 6500, &delay));
    assert(!mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 6500));

    // TTL above max_ttl_ms (10000) is clamped to 10000.
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g2, 0, 999999, 7000) == MCAST_OK);
    assert(mcast_next_expiry_delay_ms(&t, 7000, &delay) && delay == 10000);
    assert(mcast_has_listener(&t, MCAST_LINK_ETHERNET, g2, 16999));
    assert(!mcast_has_listener(&t, MCAST_LINK_ETHERNET, g2, 17000));

    // Clock regression does not resurrect expired entries or extend lifetimes.
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 1, 1000, 20000) == MCAST_OK);
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 20999));
    // Regress clock back to 10000 -> clamped to 20999, regression counted.
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 10000));
    assert(mcast_get_stats(&t).clock_regressions == 1);
    // Advance to 21000 -> expires normally.
    assert(!mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 21000));
    // Regress again after expiry -> still gone!
    assert(!mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 20500));
    assert(mcast_get_stats(&t).clock_regressions == 2);

    // Group leave and link clear isolation.
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 1, 5000, 30000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 2, 5000, 30000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g2, 1, 5000, 30000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g1, 1, 5000, 30000) == MCAST_OK);
    assert(mcast_leave_group(&t, MCAST_LINK_THREAD, g1, 30100) == 2);
    assert(!mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 30100));
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g2, 30100));
    assert(mcast_has_listener(&t, MCAST_LINK_ETHERNET, g1, 30100));

    assert(mcast_clear_link(&t, MCAST_LINK_THREAD, 30200) == 1);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 30200) == 0);
    assert(mcast_active_count(&t, MCAST_LINK_ETHERNET, 30200) == 1);
    assert(mcast_clear_link(&t, MCAST_LINK_NONE, 30300) == 1);
    assert(mcast_active_count(&t, MCAST_LINK_NONE, 30300) == 0);

    // Extreme uint64_t timestamps near UINT64_MAX must not overflow or wrap.
    struct mcast_tracker hi;
    assert(mcast_tracker_init(&hi, NULL) == MCAST_OK);
    uint64_t near_max = UINT64_MAX - 500u;
    assert(mcast_join(&hi, MCAST_LINK_THREAD, g1, 0, 1000, near_max) == MCAST_OK);
    assert(mcast_join(&hi, MCAST_LINK_THREAD, g2, 0, 400, near_max) == MCAST_OK);
    assert(mcast_has_listener(&hi, MCAST_LINK_THREAD, g1, UINT64_MAX));
    assert(!mcast_has_listener(&hi, MCAST_LINK_THREAD, g2, UINT64_MAX));
    assert(mcast_next_expiry_delay_ms(&hi, UINT64_MAX, &delay) && delay == 500);
    assert(mcast_get_stats(&hi).clock_regressions == 0);
    puts("PASS  joins, refreshes, multi-listener leaves, TTL clamping and clock safety");
}

static void test_bounded_capacity_and_fairness(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.max_listeners = 6;
    cfg.max_per_link = 4;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);

    uint8_t g[16];
    parse_ip6(g, "ff05::1");

    // Fill Thread to max_per_link (4).
    for (uint8_t i = 1; i <= 4; i++) {
        g[15] = i;
        assert(mcast_join(&t, MCAST_LINK_THREAD, g, 0, (uint32_t)(i * 1000u), 100) == MCAST_OK);
    }
    // 5th distinct Thread group rejected by per-link fairness cap.
    g[15] = 5;
    assert(mcast_join(&t, MCAST_LINK_THREAD, g, 0, 5000, 100) == MCAST_ERR_FULL);
    assert(mcast_get_stats(&t).listener_full == 1);

    // Refreshing an existing Thread entry still succeeds while at per-link cap.
    g[15] = 2;
    assert(mcast_join(&t, MCAST_LINK_THREAD, g, 0, 6000, 100) == MCAST_OK);

    // Ethernet is not starved by Thread being full; can fill remaining 2 total slots.
    g[15] = 10;
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g, 0, 5000, 100) == MCAST_OK);
    g[15] = 11;
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g, 0, 5000, 100) == MCAST_OK);

    // Total capacity (6) is now full; 3rd Ethernet group rejected.
    g[15] = 12;
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g, 0, 5000, 100) == MCAST_ERR_FULL);
    assert(mcast_get_stats(&t).listener_full == 2);

    // Once Thread group 1 expires at t=1100, slot is reclaimed automatically on join.
    g[15] = 12;
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g, 0, 5000, 1100) == MCAST_OK);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 1100) == 3);
    assert(mcast_active_count(&t, MCAST_LINK_ETHERNET, 1100) == 3);
    assert(mcast_get_stats(&t).expiries == 1);
    puts("PASS  bounded listener table, per-link fairness and expiry reclamation");
}

static void test_packet_validation_and_forwarding(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.has_mesh_local_prefix = true;
    const uint8_t ml_prefix[8] = {0xfd, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77};
    memcpy(cfg.mesh_local_prefix, ml_prefix, 8);
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);

    const char *group_str = "ff35:0040:fd12:3456:789a::1";
    const char *eth_src = "fd5a:33b4:1701:1::2";
    const char *thr_src = "fd5a:33b4:1701:2::cafe";
    uint8_t group[16];
    parse_ip6(group, group_str);
    assert(mcast_join(&t, MCAST_LINK_THREAD, group, 0, 30000, 0) == MCAST_OK);

    uint8_t pkt[1300];
    uint64_t decisions = 0;

    // Invalid link and malformed framing.
    size_t len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                                  (const uint8_t *)"hello", 5);
    assert(mcast_decide(&t, MCAST_LINK_NONE, pkt, len, 10).reason == MCAST_DENY_INVALID_LINK);
    decisions++;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, NULL, len, 10).reason == MCAST_DENY_MALFORMED);
    decisions++;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, 39, 10).reason == MCAST_DENY_MALFORMED);
    decisions++;
    pkt[0] = 0x45; // IPv4
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 10).reason == MCAST_DENY_MALFORMED);
    decisions++;
    pkt[0] = 0x60;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len - 1, 10).reason == MCAST_DENY_MALFORMED);
    decisions++;

    // Exact 1280-byte MTU allowed; 1281-byte packet denied.
    uint8_t big_payload[1232];
    memset(big_payload, 0x5a, sizeof(big_payload));
    size_t mtu_len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                                      big_payload, sizeof(big_payload));
    assert(mtu_len == 1280);
    struct mcast_decision d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, mtu_len, 10);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
    decisions++;

    uint8_t over_payload[1233];
    memset(over_payload, 0x5b, sizeof(over_payload));
    size_t over_len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                                       over_payload, sizeof(over_payload));
    assert(over_len == 1281);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, over_len, 10).reason == MCAST_DENY_MALFORMED);
    decisions++;

    // Source address restrictions (link-local, unspecified, loopback, multicast, v4-mapped,
    // deprecated site-local, unassigned, and configured Thread mesh-local prefix).
    const char *bad_srcs[] = {
        "::",
        "::1",
        "fe80::1",
        "fec0::1",
        "ff05::1",
        "::ffff:192.0.2.1",
        "1000::1",
        "fd11:2233:4455:6677::1234", // configured mesh-local prefix
    };
    for (size_t i = 0; i < sizeof(bad_srcs) / sizeof(bad_srcs[0]); i++) {
        len = build_udp_packet(pkt, sizeof(pkt), bad_srcs[i], group_str, 64, 5540, 5540,
                               (const uint8_t *)"src", 3);
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 20).reason == MCAST_DENY_BAD_SOURCE);
        decisions++;
    }

    // Global unicast source (2000::/3) is allowed.
    len = build_udp_packet(pkt, sizeof(pkt), "2001:db8::10", group_str, 64, 5540, 5540,
                           (const uint8_t *)"gua", 3);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 20);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
    decisions++;

    // Hop limit boundary: 0 and 1 denied, 2 allowed.
    len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 0, 5540, 5540,
                           (const uint8_t *)"hl", 2);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 30).reason == MCAST_DENY_HOP_LIMIT);
    decisions++;
    pkt[7] = 1;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 30).reason == MCAST_DENY_HOP_LIMIT);
    decisions++;
    pkt[7] = 2;
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 30);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
    decisions++;

    // Protocol checks: bad UDP fields rejected.
    len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 0,
                           (const uint8_t *)"p0", 2);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 40).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                           (const uint8_t *)"zck", 3);
    pkt[46] = 0; pkt[47] = 0; // zero IPv6 UDP checksum forbidden by RFC 8200
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 40).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    pkt[46] = 0x12;
    pkt[45]++; // mismatched UDP length
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 40).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;

    // Forbidden Next Headers (extension headers, fragments, TCP, No Next Header).
    const uint8_t bad_nh[] = {0, 6, 41, 43, 44, 50, 51, 59, 60};
    for (size_t i = 0; i < sizeof(bad_nh); i++) {
        len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                               (const uint8_t *)"nh", 2);
        pkt[6] = bad_nh[i];
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 40).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
    }

    // ICMPv6 Echo Request allowed; replies, errors, MLD, ND denied.
    len = build_icmp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 128, 0, 1, 1);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 50);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
    decisions++;
    const uint8_t bad_icmp[] = {1, 2, 3, 4, 129, 130, 131, 132, 133, 134, 135, 136, 137, 143};
    for (size_t i = 0; i < sizeof(bad_icmp); i++) {
        len = build_icmp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, bad_icmp[i], 0, 1, 2);
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 50).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
    }
    len = build_icmp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 128, 1, 1, 3);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 50).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;

    // Direction check: Thread listener does NOT permit Thread -> Ethernet forwarding.
    len = build_udp_packet(pkt, sizeof(pkt), thr_src, group_str, 64, 5540, 5540,
                           (const uint8_t *)"rev", 3);
    assert(mcast_decide(&t, MCAST_LINK_THREAD, pkt, len, 60).reason == MCAST_DENY_NO_LISTENER);
    decisions++;

    // Register Ethernet listener -> Thread -> Ethernet now allowed (and prior denial did NOT poison dedup!).
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, group, 0, 30000, 60) == MCAST_OK);
    d = mcast_decide(&t, MCAST_LINK_THREAD, pkt, len, 60);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_ETHERNET);
    decisions++;

    // Verify ICMPv6 opt-out config flag.
    struct mcast_tracker no_icmp;
    struct mcast_config cfg2 = mcast_config_default();
    cfg2.allow_icmp_echo = false;
    assert(mcast_tracker_init(&no_icmp, &cfg2) == MCAST_OK);
    mcast_set_enabled(&no_icmp, true);
    assert(mcast_join(&no_icmp, MCAST_LINK_THREAD, group, 0, 5000, 0) == MCAST_OK);
    len = build_icmp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 128, 0, 1, 1);
    assert(mcast_decide(&no_icmp, MCAST_LINK_ETHERNET, pkt, len, 0).reason == MCAST_DENY_BAD_PROTOCOL);

    struct mcast_stats st = mcast_get_stats(&t);
    assert(sum_decisions(&st) == decisions);
    assert(st.forwarded_to_thread == 4 && st.forwarded_to_ethernet == 1);
    puts("PASS  IPv6 framing, source scope, hop limit, protocol and direction checks");
}

static void test_dedup_loop_suppression_and_eviction(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.dedup_capacity = 4;
    cfg.dedup_window_ms = 2000;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);

    const char *group_str = "ff35:0040:fd12:3456:789a::7";
    const char *eth_src = "fd5a:33b4:1701:1::2";
    uint8_t group[16];
    parse_ip6(group, group_str);
    // Listeners on BOTH links to exercise cross-link loop suppression.
    assert(mcast_join(&t, MCAST_LINK_THREAD, group, 0, 60000, 0) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, group, 0, 60000, 0) == MCAST_OK);

    uint8_t pkt[80];
    size_t len = build_udp_packet(pkt, sizeof(pkt), eth_src, group_str, 64, 5540, 5540,
                                  (const uint8_t *)"matter-grp-1", 12);

    // 1. First arrival on Ethernet -> forwarded to Thread.
    struct mcast_decision d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 1000);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
    assert(mcast_dedup_count(&t, 1000) == 1);

    // 2. Same-link duplicate within window -> suppressed.
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 1500);
    assert(d.reason == MCAST_DENY_DUPLICATE && d.egress == MCAST_LINK_NONE);

    // 3. Cross-link reflection from Thread with decremented hop limit (64 -> 63),
    //    modified traffic class / flow label, and extra trailing Ethernet padding -> STILL suppressed!
    uint8_t reflected[80];
    memset(reflected, 0xee, sizeof(reflected));
    memcpy(reflected, pkt, len);
    reflected[0] = 0x6f; // version 6, traffic class changed
    reflected[1] = 0x12;
    reflected[2] = 0x34;
    reflected[3] = 0x56;
    reflected[7] = 63;   // hop limit decremented by peer router
    d = mcast_decide(&t, MCAST_LINK_THREAD, reflected, len + 12, 2500);
    assert(d.reason == MCAST_DENY_DUPLICATE);

    // 4. Fixed window: duplicate hits at 1500 and 2500 did NOT extend expiry past 3000.
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 2999).reason == MCAST_DENY_DUPLICATE);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 3000);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);

    // 5. 1-bit payload change with recomputed checksum is NOT falsely suppressed;
    //    before checksum update, the corrupted frame is rejected without poisoning dedup.
    pkt[len - 1] ^= 0x01;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 3001).reason == MCAST_DENY_BAD_PROTOCOL);
    set_udp_checksum(pkt, len - 40u);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 3001);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);

    // 6. Explicit dedup clear allows immediate resend.
    mcast_clear_dedup(&t);
    assert(mcast_dedup_count(&t, 3001) == 0);
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 3001);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);

    // 7. Bounded dedup eviction (capacity=4): fill 4 distinct packets, 5th evicts oldest (#0).
    mcast_clear_dedup(&t);
    uint8_t burst[5][64];
    size_t blen[5];
    for (uint8_t i = 0; i < 5; i++) {
        uint8_t body[4] = {'m', 's', 'g', i};
        blen[i] = build_udp_packet(burst[i], sizeof(burst[i]), eth_src, group_str, 64, 5540, 5540, body, 4);
    }
    for (uint8_t i = 0; i < 4; i++) {
        d = mcast_decide(&t, MCAST_LINK_ETHERNET, burst[i], blen[i], 5000u + i);
        assert(d.reason == MCAST_ALLOW);
    }
    assert(mcast_dedup_count(&t, 5004) == 4);
    assert(mcast_get_stats(&t).dedup_evictions == 0);

    // 5th distinct packet succeeds and evicts burst[0] (oldest seen_ms = 5000).
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, burst[4], blen[4], 5004);
    assert(d.reason == MCAST_ALLOW);
    assert(mcast_dedup_count(&t, 5004) == 4);
    assert(mcast_get_stats(&t).dedup_evictions == 1);

    // burst[1..4] are still suppressed; burst[0] was evicted so it can forward again.
    for (uint8_t i = 1; i < 5; i++) {
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, burst[i], blen[i], 5010).reason == MCAST_DENY_DUPLICATE);
    }
    d = mcast_decide(&t, MCAST_LINK_ETHERNET, burst[0], blen[0], 5010);
    assert(d.reason == MCAST_ALLOW);
    assert(mcast_get_stats(&t).dedup_evictions == 2);
    puts("PASS  duplicate suppression, cross-link loop blocking and bounded eviction");
}

static void test_deterministic_soak_cycles(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.max_listeners = 8;
    cfg.max_per_link = 4;
    cfg.dedup_capacity = 8;
    cfg.dedup_window_ms = 1000;
    cfg.max_ttl_ms = 5000;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);

    uint8_t group[16];
    parse_ip6(group, "ff35:0040:fd12:3456:789a::1");
    uint8_t pkt[64];
    uint64_t now = 0;
    uint64_t decisions = 0;

    for (unsigned cycle = 0; cycle < 100; cycle++) {
        // Thread device joins for 3000 ms, Ethernet controller sends a group command + 2 MPL retries.
        assert(mcast_join(&t, MCAST_LINK_THREAD, group, 1, 3000, now) == MCAST_OK);
        uint8_t body[4] = {(uint8_t)(cycle >> 8), (uint8_t)cycle, 0xaa, 0x55};
        size_t len = build_udp_packet(pkt, sizeof(pkt), "fd5a:33b4:1701:1::2",
                                      "ff35:0040:fd12:3456:789a::1", 64, 5540, 5540, body, 4);
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, now).reason == MCAST_ALLOW);
        decisions++;
        // Retransmission 100 ms later is suppressed.
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, now + 100).reason == MCAST_DENY_DUPLICATE);
        decisions++;
        // Reflection on Thread with HL-1 at +200 ms is also suppressed (and Ethernet has no listener).
        pkt[7] = 63;
        assert(mcast_decide(&t, MCAST_LINK_THREAD, pkt, len, now + 200).reason == MCAST_DENY_NO_LISTENER);
        decisions++;
        pkt[7] = 64;

        // Every 5th cycle simulates a Thread link flap; otherwise let natural expiry happen.
        if (cycle % 5 == 0) {
            assert(mcast_clear_link(&t, MCAST_LINK_THREAD, now + 500) == 1);
            assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, now + 500).reason == MCAST_DENY_NO_LISTENER);
            decisions++;
            now += 1500;
        } else {
            now += 3000;
            assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, now).reason == MCAST_DENY_NO_LISTENER);
            decisions++;
        }

        assert(mcast_active_count(&t, MCAST_LINK_NONE, now) <= cfg.max_listeners);
        assert(mcast_dedup_count(&t, now) <= cfg.dedup_capacity);
    }

    struct mcast_stats st = mcast_get_stats(&t);
    assert(sum_decisions(&st) == decisions);
    assert(st.forwarded_to_thread == 100);
    assert(st.denied_duplicate == 100);
    assert(st.leaves == 20);
    assert(st.expiries == 80);
    puts("PASS  100-cycle deterministic soak with exact counter conservation");
}

static void test_omr_ingress(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    uint8_t pkt[64], group[16], omr[16];
    parse_ip6(omr, "fd00:2::");
    parse_ip6(group, "ff15::abcd");
    cfg.has_omr_prefix = true;
    memcpy(cfg.omr_prefix, omr, 8);
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);
    assert(mcast_join(&t, MCAST_LINK_THREAD, group, 1, 1000, 0) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, group, 1, 1000, 0) == MCAST_OK);
    size_t n = build_udp_packet(pkt, sizeof(pkt), "fd00:2::1", "ff15::abcd", 64, 5540, 5540, NULL, 0);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, n, 1).reason == MCAST_DENY_BAD_SOURCE);
    assert(mcast_decide(&t, MCAST_LINK_THREAD, pkt, n, 2).reason == MCAST_ALLOW);
    parse_ip6(pkt + 8, "fd00:1::3");
    assert(mcast_decide(&t, MCAST_LINK_THREAD, pkt, n, 3).reason == MCAST_DENY_BAD_SOURCE);
    // Changing IPv6 source without updating UDP checksum fails pseudo-header check.
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, n, 4).reason == MCAST_DENY_BAD_PROTOCOL);
    n = build_udp_packet(pkt, sizeof(pkt), "fd00:1::2", "ff15::abcd", 64, 5540, 5540, NULL, 0);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, n, 4).reason == MCAST_ALLOW);
}

static void test_shorten_ttl(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.max_ttl_ms = 20000;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);

    uint8_t g1[16], g2[16];
    parse_ip6(g1, "ff35:0040:fd12:3456:789a::1");
    parse_ip6(g2, "ff04::77");

    // Invalid args and absent entries fail cleanly without creating listeners.
    assert(mcast_shorten_ttl(NULL, MCAST_LINK_ETHERNET, g1, 1, 1000, 0) == MCAST_ERR_INVALID_ARG);
    assert(mcast_shorten_ttl(&t, MCAST_LINK_NONE, g1, 1, 1000, 0) == MCAST_ERR_INVALID_LINK);
    assert(mcast_shorten_ttl(&t, MCAST_LINK_ETHERNET, g1, 1, 1000, 0) == MCAST_ERR_NOT_FOUND);
    assert(mcast_shorten_group_ttl(&t, MCAST_LINK_ETHERNET, g1, 1000, 0) == 0);
    assert(mcast_active_count(&t, MCAST_LINK_NONE, 0) == 0);

    // Join two Ethernet subscribers and one Thread subscriber in g1.
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g1, 10, 10000, 1000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g1, 20, 1500, 1000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 30, 10000, 1000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g2, 10, 10000, 1000) == MCAST_OK);

    // At t=2000: id 10 has 9000 ms left, id 20 has 500 ms left.
    // Shortening group TTL on Ethernet to 2000 ms caps id 10 to 2000 ms,
    // does NOT extend id 20 (stays 500 ms), and does NOT affect Thread or g2.
    assert(mcast_shorten_group_ttl(&t, MCAST_LINK_ETHERNET, g1, 2000, 2000) == 2);
    uint64_t delay = 0;
    assert(mcast_next_expiry_delay_ms(&t, 2000, &delay) && delay == 500);
    assert(mcast_active_count(&t, MCAST_LINK_ETHERNET, 2499) == 3);
    assert(mcast_active_count(&t, MCAST_LINK_ETHERNET, 2500) == 2); // id 20 expired
    assert(mcast_has_listener(&t, MCAST_LINK_ETHERNET, g1, 3999));
    assert(!mcast_has_listener(&t, MCAST_LINK_ETHERNET, g1, 4000)); // id 10 expired at 2000+2000
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 4000));    // Thread untouched
    assert(mcast_has_listener(&t, MCAST_LINK_ETHERNET, g2, 4000));  // g2 untouched

    // Shortening an already-expired entry returns NOT_FOUND.
    assert(mcast_shorten_ttl(&t, MCAST_LINK_ETHERNET, g1, 10, 500, 4000) == MCAST_ERR_NOT_FOUND);

    // max_remaining_ms == 0 removes immediately and counts a leave.
    struct mcast_stats before = mcast_get_stats(&t);
    assert(mcast_shorten_ttl(&t, MCAST_LINK_ETHERNET, g2, 10, 0, 4000) == MCAST_OK);
    assert(!mcast_has_listener(&t, MCAST_LINK_ETHERNET, g2, 4000));
    assert(mcast_get_stats(&t).leaves == before.leaves + 1);
    assert(mcast_get_stats(&t).joins == before.joins);
    assert(mcast_get_stats(&t).refreshes == before.refreshes);

    // Group shorten with 0 removes all listeners for that group on that link only.
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g1, 1, 5000, 5000) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_ETHERNET, g1, 2, 5000, 5000) == MCAST_OK);
    assert(mcast_shorten_group_ttl(&t, MCAST_LINK_ETHERNET, g1, 0, 5100) == 2);
    assert(!mcast_has_listener(&t, MCAST_LINK_ETHERNET, g1, 5100));
    assert(mcast_has_listener(&t, MCAST_LINK_THREAD, g1, 5100));
    puts("PASS  TTL shortening without creating or extending entries");
}

static void test_rejected_calls_do_not_mutate_clock_or_age(void)
{
    struct mcast_tracker t;
    assert(mcast_tracker_init(&t, NULL) == MCAST_OK);

    uint8_t good[16], bad_scope[16], bad_prefix[16], pkt[64];
    parse_ip6(good, "ff35:0040:fd12:3456:789a::1");
    parse_ip6(bad_scope, "ff02::fb");
    parse_ip6(bad_prefix, "ff35:0040:fe80::1");
    size_t len = build_udp_packet(pkt, sizeof(pkt), "fd5a:33b4:1701:1::2",
                                  "ff35:0040:fd12:3456:789a::1", 64, 5540, 5540,
                                  (const uint8_t *)"age", 3);

    // Invalid and disabled calls on a fresh tracker must not seed last_now_ms.
    assert(!t.has_time);
    assert(mcast_join(&t, MCAST_LINK_NONE, good, 0, 5000, 999999) == MCAST_ERR_INVALID_LINK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, good, 0, 0, 999999) == MCAST_ERR_INVALID_TTL);
    assert(mcast_join(&t, MCAST_LINK_THREAD, bad_scope, 0, 5000, 999999) == MCAST_ERR_BAD_SCOPE);
    assert(mcast_join(&t, MCAST_LINK_THREAD, bad_prefix, 0, 5000, 999999) == MCAST_ERR_BAD_GROUP);
    assert(mcast_leave(&t, MCAST_LINK_NONE, good, 0, 999999) == MCAST_ERR_INVALID_LINK);
    assert(mcast_leave_group(&t, MCAST_LINK_NONE, good, 999999) == 0);
    assert(mcast_shorten_ttl(&t, MCAST_LINK_NONE, good, 0, 1000, 999999) == MCAST_ERR_INVALID_LINK);
    assert(mcast_shorten_group_ttl(&t, MCAST_LINK_NONE, good, 1000, 999999) == 0);
    assert(mcast_clear_link(&t, (enum mcast_link)99, 999999) == 0);
    assert(!mcast_has_listener(&t, MCAST_LINK_NONE, good, 999999));
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 999999).reason == MCAST_DENY_DISABLED);
    assert(!t.has_time && t.last_now_ms == 0);

    // A normal join at t=100 succeeds with zero clock regressions.
    assert(mcast_join(&t, MCAST_LINK_THREAD, good, 0, 5000, 100) == MCAST_OK);
    assert(t.has_time && t.last_now_ms == 100);
    assert(mcast_get_stats(&t).clock_regressions == 0);

    // Invalid or disabled calls past expiry (t=10000) must not advance the clock or prune
    // entries ahead of an adapter's own expire/prune pass.
    assert(mcast_join(&t, MCAST_LINK_NONE, good, 0, 5000, 10000) == MCAST_ERR_INVALID_LINK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, good, 0, 0, 10000) == MCAST_ERR_INVALID_TTL);
    assert(mcast_join(&t, MCAST_LINK_THREAD, bad_prefix, 0, 5000, 10000) == MCAST_ERR_BAD_GROUP);
    assert(mcast_leave(&t, MCAST_LINK_NONE, good, 0, 10000) == MCAST_ERR_INVALID_LINK);
    assert(mcast_leave_group(&t, MCAST_LINK_NONE, good, 10000) == 0);
    assert(mcast_shorten_ttl(&t, MCAST_LINK_NONE, good, 0, 1000, 10000) == MCAST_ERR_INVALID_LINK);
    assert(mcast_shorten_group_ttl(&t, MCAST_LINK_NONE, good, 1000, 10000) == 0);
    assert(mcast_clear_link(&t, (enum mcast_link)99, 10000) == 0);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, len, 10000).reason == MCAST_DENY_DISABLED);

    mcast_set_enabled(&t, true);
    assert(mcast_decide(&t, MCAST_LINK_NONE, pkt, len, 10000).reason == MCAST_DENY_INVALID_LINK);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, NULL, len, 10000).reason == MCAST_DENY_MALFORMED);
    assert(t.last_now_ms == 100);
    assert(mcast_get_stats(&t).expiries == 0);
    assert(mcast_active_count(&t, MCAST_LINK_THREAD, 5099) == 1);

    // Enabled packet with bad RFC 3306 prefix is denied as MCAST_DENY_BAD_GROUP.
    size_t bad_len = build_udp_packet(pkt, sizeof(pkt), "fd5a:33b4:1701:1::2",
                                      "ff35:0040:fe80::1", 64, 5540, 5540,
                                      (const uint8_t *)"bad", 3);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, bad_len, 200).reason == MCAST_DENY_BAD_GROUP);
    assert(t.last_now_ms == 200);
    assert(mcast_prune(&t, 5100) == 1);
    assert(mcast_get_stats(&t).expiries == 1);
    puts("PASS  rejected and disabled calls preserve clock and expiry attribution");
}

static void test_checksum_verification(void)
{
    struct mcast_tracker t;
    struct mcast_config cfg = mcast_config_default();
    cfg.dedup_capacity = 4;
    cfg.dedup_window_ms = 5000;
    assert(mcast_tracker_init(&t, &cfg) == MCAST_OK);
    mcast_set_enabled(&t, true);

    const char *g1_str = "ff35:0040:fd12:3456:789a::1";
    const char *g2_str = "ff35:0040:fd12:3456:789a::2";
    const char *src_str = "fd5a:33b4:1701:1::2";
    uint8_t g1[16], g2[16];
    parse_ip6(g1, g1_str);
    parse_ip6(g2, g2_str);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g1, 1, 60000, 0) == MCAST_OK);
    assert(mcast_join(&t, MCAST_LINK_THREAD, g2, 1, 60000, 0) == MCAST_OK);

    uint8_t pkt[1320];
    uint8_t data[1232];
    for (size_t i = 0; i < sizeof(data); i++) {
        data[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
    }

    uint64_t decisions = 0;
    uint64_t now = 100;

    // 1. Even and odd UDP payload lengths (including 0, 1, 2, 3, 1231, 1232=MTU)
    //    with exact heap-sized buffers so ASan catches any 1-byte odd-length over-read.
    const size_t lens[] = { 0u, 1u, 2u, 3u, 5u, 1231u, 1232u };
    for (size_t i = 0; i < sizeof(lens) / sizeof(lens[0]); i++) {
        size_t dlen = lens[i];
        size_t wire = 40u + 8u + dlen;
        uint8_t *exact = malloc(wire);
        assert(exact != NULL);
        size_t built = build_udp_packet(exact, wire, src_str, g1_str, 64,
                                        (uint16_t)(5500u + i), 5540, data, dlen);
        assert(built == wire);

        // Corrupt checksum first -> denied, must NOT poison dedup.
        exact[47] ^= 0x01u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
        exact[47] ^= 0x01u;

        // Corrupt last payload byte (especially odd trailing byte) -> denied.
        if (dlen > 0) {
            exact[wire - 1u] ^= 0x80u;
            assert(mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now).reason == MCAST_DENY_BAD_PROTOCOL);
            decisions++;
            exact[wire - 1u] ^= 0x80u;
        }

        // Valid checksum -> allowed.
        struct mcast_decision d = mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now);
        assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
        decisions++;

        // For odd payloads with a non-zero last byte, a checksum computed as if
        // the trailing byte were placed in the low octet (instead of high << 8)
        // MUST be rejected.
        if ((dlen & 1u) != 0u && exact[wire - 1u] != 0u) {
            mcast_clear_dedup(&t);
            uint32_t bad_sum = 0;
            for (size_t b = 0; b < 16u; b += 2u) {
                bad_sum += ((uint32_t)exact[8u + b] << 8) | exact[9u + b];
                bad_sum += ((uint32_t)exact[24u + b] << 8) | exact[25u + b];
            }
            size_t plen = wire - 40u;
            bad_sum += (uint32_t)plen + 17u;
            exact[46] = 0;
            exact[47] = 0;
            for (size_t b = 0; b + 1u < plen; b += 2u) {
                bad_sum += ((uint32_t)exact[40u + b] << 8) | exact[41u + b];
            }
            bad_sum += (uint32_t)exact[wire - 1u]; // buggy low-octet placement
            while (bad_sum >> 16) bad_sum = (bad_sum & 0xffffu) + (bad_sum >> 16);
            uint16_t bad_ck = (uint16_t)(~bad_sum & 0xffffu);
            if (bad_ck == 0u) bad_ck = 0xffffu;
            exact[46] = (uint8_t)(bad_ck >> 8);
            exact[47] = (uint8_t)(bad_ck & 0xffu);
            assert(mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now).reason ==
                   MCAST_DENY_BAD_PROTOCOL);
            decisions++;
        }

        free(exact);
        mcast_clear_dedup(&t);
        now += 10;
    }

    // 2. Even and odd ICMPv6 Echo Request payload lengths with exact heap-sized buffers.
    for (size_t i = 0; i < sizeof(lens) / sizeof(lens[0]); i++) {
        size_t dlen = lens[i];
        size_t wire = 40u + 8u + dlen;
        uint8_t *exact = malloc(wire);
        assert(exact != NULL);
        size_t built = build_icmp_packet_data(exact, wire, src_str, g1_str, 64, 128, 0,
                                              (uint16_t)(0x1200u + i), (uint16_t)(i + 1u),
                                              data, dlen);
        assert(built == wire);

        // Corrupt ICMPv6 checksum -> denied, must NOT poison dedup.
        exact[42] ^= 0x01u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
        exact[42] ^= 0x01u;

        // Corrupt last byte (odd trailing byte for odd lengths) -> denied.
        if (dlen > 0) {
            exact[wire - 1u] ^= 0x01u;
            assert(mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now).reason == MCAST_DENY_BAD_PROTOCOL);
            decisions++;
            exact[wire - 1u] ^= 0x01u;
        }

        struct mcast_decision d = mcast_decide(&t, MCAST_LINK_ETHERNET, exact, wire, now);
        assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_THREAD);
        decisions++;

        free(exact);
        mcast_clear_dedup(&t);
        now += 10;
    }

    // 3. Trailing link-layer padding (non-zero bytes past IPv6 payload_len) for BOTH
    //    even and odd payload lengths on UDP and ICMPv6.
    const size_t pad_lens[] = { 1u, 2u, 3u, 4u, 1231u, 1232u };
    for (size_t i = 0; i < sizeof(pad_lens) / sizeof(pad_lens[0]); i++) {
        size_t dlen = pad_lens[i];
        memset(pkt, 0xee, sizeof(pkt)); // non-zero padding right after wire_len
        size_t wire = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64,
                                       (uint16_t)(6000u + i), 5540, data, dlen);
        assert(wire + 16u <= sizeof(pkt));
        memset(pkt + wire, 0xa5, 16u);
        // Valid padded UDP packet -> allowed (padding excluded from checksum).
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 16u, now).reason == MCAST_ALLOW);
        decisions++;
        // Modifying only trailing padding is suppressed as duplicate (still valid checksum).
        pkt[wire] = 0x5a;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 16u, now).reason == MCAST_DENY_DUPLICATE);
        decisions++;
        // Corrupting a byte inside IPv6 payload fails checksum even with padding present.
        pkt[40] ^= 0x01u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 16u, now).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
        mcast_clear_dedup(&t);

        // Same check for padded ICMPv6 Echo Request (even & odd).
        memset(pkt, 0xdd, sizeof(pkt));
        wire = build_icmp_packet_data(pkt, sizeof(pkt), src_str, g1_str, 64, 128, 0,
                                      (uint16_t)(0x2200u + i), 1, data, dlen);
        memset(pkt + wire, 0xc3, 15u);
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 15u, now).reason == MCAST_ALLOW);
        decisions++;
        pkt[wire] = 0x3c;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 15u, now).reason == MCAST_DENY_DUPLICATE);
        decisions++;
        pkt[44] ^= 0x01u; // flip Echo ID bit
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, wire + 15u, now).reason == MCAST_DENY_BAD_PROTOCOL);
        decisions++;
        mcast_clear_dedup(&t);
        now += 10;
    }

    // 4. Pseudo-header coverage and non-pseudo-header field invariance (UDP & ICMPv6).
    size_t ulen = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64, 5540, 5540,
                                   (const uint8_t *)"hdr", 3);
    // Flip 1 bit in source (still valid ULA) -> checksum mismatch.
    pkt[23] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    pkt[23] ^= 0x01u;
    // Change destination to another joined group g2 -> checksum mismatch.
    memcpy(pkt + 24, g2, 16u);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    memcpy(pkt + 24, g1, 16u);
    // Change Traffic Class / Flow Label / Hop Limit (excluded from pseudo-header) -> allowed.
    pkt[0] = 0x6a; pkt[1] = 0xbc; pkt[2] = 0xde; pkt[3] = 0xf1; pkt[7] = 2u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_ALLOW);
    decisions++;
    mcast_clear_dedup(&t);

    size_t ilen = build_icmp_packet_data(pkt, sizeof(pkt), src_str, g1_str, 64, 128, 0,
                                         0x3333, 0x4444, (const uint8_t *)"ping!", 5);
    pkt[23] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    pkt[23] ^= 0x01u;
    memcpy(pkt + 24, g2, 16u);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    memcpy(pkt + 24, g1, 16u);
    pkt[0] = 0x65; pkt[1] = 0x11; pkt[2] = 0x22; pkt[3] = 0x33; pkt[7] = 5u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now).reason == MCAST_ALLOW);
    decisions++;
    mcast_clear_dedup(&t);

    // 5. RFC 8200 UDP 0xFFFF checksum edge case: craft a UDP packet whose raw
    //    one's-complement checksum is 0x0000 -> 0xFFFF MUST be allowed, 0x0000 MUST be denied.
    uint8_t zero_word[2] = { 0, 0 };
    ulen = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64, 5540, 5540, zero_word, 2);
    // Probe checksum with data word = 0x0000, then set data word = probe so sum folds to 0xFFFF.
    pkt[46] = 0; pkt[47] = 0;
    uint16_t probe = compute_ip6_checksum(pkt + 8, pkt + 24, 17u, pkt + 40, 10u);
    pkt[48] = (uint8_t)(probe >> 8);
    pkt[49] = (uint8_t)(probe & 0xffu);
    assert(compute_ip6_checksum(pkt + 8, pkt + 24, 17u, pkt + 40, 10u) == 0u);
    // Transmitting 0x0000 in UDP checksum field is forbidden by RFC 8200 Section 8.1.
    pkt[46] = 0x00u; pkt[47] = 0x00u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    // Transmitting 0xFFFF is required and accepted.
    pkt[46] = 0xffu; pkt[47] = 0xffu;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_ALLOW);
    decisions++;
    // 0xFFFF on a packet whose sum is NOT 0xFFFF must be rejected.
    pkt[49] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    mcast_clear_dedup(&t);

    // 6. RFC 4443 ICMPv6 0x0000 checksum edge case: craft an ICMPv6 Echo Request
    //    whose computed checksum is literally 0x0000 -> MUST be allowed, 1-bit flip denied.
    ilen = build_icmp_packet_data(pkt, sizeof(pkt), src_str, g1_str, 64, 128, 0, 0x1111, 0, NULL, 0);
    pkt[42] = 0; pkt[43] = 0;
    pkt[46] = 0; pkt[47] = 0;
    uint16_t icmp_probe = compute_ip6_checksum(pkt + 8, pkt + 24, 58u, pkt + 40, 8u);
    pkt[46] = (uint8_t)(icmp_probe >> 8);
    pkt[47] = (uint8_t)(icmp_probe & 0xffu);
    set_icmp_checksum(pkt, 8u);
    assert(pkt[42] == 0x00u && pkt[43] == 0x00u);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now).reason == MCAST_ALLOW);
    decisions++;
    pkt[45] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    mcast_clear_dedup(&t);

    // 7. Malformed L4 headers: truncated UDP/ICMPv6 (payload_len < 8) and mismatched udp_len.
    const uint16_t short_lens[] = { 0u, 1u, 7u };
    for (size_t i = 0; i < sizeof(short_lens) / sizeof(short_lens[0]); i++) {
        memset(pkt, 0, 64u);
        pkt[0] = 0x60;
        pkt[4] = 0;
        pkt[5] = (uint8_t)short_lens[i];
        pkt[6] = 17u;
        pkt[7] = 64u;
        parse_ip6(pkt + 8, src_str);
        memcpy(pkt + 24, g1, 16u);
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, 40u + short_lens[i], now).reason ==
               MCAST_DENY_BAD_PROTOCOL);
        decisions++;

        pkt[6] = 58u;
        if (short_lens[i] > 0) pkt[40] = 128u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, 40u + short_lens[i], now).reason ==
               MCAST_DENY_BAD_PROTOCOL);
        decisions++;
    }
    // Mismatched UDP length even with recomputed checksum over IPv6 payload_len -> denied.
    ulen = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64, 5540, 5540,
                            (const uint8_t *)"mismatch", 8);
    pkt[45] = 12u; // udp_len=12 != payload_len=16
    set_udp_checksum(pkt, 16u);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    // Truncated wire buffer (pkt_len < 40 + payload_len) -> MCAST_DENY_MALFORMED before checksum.
    ulen = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64, 5540, 5540,
                            (const uint8_t *)"trunc", 5);
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen - 1u, now).reason == MCAST_DENY_MALFORMED);
    decisions++;

    // 8. Dedup non-poisoning under single bad packet AND flood of bad-checksum packets.
    mcast_clear_dedup(&t);
    assert(mcast_dedup_count(&t, now) == 0);

    // 8a. Bad-checksum UDP arrives before valid UDP -> valid UDP is still forwarded.
    ulen = build_udp_packet(pkt, sizeof(pkt), src_str, g1_str, 64, 5540, 5540,
                            (const uint8_t *)"nopoison", 8);
    pkt[46] ^= 0xffu;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    assert(mcast_dedup_count(&t, now) == 0);
    pkt[46] ^= 0xffu;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now).reason == MCAST_ALLOW);
    decisions++;
    assert(mcast_dedup_count(&t, now) == 1);

    // 8b. Bad-checksum copy of already-forwarded packet is rejected as BAD_PROTOCOL, not DUPLICATE.
    pkt[47] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now + 1u).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    pkt[47] ^= 0x01u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ulen, now + 1u).reason == MCAST_DENY_DUPLICATE);
    decisions++;

    // 8c. Bad-checksum ICMPv6 arrives before valid ICMPv6 -> valid ICMPv6 is still forwarded.
    ilen = build_icmp_packet_data(pkt, sizeof(pkt), src_str, g1_str, 64, 128, 0,
                                  0x7777, 1, (const uint8_t *)"echo", 4);
    pkt[43] ^= 0x55u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now + 2u).reason == MCAST_DENY_BAD_PROTOCOL);
    decisions++;
    assert(mcast_dedup_count(&t, now + 2u) == 1);
    pkt[43] ^= 0x55u;
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now + 2u).reason == MCAST_ALLOW);
    decisions++;
    assert(mcast_dedup_count(&t, now + 2u) == 2);

    // 8d. Flood of bad-checksum UDP & ICMPv6 packets (2x dedup_capacity) cannot evict valid entries.
    uint32_t evictions_before = mcast_get_stats(&t).dedup_evictions;
    for (uint8_t k = 0; k < 8u; k++) {
        uint8_t flood_body[3] = { 'f', 'l', k };
        uint8_t fpkt[64];
        size_t flen = build_udp_packet(fpkt, sizeof(fpkt), src_str, g1_str, 64,
                                       (uint16_t)(7000u + k), 5540, flood_body, sizeof(flood_body));
        fpkt[46] ^= 0x01u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, fpkt, flen, now + 3u + k).reason ==
               MCAST_DENY_BAD_PROTOCOL);
        decisions++;

        flen = build_icmp_packet_data(fpkt, sizeof(fpkt), src_str, g1_str, 64, 128, 0,
                                      0x8000u, k, flood_body, sizeof(flood_body));
        fpkt[42] ^= 0x01u;
        assert(mcast_decide(&t, MCAST_LINK_ETHERNET, fpkt, flen, now + 3u + k).reason ==
               MCAST_DENY_BAD_PROTOCOL);
        decisions++;
    }
    assert(mcast_dedup_count(&t, now + 20u) == 2);
    assert(mcast_get_stats(&t).dedup_evictions == evictions_before);
    // Previously forwarded valid UDP and ICMPv6 packets remain suppressed.
    assert(mcast_decide(&t, MCAST_LINK_ETHERNET, pkt, ilen, now + 20u).reason == MCAST_DENY_DUPLICATE);
    decisions++;

    struct mcast_stats st = mcast_get_stats(&t);
    assert(sum_decisions(&st) == decisions);
    puts("PASS  IPv6 UDP/ICMPv6 checksum verification, odd/even, padding and dedup non-poisoning");
}

int main(void)
{
    test_init_and_fail_closed();
    test_omr_ingress();
    test_scope_and_group_restrictions();
    test_joins_leaves_expiry_and_clock();
    test_shorten_ttl();
    test_rejected_calls_do_not_mutate_clock_or_age();
    test_bounded_capacity_and_fairness();
    test_packet_validation_and_forwarding();
    test_checksum_verification();
    test_dedup_loop_suppression_and_eviction();
    test_deterministic_soak_cycles();
    puts("PASS  all M4 multicast listener and scoped forwarding tests");
    return 0;
}
