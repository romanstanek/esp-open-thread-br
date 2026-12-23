#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "mld.h"
#include "mcast_fixture.h"
#include "thread_listeners.h"

static void parse_ip6(uint8_t out[16], const char *text)
{
    assert(inet_pton(AF_INET6, text, out) == 1);
}

static void write_be16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)(v & 0xffu);
}

static uint64_t sum_mld_calls(const struct mld_stats *s)
{
    return (uint64_t)s->packets_accepted +
           s->rejected_wrong_link +
           s->rejected_malformed +
           s->rejected_hop_limit +
           s->rejected_router_alert +
           s->rejected_source +
           s->rejected_dest +
           s->rejected_checksum +
           s->rejected_unsupported +
           s->rejected_too_many_records;
}

struct mldv2_rec_spec {
    uint8_t type;
    uint8_t aux_words;
    const char *group;
    uint16_t num_sources;
    const char *const *sources;
};

static size_t wrap_ip6_mld(uint8_t *buf, size_t cap, const char *src_str, const char *dst_str,
                           uint8_t hop_limit, const uint8_t *hbh, size_t hbh_len,
                           const uint8_t *icmp, size_t icmp_len, bool fix_checksum)
{
    size_t payload_len = hbh_len + icmp_len;
    size_t total = 40u + payload_len;
    assert(total <= cap);
    memset(buf, 0, total);
    buf[0] = 0x60;
    write_be16(buf + 4, (uint16_t)payload_len);
    buf[6] = hbh_len > 0 ? 0u : 58u;
    buf[7] = hop_limit;
    parse_ip6(buf + 8, src_str);
    parse_ip6(buf + 24, dst_str);

    if (hbh_len > 0) memcpy(buf + 40, hbh, hbh_len);
    uint8_t *icmp_dst = buf + 40 + hbh_len;
    memcpy(icmp_dst, icmp, icmp_len);
    if (fix_checksum && icmp_len >= 4u) {
        icmp_dst[2] = 0;
        icmp_dst[3] = 0;
        uint16_t ck = mld_icmpv6_checksum(buf + 8, buf + 24, icmp_dst, icmp_len);
        write_be16(icmp_dst + 2, ck);
    }
    return total;
}

static const uint8_t DEFAULT_HBH_RA[8] = {
    58u, 0u,      // Next Header = ICMPv6, Hdr Ext Len = 0 (8 bytes)
    5u, 2u, 0, 0, // Router Alert (MLD = 0x0000)
    1u, 0u,       // PadN len=0
};

static size_t build_mldv2_report(uint8_t *buf, size_t cap, const char *src_str,
                                 const struct mldv2_rec_spec *recs, size_t count)
{
    uint8_t icmp[1450];
    size_t pos = 8u;
    memset(icmp, 0, pos);
    icmp[0] = 143u; // MLDv2 Report
    icmp[1] = 0u;
    write_be16(icmp + 6, (uint16_t)count);

    for (size_t i = 0; i < count; i++) {
        size_t rec_len = 20u + (size_t)recs[i].num_sources * 16u + (size_t)recs[i].aux_words * 4u;
        assert(pos + rec_len <= sizeof(icmp));
        memset(icmp + pos, 0, rec_len);
        icmp[pos] = recs[i].type;
        icmp[pos + 1] = recs[i].aux_words;
        write_be16(icmp + pos + 2, recs[i].num_sources);
        parse_ip6(icmp + pos + 4, recs[i].group);
        for (uint16_t s = 0; s < recs[i].num_sources; s++) {
            parse_ip6(icmp + pos + 20u + (size_t)s * 16u, recs[i].sources[s]);
        }
        for (size_t a = 0; a < (size_t)recs[i].aux_words * 4u; a++) {
            icmp[pos + 20u + (size_t)recs[i].num_sources * 16u + a] = (uint8_t)(0xa0u + (a & 0x0fu));
        }
        pos += rec_len;
    }

    return wrap_ip6_mld(buf, cap, src_str, "ff02::16", 1u,
                        DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), icmp, pos, true);
}

static size_t build_mldv1_msg(uint8_t *buf, size_t cap, uint8_t type,
                              const char *src_str, const char *dst_str, const char *group_str)
{
    uint8_t icmp[24];
    memset(icmp, 0, sizeof(icmp));
    icmp[0] = type;
    icmp[1] = 0u;
    parse_ip6(icmp + 8, group_str);
    return wrap_ip6_mld(buf, cap, src_str, dst_str, 1u,
                        DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), icmp, sizeof(icmp), true);
}

static size_t build_mldv2_query(uint8_t *buf, size_t cap, const char *src_str, const char *dst_str,
                                const char *group_str, uint16_t num_sources,
                                const char *const *sources)
{
    uint8_t icmp[256];
    size_t len = 28u + (size_t)num_sources * 16u;
    assert(len <= sizeof(icmp));
    memset(icmp, 0, len);
    icmp[0] = 130u; // MLD Query
    icmp[1] = 0u;
    write_be16(icmp + 4, 10000u); // Max Response Code
    parse_ip6(icmp + 8, group_str);
    icmp[24] = 2u;   // QRV = 2
    icmp[25] = 125u; // QQIC = 125 s
    write_be16(icmp + 26, num_sources);
    for (uint16_t i = 0; i < num_sources; i++) {
        parse_ip6(icmp + 28u + (size_t)i * 16u, sources[i]);
    }
    return wrap_ip6_mld(buf, cap, src_str, dst_str, 1u,
                        DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), icmp, len, true);
}

static size_t build_udp_packet(uint8_t *buf, size_t cap, const char *src, const char *dst,
                               uint8_t hop_limit, const uint8_t *data, size_t data_len)
{
    size_t payload_len = 8u + data_len;
    size_t total = 40u + payload_len;
    assert(total <= cap);
    memset(buf, 0, total);
    buf[0] = 0x60;
    write_be16(buf + 4, (uint16_t)payload_len);
    buf[6] = 17u;
    buf[7] = hop_limit;
    parse_ip6(buf + 8, src);
    parse_ip6(buf + 24, dst);
    write_be16(buf + 40, 5540u);
    write_be16(buf + 42, 5540u);
    write_be16(buf + 44, (uint16_t)payload_len);
    if (data_len > 0) memcpy(buf + 48, data, data_len);
    set_udp_checksum(buf, payload_len);
    return total;
}

static void test_init_fail_closed_and_default_disabled(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_config cfg;
    struct mld_result res;
    uint8_t pkt[128], group[16];
    parse_ip6(group, "ff35:0040:fd12:3456:789a::1");

    const struct mldv2_rec_spec rec = { .type = 4u, .group = "ff35:0040:fd12:3456:789a::1" };
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1u);

    // Invalid init arguments leave snooper zeroed and fail-closed.
    assert(mld_init(NULL, NULL) == MLD_ERR_INVALID_ARG);
    cfg = mld_config_default();
    cfg.membership_ttl_ms = 0;
    assert(mld_init(&mld, &cfg) == MLD_ERR_INVALID_ARG);
    assert(!mld.initialized);

    cfg = mld_config_default();
    cfg.max_records_per_packet = 0;
    assert(mld_init(&mld, &cfg) == MLD_ERR_INVALID_ARG);
    cfg.max_records_per_packet = MLD_MAX_RECORDS_PER_PACKET + 1u;
    assert(mld_init(&mld, &cfg) == MLD_ERR_INVALID_ARG);

    // Uninitialized snooper or tracker rejected cleanly.
    memset(&mld, 0, sizeof(mld));
    memset(&tracker, 0, sizeof(tracker));
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_INVALID_ARG);
    assert(res.status == MLD_ERR_INVALID_ARG);

    assert(mld_init(&mld, NULL) == MLD_OK);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_INVALID_ARG);

    // Initialize tracker with defaults: forwarding MUST remain disabled even after MLD join!
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    assert(!mcast_is_enabled(&tracker));

    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 1000, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V2_REPORT && res.records_total == 1 && res.joins_applied == 1);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group, 1000));
    assert(!mcast_is_enabled(&tracker));

    uint8_t udp[64];
    size_t ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:2::cafe",
                                   "ff35:0040:fd12:3456:789a::1", 64, (const uint8_t *)"m4", 2);
    struct mcast_decision d = mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 1000);
    assert(d.egress == MCAST_LINK_NONE && d.reason == MCAST_DENY_DISABLED);

    // Once explicitly enabled, Thread -> Ethernet forwards to the MLD-learned Ethernet listener.
    mcast_set_enabled(&tracker, true);
    d = mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 1000);
    assert(d.egress == MCAST_LINK_ETHERNET && d.reason == MCAST_ALLOW);

    // Listener ID helper properties.
    uint8_t unspec[16] = {0}, ll1[16], ll2[16];
    parse_ip6(ll1, "fe80::1");
    parse_ip6(ll2, "fe80::2");
    assert(mld_listener_id(NULL) == 0);
    assert(mld_listener_id(unspec) == 0);
    assert(mld_listener_id(ll1) != 0);
    assert(mld_listener_id(ll2) != 0);
    assert(mld_listener_id(ll1) != mld_listener_id(ll2));

    for (int s = MLD_OK; s <= MLD_ERR_TOO_MANY_RECORDS + 1; s++) {
        assert(mld_status_str((enum mld_status)s) != NULL);
    }
    for (int k = MLD_MSG_NONE; k <= MLD_MSG_V2_REPORT + 1; k++) {
        assert(mld_msg_kind_str((enum mld_msg_kind)k) != NULL);
    }
    puts("PASS  MLD init fail-closed, default-disabled forwarding and helper invariants");
}

static void test_cross_link_isolation(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_result res;
    assert(mld_init(&mld, NULL) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    mcast_set_enabled(&tracker, true);

    const char *grp_str = "ff35:0040:fd12:3456:789a::5";
    uint8_t grp[16];
    parse_ip6(grp, grp_str);

    // Pre-register a Thread listener so we can prove cross-link MLD never disturbs it.
    assert(mcast_join(&tracker, MCAST_LINK_THREAD, grp, 77, 10000, 1000) == MCAST_OK);

    uint8_t v2_join[128], v2_leave[128], v1_join[128], v1_done[128], query[128];
    const struct mldv2_rec_spec jspec = { .type = 4u, .group = grp_str };
    const struct mldv2_rec_spec lspec = { .type = 3u, .group = grp_str };
    size_t jlen = build_mldv2_report(v2_join, sizeof(v2_join), "fe80::10", &jspec, 1u);
    size_t llen = build_mldv2_report(v2_leave, sizeof(v2_leave), "fe80::10", &lspec, 1u);
    size_t v1j_len = build_mldv1_msg(v1_join, sizeof(v1_join), 131u, "fe80::10", grp_str, grp_str);
    size_t v1d_len = build_mldv1_msg(v1_done, sizeof(v1_done), 132u, "fe80::10", "ff02::2", grp_str);
    size_t qlen = build_mldv2_query(query, sizeof(query), "fe80::ff", "ff02::1", "::", 0, NULL);

    // Every MLD packet arriving on Thread, NONE, or invalid link enum MUST fail with WRONG_LINK
    // and leave tracker clock, listeners and stats completely untouched.
    const enum mcast_link bad_links[] = { MCAST_LINK_THREAD, MCAST_LINK_NONE, (enum mcast_link)99 };
    for (size_t i = 0; i < sizeof(bad_links) / sizeof(bad_links[0]); i++) {
        // Use a far-future timestamp (999999) to verify rejected cross-link input does NOT
        // advance the tracker's clock or expire existing entries!
        assert(mld_process_packet(&mld, &tracker, bad_links[i], v2_join, jlen, 999999, &res) ==
               MLD_ERR_WRONG_LINK);
        assert(res.status == MLD_ERR_WRONG_LINK && res.joins_applied == 0);
        assert(mld_process_packet(&mld, &tracker, bad_links[i], v1_join, v1j_len, 999999, NULL) ==
               MLD_ERR_WRONG_LINK);
        assert(mld_process_packet(&mld, &tracker, bad_links[i], v1_done, v1d_len, 999999, NULL) ==
               MLD_ERR_WRONG_LINK);
        assert(mld_process_packet(&mld, &tracker, bad_links[i], query, qlen, 999999, NULL) ==
               MLD_ERR_WRONG_LINK);
    }

    assert(!mld.has_querier);
    assert(tracker.last_now_ms == 1000);
    assert(mcast_has_listener(&tracker, MCAST_LINK_THREAD, grp, 1500));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 1500));

    // Now accept Ethernet MLDv2 join: only Ethernet listener is added.
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, v2_join, jlen, 2000, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 2000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_THREAD, grp, 2000));

    // Ethernet MLDv2 leave removes Ethernet listener ONLY; Thread listener remains intact.
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, v2_leave, llen, 2500, &res) == MLD_OK);
    assert(res.leaves_applied == 1);
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 2500));
    assert(mcast_has_listener(&tracker, MCAST_LINK_THREAD, grp, 2500));

    // Ethernet-only listener enables Thread->Ethernet, NEVER Ethernet->Thread.
    assert(mcast_clear_link(&tracker, MCAST_LINK_THREAD, 2600) == 1);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, v2_join, jlen, 2600, NULL) == MLD_OK);

    uint8_t udp[64];
    size_t ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:1::2", grp_str, 64,
                                   (const uint8_t *)"dir", 3);
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, udp, ulen, 2600).reason ==
           MCAST_DENY_NO_LISTENER);
    struct mcast_decision d = mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 2600);
    assert(d.reason == MCAST_ALLOW && d.egress == MCAST_LINK_ETHERNET);

    // Raw MLD control packets MUST NEVER be forwarded by mcast_decide on either link.
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, v2_join, jlen, 2700).egress == MCAST_LINK_NONE);
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, v2_join, jlen, 2700).egress == MCAST_LINK_NONE);
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, v1_join, v1j_len, 2700).egress == MCAST_LINK_NONE);
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, v1_done, v1d_len, 2700).egress == MCAST_LINK_NONE);
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, query, qlen, 2700).egress == MCAST_LINK_NONE);

    struct mld_stats st = mld_get_stats(&mld);
    assert(st.rejected_wrong_link == 12);
    assert(st.packets_accepted == 3);
    assert(sum_mld_calls(&st) == 15);
    puts("PASS  cross-link MLD rejection, direction isolation and control-plane non-forwarding");
}

static void test_mldv2_multi_record_and_multi_host(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_result res;
    assert(mld_init(&mld, NULL) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    mcast_set_enabled(&tracker, true);

    const char *src_list[] = { "fd5a:33b4:1701:2::10", "fd5a:33b4:1701:2::11" };
    // Real-world MLDv2 Report mixing link-local, realm-local, SSM, global, unknown,
    // BLOCK_OLD, empty ALLOW_NEW, aux data, and valid Matter/admin-local groups.
    const struct mldv2_rec_spec mixed[] = {
        { .type = 4u, .aux_words = 0, .group = "ff02::fb" },                         // link-local -> ignored
        { .type = 4u, .aux_words = 1, .group = "ff02::1:ff00:1234" },                // solicited-node + aux -> ignored
        { .type = 4u, .aux_words = 0, .group = "ff03::1" },                          // realm-local -> ignored
        { .type = 1u, .aux_words = 0, .group = "ff35:0000::1", .num_sources = 1, .sources = src_list }, // SSM -> ignored
        { .type = 4u, .aux_words = 0, .group = "ff0e::1" },                          // global > site-local -> ignored
        { .type = 4u, .aux_words = 2, .group = "ff35:0040:fd12:3456:789a::1" },      // valid Matter + aux -> JOIN
        { .type = 2u, .aux_words = 0, .group = "ff04::42", .num_sources = 1, .sources = src_list }, // IS_EXCLUDE -> JOIN
        { .type = 1u, .aux_words = 0, .group = "ff05::55", .num_sources = 2, .sources = src_list }, // IS_INCLUDE(N>0) -> JOIN
        { .type = 5u, .aux_words = 0, .group = "ff05::66", .num_sources = 1, .sources = src_list }, // ALLOW_NEW(N>0) -> JOIN
        { .type = 5u, .aux_words = 0, .group = "ff05::77", .num_sources = 0 },       // ALLOW_NEW(0) -> ignored
        { .type = 6u, .aux_words = 0, .group = "ff35:0040:fd12:3456:789a::1", .num_sources = 1, .sources = src_list }, // BLOCK_OLD -> ignored
        { .type = 99u, .aux_words = 1, .group = "ff05::88" },                        // unknown type -> ignored
    };

    uint8_t pkt[1024];
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", mixed, sizeof(mixed) / sizeof(mixed[0]));
    // Append trailing non-zero Ethernet frame padding beyond IPv6 wire length -> tolerated!
    assert(len + 16u <= sizeof(pkt));
    memset(pkt + len, 0xee, 16u);

    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len + 16u, 1000, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V2_REPORT);
    assert(res.records_total == 12);
    assert(res.joins_applied == 4);
    assert(res.leaves_applied == 0);
    assert(res.groups_ignored == 8);
    assert(!res.query_needed);

    uint8_t g_matter[16], g_admin[16], g_in[16], g_allow[16], g_ll[16], g_noop[16];
    parse_ip6(g_matter, "ff35:0040:fd12:3456:789a::1");
    parse_ip6(g_admin, "ff04::42");
    parse_ip6(g_in, "ff05::55");
    parse_ip6(g_allow, "ff05::66");
    parse_ip6(g_ll, "ff02::fb");
    parse_ip6(g_noop, "ff05::77");

    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_matter, 1000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_admin, 1000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_in, 1000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_allow, 1000));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_ll, 1000));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_noop, 1000));
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 1000) == 4);

    // Second Ethernet host (fe80::2) joins the same Matter group.
    const struct mldv2_rec_spec join_m = { .type = 4u, .group = "ff35:0040:fd12:3456:789a::1" };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::2", &join_m, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 2000, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 2000) == 5);

    // Host 1 leaves (CHANGE_TO_INCLUDE with 0 sources): Host 2 keeps Matter group active!
    const struct mldv2_rec_spec leave_m = { .type = 3u, .group = "ff35:0040:fd12:3456:789a::1" };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &leave_m, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3000, &res) == MLD_OK);
    assert(res.leaves_applied == 1);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_matter, 3000));

    uint8_t udp[64];
    size_t ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:2::cafe",
                                   "ff35:0040:fd12:3456:789a::1", 64, (const uint8_t *)"still", 5);
    // Corrupted UDP checksum is denied without poisoning dedup; valid packet then forwards.
    udp[47] ^= 0x01u;
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 3000).reason == MCAST_DENY_BAD_PROTOCOL);
    assert(mcast_dedup_count(&tracker, 3000) == 0);
    udp[47] ^= 0x01u;
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 3000).reason == MCAST_ALLOW);

    // Unspecified :: leave cannot remove Host 2's per-host entry!
    len = build_mldv2_report(pkt, sizeof(pkt), "::", &leave_m, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3100, &res) == MLD_OK);
    assert(res.leaves_applied == 0);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_matter, 3100));

    // Host 2 leaves via MODE_IS_INCLUDE(0): now Matter group has zero Ethernet listeners.
    const struct mldv2_rec_spec is_in_empty = { .type = 1u, .group = "ff35:0040:fd12:3456:789a::1" };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::2", &is_in_empty, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3200, &res) == MLD_OK);
    assert(res.leaves_applied == 1);
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g_matter, 3200));

    ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:2::cafe",
                            "ff35:0040:fd12:3456:789a::1", 64, (const uint8_t *)"xtill", 5);
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, udp, ulen, 3200).reason == MCAST_DENY_NO_LISTENER);

    // Empty MLDv2 Report (0 records) is valid and harmless.
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::3", NULL, 0u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3300, &res) == MLD_OK);
    assert(res.records_total == 0 && res.joins_applied == 0 && res.leaves_applied == 0);

    // Multi-option Hop-by-Hop header (hdr_ext_len = 1 -> 16 bytes: Pad1, PadN, unknown opt, RA).
    const uint8_t custom_hbh[16] = {
        58u, 1u,            // Next=ICMPv6, 16 bytes
        0u,                 // Pad1
        1u, 1u, 0u,         // PadN (3 bytes)
        0x1eu, 2u, 0xaa, 0xbb, // unknown option (4 bytes)
        5u, 2u, 0u, 0u,     // Router Alert MLD (4 bytes)
        1u, 0u,             // PadN (2 bytes)
    };
    uint8_t icmp_v2[28];
    memset(icmp_v2, 0, sizeof(icmp_v2));
    icmp_v2[0] = 143u;
    write_be16(icmp_v2 + 6, 1u);
    icmp_v2[8] = 4u;
    parse_ip6(icmp_v2 + 12, "ff04::99");
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::4", "ff02::16", 1u,
                       custom_hbh, sizeof(custom_hbh), icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3400, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    uint8_t g99[16];
    parse_ip6(g99, "ff04::99");
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g99, 3400));
    puts("PASS  MLDv2 multi-record, aux data, per-host leave and custom Hop-by-Hop");
}

static void test_mldv1_grace_aggregate_and_queries(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_result res;
    struct mld_config cfg = mld_config_default();
    cfg.membership_ttl_ms = 10000;
    cfg.leave_grace_ms = 2000;
    assert(mld_init(&mld, &cfg) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);

    const char *grp_str = "ff05::100";
    uint8_t grp[16], pkt[128];
    parse_ip6(grp, grp_str);

    // MLDv1 Report joins group on Ethernet.
    size_t len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", grp_str, grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 1000, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V1_REPORT && res.joins_applied == 1);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 1000));

    // MLDv1 Done shortens group TTL to leave_grace_ms (2000 ms) and sets query_needed.
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::2", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 2000, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V1_DONE && res.leaves_applied == 1);
    assert(res.query_needed && memcmp(res.query_group, grp, 16) == 0);
    // Still active during LLQT grace window [2000, 4000), expires at 4000!
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 3999));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 4000));

    // If another host answers the Group-Specific Query before LLQT expires, group stays active!
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", grp_str, grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 5000, NULL) == MLD_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::2", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 6000, &res) == MLD_OK);
    assert(res.query_needed);
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::2", grp_str, grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 6500, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 9000));

    // MLDv1 Done NEVER extends an entry whose remaining TTL is already shorter than leave_grace_ms.
    assert(mcast_clear_link(&tracker, MCAST_LINK_ETHERNET, 10000) >= 1);
    assert(mcast_join(&tracker, MCAST_LINK_ETHERNET, grp, mld_listener_id((uint8_t[16]){
        0xfe, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1}), 500, 10000) == MCAST_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::2", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 10100, &res) == MLD_OK);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 10499));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 10500));

    // MLDv1 Done with leave_grace_ms == 0 removes immediately without query_needed.
    cfg.leave_grace_ms = 0;
    assert(mld_init(&mld, &cfg) == MLD_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", grp_str, grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 11000, NULL) == MLD_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::2", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 11100, &res) == MLD_OK);
    assert(res.leaves_applied == 1 && !res.query_needed);
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 11100));

    // Aggregate mode (track_per_host = false): two hosts share listener_id = 0, and leave uses LLQT.
    cfg = mld_config_default();
    cfg.track_per_host = false;
    cfg.membership_ttl_ms = 10000;
    cfg.leave_grace_ms = 1500;
    assert(mld_init(&mld, &cfg) == MLD_OK);
    const struct mldv2_rec_spec jspec = { .type = 4u, .group = grp_str };
    const struct mldv2_rec_spec lspec = { .type = 3u, .group = grp_str };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &jspec, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 12000, NULL) == MLD_OK);
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::2", &jspec, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 12100, NULL) == MLD_OK);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 12100) == 1); // single aggregate slot
    // Unspecified :: leave in aggregate mode is ignored (cannot cut off real hosts).
    len = build_mldv2_report(pkt, sizeof(pkt), "::", &lspec, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 12150, &res) == MLD_OK);
    assert(res.leaves_applied == 0 && res.groups_ignored == 1 && !res.query_needed);
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &lspec, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 12200, &res) == MLD_OK);
    assert(res.leaves_applied == 1 && res.query_needed);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 13699));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, grp, 13700));

    // Valid MLDv1 Report and Done for link-local ff02::fb are ignored cleanly (never tracked).
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", "ff02::fb", "ff02::fb");
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 13800, &res) == MLD_OK);
    assert(res.joins_applied == 0 && res.groups_ignored == 1);
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::2", "ff02::fb");
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 13850, &res) == MLD_OK);
    assert(res.leaves_applied == 0 && res.groups_ignored == 1 && !res.query_needed);

    // Queries (MLDv1 General, MLDv2 General, MLDv2 Group-Specific) record querier and never add listeners.
    size_t qlen = build_mldv1_msg(pkt, sizeof(pkt), 130u, "fe80::abcd", "ff02::1", "::");
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, qlen, 14000, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V1_QUERY && mld.has_querier && mld.querier_last_seen_ms == 14000);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 14000) == 0);

    const char *qsrcs[] = { "fd5a:33b4:1701:2::1" };
    qlen = build_mldv2_query(pkt, sizeof(pkt), "fe80::bcde", grp_str, grp_str, 1u, qsrcs);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, qlen, 14500, &res) == MLD_OK);
    assert(res.kind == MLD_MSG_V2_QUERY && mld.has_querier && mld.querier_last_seen_ms == 14500);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 14500) == 0);

    mld_reset_querier(&mld);
    assert(!mld.has_querier && mld.querier_last_seen_ms == 0);
    puts("PASS  MLDv1 report/done LLQT grace, aggregate mode and MLDv1/v2 queries");
}

static void test_invalid_and_adversarial_inputs(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_result res;
    assert(mld_init(&mld, NULL) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);

    const char *grp_str = "ff35:0040:fd12:3456:789a::1";
    uint8_t grp[16], pkt[1600];
    parse_ip6(grp, grp_str);
    uint64_t calls = 0;

    // 1. Malformed IPv6 framing.
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, NULL, 64, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    memset(pkt, 0, 64);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, 39, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    pkt[0] = 0x45; // IPv4
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, 64, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    pkt[0] = 0x60;
    write_be16(pkt + 4, 0u); // payload_len == 0
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, 64, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    write_be16(pkt + 4, 40u); // wire_len 80 > pkt_len 64
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, 64, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    write_be16(pkt + 4, (uint16_t)(MLD_MAX_PACKET_LEN - 40u + 1u)); // 1501 > MLD_MAX_PACKET_LEN
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, sizeof(pkt), 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;

    // 2. Bad Hop Limit (must be 1).
    const struct mldv2_rec_spec rec = { .type = 4u, .group = grp_str };
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1u);
    const uint8_t bad_hl[] = { 0u, 2u, 64u, 255u };
    for (size_t i = 0; i < sizeof(bad_hl); i++) {
        pkt[7] = bad_hl[i];
        assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
               MLD_ERR_BAD_HOP_LIMIT);
        calls++;
    }

    // 3. Hop-by-Hop & Router Alert violations.
    uint8_t icmp_v2[28];
    memset(icmp_v2, 0, sizeof(icmp_v2));
    icmp_v2[0] = 143u;
    write_be16(icmp_v2 + 6, 1u);
    icmp_v2[8] = 4u;
    parse_ip6(icmp_v2 + 12, grp_str);

    // Direct Next Header = 58 (no HBH / Router Alert).
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, NULL, 0, icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_NO_ROUTER_ALERT);
    calls++;

    // HBH with only PadN (no Router Alert).
    const uint8_t hbh_no_ra[8] = { 58u, 0u, 1u, 4u, 0, 0, 0, 0 };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_no_ra, sizeof(hbh_no_ra),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_NO_ROUTER_ALERT);
    calls++;

    // HBH with wrong Router Alert value (0x0001 RSVP).
    const uint8_t hbh_rsvp[8] = { 58u, 0u, 5u, 2u, 0x00u, 0x01u, 1u, 0u };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_rsvp, sizeof(hbh_rsvp),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_NO_ROUTER_ALERT);
    calls++;

    // HBH with wrong Router Alert length (opt_len = 3).
    const uint8_t hbh_bad_ra_len[8] = { 58u, 0u, 5u, 3u, 0, 0, 0, 0 };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_bad_ra_len, sizeof(hbh_bad_ra_len),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_NO_ROUTER_ALERT);
    calls++;

    // HBH with duplicate Router Alert options (RFC 2711 Section 2.1).
    const uint8_t hbh_dup_ra[16] = {
        58u, 1u, 5u, 2u, 0, 0, 5u, 2u, 0, 0, 1u, 4u, 0, 0, 0, 0,
    };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_dup_ra, sizeof(hbh_dup_ra),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_NO_ROUTER_ALERT);
    calls++;

    // HBH with truncated TLV running past HBH end.
    const uint8_t hbh_trunc_tlv[8] = { 58u, 0u, 1u, 10u, 0, 0, 0, 0 };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_trunc_tlv, sizeof(hbh_trunc_tlv),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;

    // HBH declaring hdr_ext_len larger than payload_len.
    const uint8_t hbh_overflow[8] = { 58u, 10u, 5u, 2u, 0, 0, 1u, 0u };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_overflow, sizeof(hbh_overflow),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;

    // HBH followed by Fragment header (44) or UDP (17) rejected.
    const uint8_t hbh_frag[8] = { 44u, 0u, 5u, 2u, 0, 0, 1u, 0u };
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, hbh_frag, sizeof(hbh_frag),
                       icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_UNSUPPORTED_TYPE);
    calls++;

    // 4. Bad ICMPv6 checksum.
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1u);
    pkt[len - 1] ^= 0x01u; // flip 1 bit in group ID
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_CHECKSUM);
    calls++;

    // 5. Bad source addresses (GUA, ULA, ::1, multicast, fec0::1, and :: on Done/Query).
    const char *bad_srcs[] = {
        "2001:db8::1", "fd5a:33b4:1701:1::2", "::1", "ff02::1", "fec0::1", "fe7f::1",
    };
    for (size_t i = 0; i < sizeof(bad_srcs) / sizeof(bad_srcs[0]); i++) {
        len = build_mldv2_report(pkt, sizeof(pkt), bad_srcs[i], &rec, 1u);
        assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
               MLD_ERR_BAD_SOURCE);
        calls++;
    }
    // RFC 3590: :: forbidden on MLDv1 Done and Queries.
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "::", "ff02::2", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_SOURCE);
    calls++;
    len = build_mldv2_query(pkt, sizeof(pkt), "::", "ff02::1", "::", 0, NULL);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_SOURCE);
    calls++;

    // 6. Bad destination addresses.
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::1", 1u,
                       DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", "ff02::16", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", "2001:db8::1", "2001:db8::1");
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;
    len = build_mldv1_msg(pkt, sizeof(pkt), 132u, "fe80::1", "ff02::16", grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;
    len = build_mldv2_query(pkt, sizeof(pkt), "fe80::1", "ff02::2", "::", 0, NULL);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;
    len = build_mldv2_query(pkt, sizeof(pkt), "fe80::1", "ff02::1", grp_str, 0, NULL);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_BAD_DEST);
    calls++;

    // 7. Unsupported ICMPv6 types and non-zero code.
    const uint8_t bad_types[] = { 128u, 133u, 134u, 135u, 136u };
    for (size_t i = 0; i < sizeof(bad_types); i++) {
        uint8_t msg[24];
        memset(msg, 0, sizeof(msg));
        msg[0] = bad_types[i];
        len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u,
                           DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), msg, sizeof(msg), true);
        assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
               MLD_ERR_UNSUPPORTED_TYPE);
        calls++;
    }
    icmp_v2[1] = 1u; // non-zero code
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u,
                       DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), icmp_v2, sizeof(icmp_v2), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_UNSUPPORTED_TYPE);
    calls++;
    icmp_v2[1] = 0u;

    // 8. MLDv2 too many records cap.
    uint8_t huge_icmp[8];
    memset(huge_icmp, 0, sizeof(huge_icmp));
    huge_icmp[0] = 143u;
    write_be16(huge_icmp + 6, MLD_MAX_RECORDS_PER_PACKET + 1u);
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u,
                       DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), huge_icmp, sizeof(huge_icmp), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_TOO_MANY_RECORDS);
    calls++;

    // 9. Atomic pre-validation: Record 1 is valid join for grp_str, Record 2 is truncated/overflow.
    //    tracker MUST remain empty after rejection!
    uint8_t bad_multi[8 + 20 + 20];
    memset(bad_multi, 0, sizeof(bad_multi));
    bad_multi[0] = 143u;
    write_be16(bad_multi + 6, 2u);
    bad_multi[8] = 4u;
    parse_ip6(bad_multi + 12, grp_str);
    // Record 2 claims 0xffff sources (overflow/truncation attack).
    bad_multi[28] = 4u;
    write_be16(bad_multi + 30, 0xffffu);
    parse_ip6(bad_multi + 32, "ff04::2");
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u,
                       DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), bad_multi, sizeof(bad_multi), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    assert(mcast_active_count(&tracker, MCAST_LINK_NONE, 100) == 0);

    // Trailing unparsed bytes inside ICMPv6 payload rejected atomically.
    uint8_t trailing_icmp[32];
    memset(trailing_icmp, 0, sizeof(trailing_icmp));
    trailing_icmp[0] = 143u;
    write_be16(trailing_icmp + 6, 1u);
    trailing_icmp[8] = 4u;
    parse_ip6(trailing_icmp + 12, grp_str);
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u,
                       DEFAULT_HBH_RA, sizeof(DEFAULT_HBH_RA), trailing_icmp, sizeof(trailing_icmp), true);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;
    assert(mcast_active_count(&tracker, MCAST_LINK_NONE, 100) == 0);

    // MLDv2 General Query with non-zero sources rejected.
    const char *qsrc[] = { "fd5a:33b4:1701:2::1" };
    len = build_mldv2_query(pkt, sizeof(pkt), "fe80::1", "ff02::1", "::", 1u, qsrc);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;

    // MLDv2 Specific Query with non-multicast group rejected.
    len = build_mldv2_query(pkt, sizeof(pkt), "fe80::1", "2001:db8::1", "2001:db8::1", 0, NULL);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) ==
           MLD_ERR_MALFORMED);
    calls++;

    // Verify zero tracker mutations across all invalid inputs!
    assert(mcast_active_count(&tracker, MCAST_LINK_NONE, 100) == 0);
    assert(!tracker.has_time);
    struct mld_stats st = mld_get_stats(&mld);
    assert(st.packets_accepted == 0);
    assert(sum_mld_calls(&st) == calls);

    // Verify optional config flags: disable MLDv1, disallow :: on Reports, relax RA/checksum.
    struct mld_config strict = mld_config_default();
    strict.accept_mldv1 = false;
    strict.allow_unspecified_report_src = false;
    assert(mld_init(&mld, &strict) == MLD_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 131u, "fe80::1", grp_str, grp_str);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, NULL) ==
           MLD_ERR_UNSUPPORTED_TYPE);
    len = build_mldv2_report(pkt, sizeof(pkt), "::", &rec, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, NULL) ==
           MLD_ERR_BAD_SOURCE);

    struct mld_config relaxed = mld_config_default();
    relaxed.require_router_alert = false;
    relaxed.verify_checksum = false;
    assert(mld_init(&mld, &relaxed) == MLD_OK);
    len = wrap_ip6_mld(pkt, sizeof(pkt), "fe80::1", "ff02::16", 1u, NULL, 0,
                       icmp_v2, sizeof(icmp_v2), false);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 100, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    puts("PASS  invalid, malformed, spoofed and adversarial MLD inputs rejected atomically");
}

static void test_expiry_capacity_clock_and_soak(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_result res;

    struct mcast_config tcfg = mcast_config_default();
    tcfg.max_listeners = 6;
    tcfg.max_per_link = 3;
    tcfg.max_ttl_ms = 5000; // tracker clamps MLD's 260s MALI down to 5000 ms!
    assert(mcast_tracker_init(&tracker, &tcfg) == MCAST_OK);
    mcast_set_enabled(&tracker, true);

    assert(mld_init(&mld, NULL) == MLD_OK);

    // Fill Ethernet link to max_per_link (3) via MLDv2.
    const struct mldv2_rec_spec fill3[] = {
        { .type = 4u, .group = "ff05::1" },
        { .type = 4u, .group = "ff05::2" },
        { .type = 4u, .group = "ff05::3" },
    };
    uint8_t pkt[256];
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", fill3, 3u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 1000, &res) == MLD_OK);
    assert(res.joins_applied == 3 && res.tracker_full == 0);

    // At t=3000, Ethernet is full: single MLDv2 packet refreshes ff05::2, fails ff05::4 (full),
    // leaves ff05::1, and then joins ff05::5 into the newly freed slot!
    const struct mldv2_rec_spec mixed_full[] = {
        { .type = 4u, .group = "ff05::2" }, // refresh in place -> OK
        { .type = 4u, .group = "ff05::4" }, // full -> tracker_full++
        { .type = 3u, .group = "ff05::1" }, // leave -> frees slot!
        { .type = 4u, .group = "ff05::5" }, // now succeeds!
    };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", mixed_full, 4u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 3000, &res) == MLD_OK);
    assert(res.joins_applied == 2 && res.tracker_full == 1 && res.leaves_applied == 1);

    uint8_t g1[16], g2[16], g3[16], g4[16], g5[16];
    parse_ip6(g1, "ff05::1");
    parse_ip6(g2, "ff05::2");
    parse_ip6(g3, "ff05::3");
    parse_ip6(g4, "ff05::4");
    parse_ip6(g5, "ff05::5");

    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g1, 3000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g2, 3000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g3, 3000));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g4, 3000));
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g5, 3000));

    // Exact expiry of ff05::3 (joined at 1000 + clamped 5000 = 6000).
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g3, 5999));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g3, 6000));

    // Late leave for already-expired ff05::3 is harmless (leaves_applied == 0, does not add).
    const struct mldv2_rec_spec late_leave = { .type = 3u, .group = "ff05::3" };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &late_leave, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 6000, &res) == MLD_OK);
    assert(res.leaves_applied == 0);
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g3, 6000));

    // Expiry freed a slot: ff05::4 now succeeds at t=6000!
    const struct mldv2_rec_spec join4 = { .type = 4u, .group = "ff05::4" };
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &join4, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 6000, &res) == MLD_OK);
    assert(res.joins_applied == 1 && res.tracker_full == 0);
    assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g4, 6000));

    // Clock regression during MLD update does not resurrect expired ff05::3!
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &late_leave, 1u);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 2000, &res) == MLD_OK);
    assert(!mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, g3, 2000));
    assert(mcast_get_stats(&tracker).clock_regressions >= 1);

    // Near-UINT64_MAX timestamps do not overflow.
    struct mcast_tracker hi;
    struct mld_snooper hi_mld;
    struct mld_config hi_cfg = mld_config_default();
    hi_cfg.membership_ttl_ms = 1000;
    assert(mcast_tracker_init(&hi, NULL) == MCAST_OK);
    assert(mld_init(&hi_mld, &hi_cfg) == MLD_OK);
    uint64_t near_max = UINT64_MAX - 400u;
    len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &join4, 1u);
    assert(mld_process_packet(&hi_mld, &hi, MCAST_LINK_ETHERNET, pkt, len, near_max, &res) == MLD_OK);
    assert(res.joins_applied == 1);
    assert(mcast_has_listener(&hi, MCAST_LINK_ETHERNET, g4, UINT64_MAX));

    // 50-cycle deterministic soak: Ethernet MLDv2 joins -> Thread UDP forwards -> dedup ->
    // expiry or MLDv1 Done grace -> Thread UDP denied, with exact counter conservation.
    struct mcast_tracker soak_t;
    struct mld_snooper soak_m;
    struct mld_config scfg = mld_config_default();
    scfg.membership_ttl_ms = 4000;
    scfg.leave_grace_ms = 1000;
    assert(mcast_tracker_init(&soak_t, NULL) == MCAST_OK);
    mcast_set_enabled(&soak_t, true);
    assert(mld_init(&soak_m, &scfg) == MLD_OK);

    const char *mgrp = "ff35:0040:fd12:3456:789a::42";
    const struct mldv2_rec_spec mjoin = { .type = 4u, .group = mgrp };
    size_t mjlen = build_mldv2_report(pkt, sizeof(pkt), "fe80::42", &mjoin, 1u);
    uint8_t done_pkt[128], udp[64];
    size_t dlen = build_mldv1_msg(done_pkt, sizeof(done_pkt), 132u, "fe80::42", "ff02::2", mgrp);

    uint64_t now = 1000;
    for (unsigned c = 0; c < 50; c++) {
        assert(mld_process_packet(&soak_m, &soak_t, MCAST_LINK_ETHERNET, pkt, mjlen, now, NULL) == MLD_OK);
        uint8_t body[4] = { 's', 'k', (uint8_t)(c >> 8), (uint8_t)c };
        size_t ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:2::cafe", mgrp, 64, body, 4);
        assert(mcast_decide(&soak_t, MCAST_LINK_THREAD, udp, ulen, now + 10).reason == MCAST_ALLOW);
        assert(mcast_decide(&soak_t, MCAST_LINK_THREAD, udp, ulen, now + 20).reason == MCAST_DENY_DUPLICATE);

        if (c % 2 == 0) {
            assert(mld_process_packet(&soak_m, &soak_t, MCAST_LINK_ETHERNET, done_pkt, dlen, now + 100, &res) == MLD_OK);
            assert(res.query_needed);
            now += 1100; // LLQT expired
        } else {
            now += 4000; // MALI expired
        }
        body[0] = 'x';
        ulen = build_udp_packet(udp, sizeof(udp), "fd5a:33b4:1701:2::cafe", mgrp, 64, body, 4);
        assert(mcast_decide(&soak_t, MCAST_LINK_THREAD, udp, ulen, now).reason == MCAST_DENY_NO_LISTENER);
        now += 100;
    }

    struct mld_stats sst = mld_get_stats(&soak_m);
    assert(sst.v2_reports == 50 && sst.v1_dones == 25 && sst.packets_accepted == 75);
    assert(sum_mld_calls(&sst) == 75);
    struct mcast_stats tst = mcast_get_stats(&soak_t);
    assert(tst.forwarded_to_ethernet == 50 && tst.denied_duplicate == 50 &&
           tst.denied_no_listener == 50 && tst.expiries == 50);
    puts("PASS  expiry boundaries, capacity reclamation, clock safety and 50-cycle MLD soak");
}

static void test_passive_groups(void)
{
    struct mcast_tracker tracker;
    struct mld_snooper mld;
    struct mld_config cfg = mld_config_default();
    cfg.passive = true;
    assert(mld_init(&mld, &cfg) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    uint8_t pkt[256];
    struct mldv2_rec_spec rec = {.type = 4, .group = "ff05::1"};
    for (unsigned i = 1; i <= 18; i++) {
        char host[24];
        snprintf(host, sizeof(host), "fe80::%x", i);
        if (i == 18) rec.group = "ff05::2";
        size_t len = build_mldv2_report(pkt, sizeof(pkt), host, &rec, 1);
        assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, i, NULL) == MLD_OK);
    }
    assert(!mld.stats.tracker_full && mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 18) == 2);
    rec.group = "ff05::1";
    rec.type = 3;
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 19, NULL) == MLD_OK);
    len = build_mldv1_msg(pkt, sizeof(pkt), 132, "fe80::ff", "ff02::2", rec.group);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 20, NULL) == MLD_OK);
    assert(mld.stats.leaves_seen == 2 && !mld.stats.leaves_applied);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 20 + MLD_DEFAULT_LLQT_MS) == 2);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 17 + MLD_DEFAULT_MALI_MS) == 1);
    assert(mcast_active_count(&tracker, MCAST_LINK_ETHERNET, 18 + MLD_DEFAULT_MALI_MS) == 0);
    puts("PASS  passive MLD shares group slots and retains membership until expiry");
}

static void test_shared_listener_lifecycle(void)
{
    struct mcast_tracker tracker;
    struct thread_listeners thread;
    struct mld_snooper mld;
    struct mld_config cfg = mld_config_default();
    cfg.passive = true;
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    assert(mld_init(&mld, &cfg) == MLD_OK);
    assert(thread_listeners_init(&thread, NULL) == THREAD_LISTENERS_OK);
    thread_listeners_set_active(&thread, &tracker, true, 0);
    const struct mldv2_rec_spec rec = {.type = 4, .group = "ff35:40:fd12:3456:789a::42"};
    uint8_t pkt[128], group[16];
    parse_ip6(group, rec.group);
    size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1);
    assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 1, NULL) == MLD_OK);
    assert(thread_listeners_event(&thread, &tracker, THREAD_LISTENERS_EVENT_ADDED,
                                  group, 10000, 2) == THREAD_LISTENERS_OK);
    assert(mcast_active_count(&tracker, MCAST_LINK_NONE, 2) == 2);
    assert(!mcast_is_enabled(&tracker));
    // Exercise decisions in memory only. Neither event source enables traffic.
    mcast_set_enabled(&tracker, true);
    uint8_t body[] = {1, 2, 3, 4};
    len = build_udp_packet(pkt, sizeof(pkt), "fd12::a", rec.group, 64, body, sizeof(body));
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, pkt, len, 3).egress == MCAST_LINK_THREAD);
    assert(thread_listeners_set_active(&thread, &tracker, false, 4) == 1);
    assert(mcast_decide(&tracker, MCAST_LINK_ETHERNET, pkt, len, 5).reason == MCAST_DENY_NO_LISTENER);
    len = build_udp_packet(pkt, sizeof(pkt), "fd34::b", rec.group, 64, body, sizeof(body));
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, pkt, len, 6).egress == MCAST_LINK_ETHERNET);
    thread_listeners_set_active(&thread, &tracker, true, 7);
    assert(thread_listeners_event(&thread, &tracker, THREAD_LISTENERS_EVENT_ADDED,
                                  group, 300000, 8) == THREAD_LISTENERS_OK);
    assert(mcast_decide(&tracker, MCAST_LINK_THREAD, pkt, len, 1 + MLD_DEFAULT_MALI_MS).reason ==
           MCAST_DENY_NO_LISTENER);
    assert(mcast_has_listener(&tracker, MCAST_LINK_THREAD, group, 300007));
    assert(!mcast_has_listener(&tracker, MCAST_LINK_THREAD, group, 300008));
    puts("PASS  passive MLD and Thread listener events share a group with independent lifetimes");
}

static void test_strict_reports(void)
{
    struct mld_snooper mld;
    struct mcast_tracker tracker;
    struct mld_config cfg = mld_config_default();
    cfg.passive = cfg.strict_asm = true;
    assert(mld_init(&mld, &cfg) == MLD_OK);
    assert(mcast_tracker_init(&tracker, NULL) == MCAST_OK);
    uint8_t pkt[128], group[16];
    const char *sources[] = {"fd55::1"};
    struct mldv2_rec_spec rec = {.group = "ff35:40:fd12:3456:789a::1", .sources = sources};
    parse_ip6(group, rec.group);
    for (unsigned type = 1; type <= 6; type++) {
        for (unsigned count = 0; count <= 1; count++) {
            assert(mcast_join(&tracker, MCAST_LINK_ETHERNET, group, 0, 60000, 0) == MCAST_OK);
            rec.type = type;
            rec.num_sources = count;
            size_t len = build_mldv2_report(pkt, sizeof(pkt), "fe80::1", &rec, 1);
            assert(mld_process_packet(&mld, &tracker, MCAST_LINK_ETHERNET, pkt, len, 0, NULL) == MLD_OK);
            assert(mcast_has_listener(&tracker, MCAST_LINK_ETHERNET, group, 0) ==
                   (!count && (type == 2 || type == 4)));
        }
    }
    puts("PASS  strict multicast grants require unrestricted MLDv2 reports");
}

int main(void)
{
    test_strict_reports();
    test_shared_listener_lifecycle();
    test_passive_groups();
    test_init_fail_closed_and_default_disabled();
    test_cross_link_isolation();
    test_mldv2_multi_record_and_multi_host();
    test_mldv1_grace_aggregate_and_queries();
    test_invalid_and_adversarial_inputs();
    test_expiry_capacity_clock_and_soak();
    puts("PASS  all M4 MLD snooper and scoped tracker integration tests");
    return 0;
}
