#include "mld.h"

#include <string.h>

enum {
    IP6_NH_HOP_BY_HOP = 0u,
    IP6_NH_ICMPV6 = 58u,
    IP6_OPT_PAD1 = 0u,
    IP6_OPT_ROUTER_ALERT = 5u,
    MLD_TYPE_QUERY = 130u,
    MLD_TYPE_V1_REPORT = 131u,
    MLD_TYPE_V1_DONE = 132u,
    MLD_TYPE_V2_REPORT = 143u,
    MLD_REC_IS_INCLUDE = 1u,
    MLD_REC_IS_EXCLUDE = 2u,
    MLD_REC_TO_INCLUDE = 3u,
    MLD_REC_TO_EXCLUDE = 4u,
    MLD_REC_ALLOW_NEW = 5u,
    MLD_REC_BLOCK_OLD = 6u,
};

static const uint8_t ADDR_ALL_NODES_LL[16] = {
    0xff, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01,
};

static const uint8_t ADDR_ALL_ROUTERS_LL[16] = {
    0xff, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02,
};

static const uint8_t ADDR_MLDV2_ROUTERS_LL[16] = {
    0xff, 0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x16,
};

static uint16_t read_be16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static bool is_all_zero(const uint8_t *buf, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        if (buf[i] != 0) return false;
    }
    return true;
}

static bool is_link_local(const uint8_t addr[16])
{
    return addr[0] == 0xfeu && (addr[1] & 0xc0u) == 0x80u;
}

// SipHash-2-4 for collision-resistant per-host listener_id derivation.
static uint64_t rotl64(uint64_t x, unsigned b)
{
    return (x << b) | (x >> (64u - b));
}

static uint64_t load_le64(const uint8_t *p)
{
    return ((uint64_t)p[0]) |
           ((uint64_t)p[1] << 8) |
           ((uint64_t)p[2] << 16) |
           ((uint64_t)p[3] << 24) |
           ((uint64_t)p[4] << 32) |
           ((uint64_t)p[5] << 40) |
           ((uint64_t)p[6] << 48) |
           ((uint64_t)p[7] << 56);
}

#define SIPROUND(v0, v1, v2, v3) \
    do {                         \
        (v0) += (v1);            \
        (v1) = rotl64((v1), 13); \
        (v1) ^= (v0);            \
        (v0) = rotl64((v0), 32); \
        (v2) += (v3);            \
        (v3) = rotl64((v3), 16); \
        (v3) ^= (v2);            \
        (v0) += (v3);            \
        (v3) = rotl64((v3), 21); \
        (v3) ^= (v0);            \
        (v2) += (v1);            \
        (v1) = rotl64((v1), 17); \
        (v1) ^= (v2);            \
        (v2) = rotl64((v2), 32); \
    } while (0)

uint64_t mld_listener_id(const uint8_t src[16])
{
    if (!src || is_all_zero(src, 16)) return 0;

    static const uint64_t k0 = 0x4d4c44486f737431ULL; // "MLDHost1"
    static const uint64_t k1 = 0x53636f7065644252ULL; // "ScopedBR"

    uint64_t v0 = 0x736f6d6570736575ULL ^ k0;
    uint64_t v1 = 0x646f72616e646f6dULL ^ k1;
    uint64_t v2 = 0x6c7967656e657261ULL ^ k0;
    uint64_t v3 = 0x7465646279746573ULL ^ k1;

    for (size_t i = 0; i < 2u; i++) {
        uint64_t m = load_le64(src + i * 8u);
        v3 ^= m;
        SIPROUND(v0, v1, v2, v3);
        SIPROUND(v0, v1, v2, v3);
        v0 ^= m;
    }

    uint64_t b = ((uint64_t)16u) << 56;
    v3 ^= b;
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    v0 ^= b;

    v2 ^= 0xffu;
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);

    uint64_t h = v0 ^ v1 ^ v2 ^ v3;
    return h != 0 ? h : 1u;
}

#undef SIPROUND

uint16_t mld_icmpv6_checksum(const uint8_t src[16], const uint8_t dst[16],
                             const uint8_t *icmp, size_t icmp_len)
{
    if (!src || !dst || (!icmp && icmp_len) || icmp_len > UINT16_MAX) return 0xffffu;
    return mcast_ipv6_checksum(src, dst, IP6_NH_ICMPV6, icmp, (uint16_t)icmp_len);
}

struct mld_config mld_config_default(void)
{
    struct mld_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.membership_ttl_ms = MLD_DEFAULT_MALI_MS;
    cfg.leave_grace_ms = MLD_DEFAULT_LLQT_MS;
    cfg.max_records_per_packet = MLD_MAX_RECORDS_PER_PACKET;
    cfg.require_router_alert = true;
    cfg.verify_checksum = true;
    cfg.track_per_host = true;
    cfg.allow_unspecified_report_src = true;
    cfg.accept_mldv1 = true;
    return cfg;
}

enum mld_status mld_init(struct mld_snooper *mld, const struct mld_config *cfg)
{
    if (!mld) return MLD_ERR_INVALID_ARG;
    struct mld_config c = cfg ? *cfg : mld_config_default();
    memset(mld, 0, sizeof(*mld));

    if (c.membership_ttl_ms == 0) return MLD_ERR_INVALID_ARG;
    if (c.max_records_per_packet == 0 || c.max_records_per_packet > MLD_MAX_RECORDS_PER_PACKET) {
        return MLD_ERR_INVALID_ARG;
    }

    if (c.strict_asm) {
        c.track_per_host = false;
        c.leave_grace_ms = 0;
        c.allow_unspecified_report_src = false;
    }
    if (c.passive) c.track_per_host = false;
    mld->cfg = c;
    mld->initialized = true;
    return MLD_OK;
}

void mld_reset_querier(struct mld_snooper *mld)
{
    if (!mld || !mld->initialized) return;
    mld->has_querier = false;
    memset(mld->querier_addr, 0, sizeof(mld->querier_addr));
    mld->querier_last_seen_ms = 0;
}

static enum mld_status reject(struct mld_snooper *mld, struct mld_result *out,
                              enum mld_status st)
{
    if (mld && mld->initialized) {
        switch (st) {
        case MLD_ERR_WRONG_LINK: mld->stats.rejected_wrong_link++; break;
        case MLD_ERR_MALFORMED: mld->stats.rejected_malformed++; break;
        case MLD_ERR_BAD_HOP_LIMIT: mld->stats.rejected_hop_limit++; break;
        case MLD_ERR_NO_ROUTER_ALERT: mld->stats.rejected_router_alert++; break;
        case MLD_ERR_BAD_SOURCE: mld->stats.rejected_source++; break;
        case MLD_ERR_BAD_DEST: mld->stats.rejected_dest++; break;
        case MLD_ERR_BAD_CHECKSUM: mld->stats.rejected_checksum++; break;
        case MLD_ERR_UNSUPPORTED_TYPE: mld->stats.rejected_unsupported++; break;
        case MLD_ERR_TOO_MANY_RECORDS: mld->stats.rejected_too_many_records++; break;
        default: break;
        }
    }
    if (out) {
        memset(out, 0, sizeof(*out));
        out->status = st;
    }
    return st;
}

static enum mld_status parse_hbh(const uint8_t *payload, size_t payload_len,
                                 bool require_router_alert,
                                 const uint8_t **icmp_out, size_t *icmp_len_out)
{
    if (payload_len < 8u) return MLD_ERR_MALFORMED;
    uint8_t next_nh = payload[0];
    size_t hbh_len = ((size_t)payload[1] + 1u) * 8u;
    if (hbh_len > payload_len) return MLD_ERR_MALFORMED;

    bool seen_ra = false;
    bool has_mld_ra = false;
    size_t pos = 2u;
    while (pos < hbh_len) {
        uint8_t opt_type = payload[pos];
        if (opt_type == IP6_OPT_PAD1) {
            pos += 1u;
            continue;
        }
        if (hbh_len - pos < 2u) return MLD_ERR_MALFORMED;
        uint8_t opt_len = payload[pos + 1u];
        size_t step = 2u + (size_t)opt_len;
        if (step > hbh_len - pos) return MLD_ERR_MALFORMED;

        if (opt_type == IP6_OPT_ROUTER_ALERT) {
            // RFC 2711 Section 2.1: at most one Router Alert option with length 2.
            if (seen_ra || opt_len != 2u) return MLD_ERR_NO_ROUTER_ALERT;
            seen_ra = true;
            if (payload[pos + 2u] == 0x00u && payload[pos + 3u] == 0x00u) {
                has_mld_ra = true;
            }
        }
        pos += step;
    }

    if (next_nh != IP6_NH_ICMPV6) return MLD_ERR_UNSUPPORTED_TYPE;
    if (require_router_alert && !has_mld_ra) return MLD_ERR_NO_ROUTER_ALERT;
    if (payload_len - hbh_len < 8u) return MLD_ERR_MALFORMED;

    *icmp_out = payload + hbh_len;
    *icmp_len_out = payload_len - hbh_len;
    return MLD_OK;
}

static void record_query_hint(struct mld_result *res, const uint8_t group[16])
{
    if (!res->query_needed) {
        res->query_needed = true;
        memcpy(res->query_group, group, 16u);
    }
}

static void apply_join(struct mld_snooper *mld, struct mcast_tracker *tracker,
                       const uint8_t group[16], uint64_t listener_id,
                       uint64_t now_ms, struct mld_result *res)
{
    if (mcast_validate_group(group, tracker->cfg.max_scope) != MCAST_OK) {
        res->groups_ignored++;
        mld->stats.records_out_of_scope++;
        return;
    }

    enum mcast_status st = mcast_join(tracker, MCAST_LINK_ETHERNET, group, listener_id,
                                      mld->cfg.membership_ttl_ms, now_ms);
    if (st == MCAST_OK) {
        res->joins_applied++;
        mld->stats.joins_applied++;
    } else if (st == MCAST_ERR_FULL) {
        res->tracker_full++;
        mld->stats.tracker_full++;
    } else {
        res->groups_ignored++;
        mld->stats.records_out_of_scope++;
    }
}

static void apply_v2_leave(struct mld_snooper *mld, struct mcast_tracker *tracker,
                           const uint8_t group[16], uint64_t listener_id,
                           bool src_unspec, uint64_t now_ms, struct mld_result *res)
{
    if (mcast_validate_group(group, tracker->cfg.max_scope) != MCAST_OK) {
        res->groups_ignored++;
        mld->stats.records_out_of_scope++;
        return;
    }

    mld->stats.leaves_seen++;
    // An unspecified source cannot identify which anonymous subscriber left.
    // Passive observation cannot send queries to confirm the last departure.
    if (!mld->cfg.strict_asm && (src_unspec || mld->cfg.passive)) {
        res->groups_ignored++;
        mld->stats.records_ignored++;
        return;
    }
    if (mld->cfg.track_per_host) {
        if (mcast_leave(tracker, MCAST_LINK_ETHERNET, group, listener_id, now_ms) == MCAST_OK) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
        }
        return;
    }

    // Aggregate tracking: honor leave_grace_ms (LLQT) so another host can respond
    // to a Group-Specific Query before forwarding stops.
    if (mld->cfg.leave_grace_ms > 0) {
        if (mcast_shorten_ttl(tracker, MCAST_LINK_ETHERNET, group, 0u,
                              mld->cfg.leave_grace_ms, now_ms) == MCAST_OK) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
            record_query_hint(res, group);
        }
    } else {
        if (mcast_leave(tracker, MCAST_LINK_ETHERNET, group, 0u, now_ms) == MCAST_OK) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
        }
    }
}

static void apply_v1_done(struct mld_snooper *mld, struct mcast_tracker *tracker,
                          const uint8_t group[16], uint64_t listener_id,
                          uint64_t now_ms, struct mld_result *res)
{
    if (mcast_validate_group(group, tracker->cfg.max_scope) != MCAST_OK) {
        res->groups_ignored++;
        mld->stats.records_out_of_scope++;
        return;
    }

    mld->stats.leaves_seen++;
    if (mld->cfg.passive && !mld->cfg.strict_asm) {
        res->groups_ignored++;
        mld->stats.records_ignored++;
        return;
    }
    // RFC 2710 report suppression means other MLDv1 hosts may share this group
    // without having sent recent reports. Shorten remaining TTL to LLQT and
    // request a Group-Specific Query when leave_grace_ms > 0.
    if (mld->cfg.leave_grace_ms > 0) {
        size_t matched = mcast_shorten_group_ttl(tracker, MCAST_LINK_ETHERNET, group,
                                                 mld->cfg.leave_grace_ms, now_ms);
        if (matched > 0) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
            record_query_hint(res, group);
        }
    } else if (mld->cfg.track_per_host) {
        if (mcast_leave(tracker, MCAST_LINK_ETHERNET, group, listener_id, now_ms) == MCAST_OK) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
        }
    } else {
        if (mcast_leave_group(tracker, MCAST_LINK_ETHERNET, group, now_ms) > 0) {
            res->leaves_applied++;
            mld->stats.leaves_applied++;
        }
    }
}

enum mld_status mld_process_packet(struct mld_snooper *mld, struct mcast_tracker *tracker,
                                   enum mcast_link ingress, const uint8_t *pkt, size_t pkt_len,
                                   uint64_t now_ms, struct mld_result *out)
{
    struct mld_result res;
    memset(&res, 0, sizeof(res));

    if (!mld || !mld->initialized || !tracker || !tracker->initialized) {
        res.status = MLD_ERR_INVALID_ARG;
        if (out) *out = res;
        return MLD_ERR_INVALID_ARG;
    }

    // MLD is an Ethernet link-local control protocol. Cross-link inputs (for
    // example from Thread) are always rejected without touching tracker state.
    if (ingress != MCAST_LINK_ETHERNET) {
        return reject(mld, out, MLD_ERR_WRONG_LINK);
    }

    if (!pkt || pkt_len < 40u || (pkt[0] >> 4) != 6u) {
        return reject(mld, out, MLD_ERR_MALFORMED);
    }

    uint16_t payload_len = read_be16(pkt + 4u);
    size_t wire_len = 40u + (size_t)payload_len;
    if (payload_len == 0u || wire_len > pkt_len || wire_len > MLD_MAX_PACKET_LEN) {
        return reject(mld, out, MLD_ERR_MALFORMED);
    }

    // RFC 2710 / RFC 3810 require IPv6 Hop Limit == 1 on all MLD messages.
    if (pkt[7] != 1u) {
        return reject(mld, out, MLD_ERR_BAD_HOP_LIMIT);
    }

    const uint8_t *src = pkt + 8u;
    const uint8_t *dst = pkt + 24u;
    const uint8_t *icmp = NULL;
    size_t icmp_len = 0;

    if (pkt[6] == IP6_NH_HOP_BY_HOP) {
        enum mld_status hbh_st = parse_hbh(pkt + 40u, payload_len,
                                           mld->cfg.require_router_alert,
                                           &icmp, &icmp_len);
        if (hbh_st != MLD_OK) {
            return reject(mld, out, hbh_st);
        }
    } else if (pkt[6] == IP6_NH_ICMPV6) {
        if (mld->cfg.require_router_alert) {
            return reject(mld, out, MLD_ERR_NO_ROUTER_ALERT);
        }
        if (payload_len < 8u) {
            return reject(mld, out, MLD_ERR_MALFORMED);
        }
        icmp = pkt + 40u;
        icmp_len = payload_len;
    } else {
        return reject(mld, out, MLD_ERR_UNSUPPORTED_TYPE);
    }

    uint8_t type = icmp[0];
    uint8_t code = icmp[1];
    if (code != 0u) {
        return reject(mld, out, MLD_ERR_UNSUPPORTED_TYPE);
    }
    if (type != MLD_TYPE_QUERY && type != MLD_TYPE_V1_REPORT &&
        type != MLD_TYPE_V1_DONE && type != MLD_TYPE_V2_REPORT) {
        return reject(mld, out, MLD_ERR_UNSUPPORTED_TYPE);
    }
    if (!mld->cfg.accept_mldv1 && (type == MLD_TYPE_V1_REPORT || type == MLD_TYPE_V1_DONE)) {
        return reject(mld, out, MLD_ERR_UNSUPPORTED_TYPE);
    }

    if (mld->cfg.verify_checksum && mld_icmpv6_checksum(src, dst, icmp, icmp_len) != 0u) {
        return reject(mld, out, MLD_ERR_BAD_CHECKSUM);
    }

    bool src_ll = is_link_local(src);
    bool src_unspec = is_all_zero(src, 16u);
    if (type == MLD_TYPE_QUERY || type == MLD_TYPE_V1_DONE) {
        // RFC 3590 forbids :: on Queries and MLDv1 Done messages.
        if (!src_ll) {
            return reject(mld, out, MLD_ERR_BAD_SOURCE);
        }
    } else {
        if (!src_ll && !(mld->cfg.allow_unspecified_report_src && src_unspec)) {
            return reject(mld, out, MLD_ERR_BAD_SOURCE);
        }
    }

    // Pass 1: full structural and destination validation before any state mutation.
    uint16_t num_records = 0;
    if (type == MLD_TYPE_QUERY) {
        if (icmp_len == 24u) {
            const uint8_t *qgrp = icmp + 8u;
            if (is_all_zero(qgrp, 16u)) {
                if (memcmp(dst, ADDR_ALL_NODES_LL, 16u) != 0) {
                    return reject(mld, out, MLD_ERR_BAD_DEST);
                }
            } else {
                if (qgrp[0] != 0xffu) return reject(mld, out, MLD_ERR_MALFORMED);
                if (memcmp(dst, qgrp, 16u) != 0) return reject(mld, out, MLD_ERR_BAD_DEST);
            }
            res.kind = MLD_MSG_V1_QUERY;
        } else if (icmp_len >= 28u) {
            const uint8_t *qgrp = icmp + 8u;
            uint16_t nsrc = read_be16(icmp + 26u);
            if ((size_t)nsrc > (icmp_len - 28u) / 16u ||
                28u + (size_t)nsrc * 16u != icmp_len) {
                return reject(mld, out, MLD_ERR_MALFORMED);
            }
            if (is_all_zero(qgrp, 16u)) {
                if (nsrc != 0u) return reject(mld, out, MLD_ERR_MALFORMED);
                if (memcmp(dst, ADDR_ALL_NODES_LL, 16u) != 0) {
                    return reject(mld, out, MLD_ERR_BAD_DEST);
                }
            } else {
                if (qgrp[0] != 0xffu) return reject(mld, out, MLD_ERR_MALFORMED);
                if (memcmp(dst, qgrp, 16u) != 0) return reject(mld, out, MLD_ERR_BAD_DEST);
            }
            res.kind = MLD_MSG_V2_QUERY;
        } else {
            return reject(mld, out, MLD_ERR_MALFORMED);
        }
    } else if (type == MLD_TYPE_V1_REPORT) {
        if (icmp_len != 24u) return reject(mld, out, MLD_ERR_MALFORMED);
        const uint8_t *group = icmp + 8u;
        if (dst[0] != 0xffu || memcmp(dst, group, 16u) != 0) {
            return reject(mld, out, MLD_ERR_BAD_DEST);
        }
        res.kind = MLD_MSG_V1_REPORT;
        res.records_total = 1u;
    } else if (type == MLD_TYPE_V1_DONE) {
        if (icmp_len != 24u) return reject(mld, out, MLD_ERR_MALFORMED);
        if (memcmp(dst, ADDR_ALL_ROUTERS_LL, 16u) != 0) {
            return reject(mld, out, MLD_ERR_BAD_DEST);
        }
        res.kind = MLD_MSG_V1_DONE;
        res.records_total = 1u;
    } else { // MLD_TYPE_V2_REPORT
        if (memcmp(dst, ADDR_MLDV2_ROUTERS_LL, 16u) != 0) {
            return reject(mld, out, MLD_ERR_BAD_DEST);
        }
        num_records = read_be16(icmp + 6u);
        if (num_records > mld->cfg.max_records_per_packet) {
            return reject(mld, out, MLD_ERR_TOO_MANY_RECORDS);
        }
        size_t pos = 8u;
        for (uint16_t r = 0; r < num_records; r++) {
            if (icmp_len - pos < 20u) return reject(mld, out, MLD_ERR_MALFORMED);
            uint8_t aux_words = icmp[pos + 1u];
            uint16_t nsrc = read_be16(icmp + pos + 2u);
            size_t rem = icmp_len - pos - 20u;
            size_t src_bytes = (size_t)nsrc * 16u;
            size_t aux_bytes = (size_t)aux_words * 4u;
            if (src_bytes > rem || aux_bytes > rem - src_bytes) {
                return reject(mld, out, MLD_ERR_MALFORMED);
            }
            pos += 20u + src_bytes + aux_bytes;
        }
        if (pos != icmp_len) return reject(mld, out, MLD_ERR_MALFORMED);
        res.kind = MLD_MSG_V2_REPORT;
        res.records_total = num_records;
    }

    // Pass 2: packet is structurally valid and verified. Prune expired entries
    // and apply scoped Ethernet listener updates.
    mcast_prune(tracker, now_ms);
    mld->stats.packets_accepted++;

    uint64_t listener_id = (mld->cfg.track_per_host && !src_unspec) ? mld_listener_id(src) : 0u;

    if (type == MLD_TYPE_QUERY) {
        mld->has_querier = true;
        memcpy(mld->querier_addr, src, 16u);
        mld->querier_last_seen_ms = tracker->last_now_ms;
        mld->stats.queries_seen++;
    } else if (type == MLD_TYPE_V1_REPORT) {
        mld->stats.v1_reports++;
        apply_join(mld, tracker, icmp + 8u, listener_id, now_ms, &res);
    } else if (type == MLD_TYPE_V1_DONE) {
        mld->stats.v1_dones++;
        apply_v1_done(mld, tracker, icmp + 8u, listener_id, now_ms, &res);
    } else { // MLD_TYPE_V2_REPORT
        mld->stats.v2_reports++;
        size_t pos = 8u;
        for (uint16_t r = 0; r < num_records; r++) {
            uint8_t rec_type = icmp[pos];
            uint8_t aux_words = icmp[pos + 1u];
            uint16_t nsrc = read_be16(icmp + pos + 2u);
            const uint8_t *group = icmp + pos + 4u;

            // An aggregate listener cannot express source filters. An
            // explicit forwarding grant therefore requires unrestricted
            // EXCLUDE mode and invalidates the group on all other records.
            if (mld->cfg.strict_asm && (nsrc || (rec_type != MLD_REC_IS_EXCLUDE &&
                                                  rec_type != MLD_REC_TO_EXCLUDE))) {
                apply_v2_leave(mld, tracker, group, listener_id, src_unspec, now_ms, &res);
            } else switch (rec_type) {
            case MLD_REC_IS_EXCLUDE:
            case MLD_REC_TO_EXCLUDE:
                apply_join(mld, tracker, group, listener_id, now_ms, &res);
                break;
            case MLD_REC_IS_INCLUDE:
            case MLD_REC_TO_INCLUDE:
                if (nsrc == 0u) {
                    apply_v2_leave(mld, tracker, group, listener_id, src_unspec, now_ms, &res);
                } else {
                    // Conservative (*, G) tracking for ASM groups with non-empty include list;
                    // SSM groups (ff3x:0000::/32) are still rejected by mcast_validate_group.
                    apply_join(mld, tracker, group, listener_id, now_ms, &res);
                }
                break;
            case MLD_REC_ALLOW_NEW:
                if (nsrc > 0u) {
                    apply_join(mld, tracker, group, listener_id, now_ms, &res);
                } else {
                    res.groups_ignored++;
                    mld->stats.records_ignored++;
                }
                break;
            case MLD_REC_BLOCK_OLD:
            default:
                // RFC 3810 / RFC 4541: ignore BLOCK_OLD_SOURCES in (*, G) tracking
                // and silently skip unrecognized record types.
                res.groups_ignored++;
                mld->stats.records_ignored++;
                break;
            }

            pos += 20u + (size_t)nsrc * 16u + (size_t)aux_words * 4u;
        }
    }

    res.status = MLD_OK;
    if (out) *out = res;
    return MLD_OK;
}

struct mld_stats mld_get_stats(const struct mld_snooper *mld)
{
    struct mld_stats zero;
    memset(&zero, 0, sizeof(zero));
    if (!mld || !mld->initialized) return zero;
    return mld->stats;
}

const char *mld_status_str(enum mld_status status)
{
    switch (status) {
    case MLD_OK: return "ok";
    case MLD_ERR_INVALID_ARG: return "invalid_arg";
    case MLD_ERR_WRONG_LINK: return "wrong_link";
    case MLD_ERR_MALFORMED: return "malformed";
    case MLD_ERR_BAD_HOP_LIMIT: return "bad_hop_limit";
    case MLD_ERR_NO_ROUTER_ALERT: return "no_router_alert";
    case MLD_ERR_BAD_SOURCE: return "bad_source";
    case MLD_ERR_BAD_DEST: return "bad_dest";
    case MLD_ERR_BAD_CHECKSUM: return "bad_checksum";
    case MLD_ERR_UNSUPPORTED_TYPE: return "unsupported_type";
    case MLD_ERR_TOO_MANY_RECORDS: return "too_many_records";
    default: return "unknown";
    }
}

const char *mld_msg_kind_str(enum mld_msg_kind kind)
{
    switch (kind) {
    case MLD_MSG_NONE: return "none";
    case MLD_MSG_V1_QUERY: return "mldv1_query";
    case MLD_MSG_V2_QUERY: return "mldv2_query";
    case MLD_MSG_V1_REPORT: return "mldv1_report";
    case MLD_MSG_V1_DONE: return "mldv1_done";
    case MLD_MSG_V2_REPORT: return "mldv2_report";
    default: return "unknown";
    }
}
