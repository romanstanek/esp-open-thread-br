#include "listeners.h"

#include <string.h>

static bool valid_link(enum mcast_link link)
{
    return link == MCAST_LINK_ETHERNET || link == MCAST_LINK_THREAD;
}

static enum mcast_link opposite_link(enum mcast_link link)
{
    return link == MCAST_LINK_ETHERNET ? MCAST_LINK_THREAD : MCAST_LINK_ETHERNET;
}

static bool forwardable_scope(uint8_t scope)
{
    return scope == MCAST_SCOPE_ADMIN_LOCAL || scope == MCAST_SCOPE_SITE_LOCAL ||
           scope == MCAST_SCOPE_ORG_LOCAL || scope == MCAST_SCOPE_GLOBAL;
}

static bool all_zero(const uint8_t *buf, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        if (buf[i] != 0) return false;
    }
    return true;
}

static bool trailing_prefix_bits_zero(const uint8_t prefix[8], uint8_t plen)
{
    if (plen >= 64) return true;
    size_t full_bytes = plen / 8u;
    unsigned rem_bits = plen % 8u;
    size_t byte_idx = full_bytes;
    if (rem_bits != 0) {
        uint8_t mask = (uint8_t)(0xffu >> rem_bits);
        if ((prefix[byte_idx] & mask) != 0) return false;
        byte_idx++;
    }
    for (; byte_idx < 8u; byte_idx++) {
        if (prefix[byte_idx] != 0) return false;
    }
    return true;
}

static bool valid_unicast_prefix(const uint8_t prefix[8], uint8_t plen)
{
    // Permit only IANA routable unicast blocks: GUA (2000::/3) and ULA (fc00::/7).
    // Require plen >= block prefix length so short prefixes such as fc00::/6
    // cannot span link-local (fe80::/10) or multicast (ff00::/8) space.
    bool is_gua = plen >= 3u && (prefix[0] & 0xe0u) == 0x20u;
    bool is_ula = plen >= 7u && (prefix[0] & 0xfeu) == 0xfcu;
    return is_gua || is_ula;
}

enum mcast_status mcast_validate_group(const uint8_t group[16], uint8_t max_scope)
{
    if (!group) return MCAST_ERR_INVALID_ARG;
    if (!forwardable_scope(max_scope)) return MCAST_ERR_BAD_SCOPE;
    if (group[0] != 0xffu) return MCAST_ERR_NOT_MULTICAST;

    uint8_t flags = (uint8_t)(group[1] >> 4);
    uint8_t scope = (uint8_t)(group[1] & 0x0fu);

    if (!forwardable_scope(scope) || scope > max_scope) return MCAST_ERR_BAD_SCOPE;

    switch (flags) {
    case 0x0u: // Permanent / well-known
    case 0x1u: // Transient
        if (all_zero(group + 2, 14)) return MCAST_ERR_BAD_GROUP;
        return MCAST_OK;
    case 0x3u: // RFC 3306 unicast-prefix-based (P=1, T=1)
        if (group[2] != 0) return MCAST_ERR_BAD_GROUP;
        // A zero prefix length selects source-specific multicast. A
        // group-only subscription cannot safely represent a source list.
        if (group[3] == 0 || group[3] > 64u) return MCAST_ERR_BAD_GROUP;
        if (!trailing_prefix_bits_zero(group + 4, group[3])) return MCAST_ERR_BAD_GROUP;
        if (!valid_unicast_prefix(group + 4, group[3])) return MCAST_ERR_BAD_GROUP;
        if (all_zero(group + 12, 4)) return MCAST_ERR_BAD_GROUP;
        return MCAST_OK;
    case 0x7u: // RFC 3956 embedded-RP (R=1, P=1, T=1)
        if ((group[2] & 0xf0u) != 0 || (group[2] & 0x0fu) == 0) return MCAST_ERR_BAD_GROUP;
        if (group[3] == 0 || group[3] > 64u) return MCAST_ERR_BAD_GROUP;
        if (!trailing_prefix_bits_zero(group + 4, group[3])) return MCAST_ERR_BAD_GROUP;
        if (!valid_unicast_prefix(group + 4, group[3])) return MCAST_ERR_BAD_GROUP;
        if (all_zero(group + 12, 4)) return MCAST_ERR_BAD_GROUP;
        return MCAST_OK;
    default:
        return MCAST_ERR_BAD_GROUP;
    }
}

static bool valid_source_addr(const struct mcast_config *cfg, const uint8_t src[16])
{
    // Permit only IANA routable unicast blocks: GUA (2000::/3) and ULA (fc00::/7).
    // Automatically rejects ::, ::1, ::ffff:0:0/96, fe80::/10, fec0::/10, ff00::/8.
    if (!valid_unicast_prefix(src, 64u)) return false;
    if (cfg->has_mesh_local_prefix && memcmp(src, cfg->mesh_local_prefix, 8) == 0) return false;
    return true;
}

static uint64_t advance_clock(struct mcast_tracker *t, uint64_t now_ms)
{
    if (!t->has_time) {
        t->has_time = true;
        t->last_now_ms = now_ms;
        return now_ms;
    }
    if (now_ms < t->last_now_ms) {
        t->stats.clock_regressions++;
        return t->last_now_ms;
    }
    t->last_now_ms = now_ms;
    return now_ms;
}

static uint64_t peek_clock(const struct mcast_tracker *t, uint64_t now_ms)
{
    if (t->has_time && now_ms < t->last_now_ms) return t->last_now_ms;
    return now_ms;
}

static bool elapsed_at_least(uint64_t start_ms, uint32_t duration_ms, uint64_t now_ms)
{
    return now_ms >= start_ms && (now_ms - start_ms) >= (uint64_t)duration_ms;
}

static size_t prune_at(struct mcast_tracker *t, uint64_t eff_now)
{
    size_t expired_listeners = 0;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && elapsed_at_least(e->joined_ms, e->ttl_ms, eff_now)) {
            if (e->link == MCAST_LINK_THREAD) t->stats.thread_expiries++;
            memset(e, 0, sizeof(*e));
            t->stats.expiries++;
            expired_listeners++;
        }
    }
    for (size_t i = 0; i < t->cfg.dedup_capacity; i++) {
        struct mcast_dedup_entry *d = &t->dedup[i];
        if (d->active && elapsed_at_least(d->seen_ms, d->window_ms, eff_now)) {
            memset(d, 0, sizeof(*d));
        }
    }
    return expired_listeners;
}

// SipHash-2-4 (Aumasson & Bernstein) for deterministic, alignment-safe
// 128-bit payload fingerprinting (two independent domain-separated keys).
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

static uint64_t siphash24(uint64_t k0, uint64_t k1, const uint8_t *data, size_t len)
{
    uint64_t v0 = 0x736f6d6570736575ULL ^ k0;
    uint64_t v1 = 0x646f72616e646f6dULL ^ k1;
    uint64_t v2 = 0x6c7967656e657261ULL ^ k0;
    uint64_t v3 = 0x7465646279746573ULL ^ k1;

    size_t blocks = len / 8u;
    for (size_t i = 0; i < blocks; i++) {
        uint64_t m = load_le64(data + i * 8u);
        v3 ^= m;
        SIPROUND(v0, v1, v2, v3);
        SIPROUND(v0, v1, v2, v3);
        v0 ^= m;
    }

    uint64_t b = ((uint64_t)(len & 0xffu)) << 56;
    const uint8_t *tail = data + blocks * 8u;
    for (size_t i = 0; i < (len & 7u); i++) {
        b |= (uint64_t)tail[i] << (i * 8u);
    }

    v3 ^= b;
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    v0 ^= b;

    v2 ^= 0xffu;
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);
    SIPROUND(v0, v1, v2, v3);

    return v0 ^ v1 ^ v2 ^ v3;
}

#undef SIPROUND

struct mcast_config mcast_config_default(void)
{
    struct mcast_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.max_scope = MCAST_SCOPE_SITE_LOCAL;
    cfg.max_listeners = MCAST_MAX_LISTENERS;
    cfg.max_per_link = MCAST_MAX_LISTENERS / 2u;
    cfg.dedup_capacity = MCAST_DEDUP_CAPACITY;
    cfg.max_ttl_ms = MCAST_DEFAULT_MAX_TTL_MS;
    cfg.dedup_window_ms = MCAST_DEFAULT_DEDUP_MS;
    cfg.allow_icmp_echo = true;
    cfg.has_mesh_local_prefix = false;
    return cfg;
}

enum mcast_status mcast_tracker_init(struct mcast_tracker *t, const struct mcast_config *cfg)
{
    if (!t) return MCAST_ERR_INVALID_ARG;
    struct mcast_config c = cfg ? *cfg : mcast_config_default();
    memset(t, 0, sizeof(*t));
    if (!forwardable_scope(c.max_scope)) return MCAST_ERR_BAD_SCOPE;
    if (c.max_listeners == 0 || c.max_listeners > MCAST_MAX_LISTENERS) return MCAST_ERR_INVALID_ARG;
    if (c.max_per_link == 0 || c.max_per_link > c.max_listeners) return MCAST_ERR_INVALID_ARG;
    if (c.dedup_capacity == 0 || c.dedup_capacity > MCAST_DEDUP_CAPACITY) return MCAST_ERR_INVALID_ARG;
    if (c.max_ttl_ms == 0 || c.dedup_window_ms == 0) return MCAST_ERR_INVALID_TTL;
    if (c.has_omr_prefix) {
        if (!valid_unicast_prefix(c.omr_prefix, 64u)) return MCAST_ERR_INVALID_ARG;
    } else {
        memset(c.omr_prefix, 0, sizeof(c.omr_prefix));
    }
    if (c.has_mesh_local_prefix) {
        if (!valid_unicast_prefix(c.mesh_local_prefix, 64u)) return MCAST_ERR_INVALID_ARG;
    } else {
        memset(c.mesh_local_prefix, 0, sizeof(c.mesh_local_prefix));
    }
    if (c.has_omr_prefix && c.has_mesh_local_prefix &&
        memcmp(c.omr_prefix, c.mesh_local_prefix, 8) == 0) {
        return MCAST_ERR_INVALID_ARG;
    }

    t->cfg = c;
    t->initialized = true;
    t->enabled = false;
    return MCAST_OK;
}

void mcast_set_enabled(struct mcast_tracker *t, bool enabled)
{
    if (!t || !t->initialized) return;
    t->enabled = enabled;
}

bool mcast_is_enabled(const struct mcast_tracker *t)
{
    return t && t->initialized && t->enabled;
}

enum mcast_status mcast_join(struct mcast_tracker *t, enum mcast_link link,
                             const uint8_t group[16], uint64_t listener_id,
                             uint32_t ttl_ms, uint64_t now_ms)
{
    if (!t || !t->initialized || !group) return MCAST_ERR_INVALID_ARG;
    if (!valid_link(link)) {
        t->stats.join_rejected++;
        return MCAST_ERR_INVALID_LINK;
    }
    if (ttl_ms == 0) {
        t->stats.join_rejected++;
        return MCAST_ERR_INVALID_TTL;
    }

    enum mcast_status v = mcast_validate_group(group, t->cfg.max_scope);
    if (v != MCAST_OK) {
        t->stats.join_rejected++;
        return v;
    }

    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    uint32_t clamped_ttl = ttl_ms > t->cfg.max_ttl_ms ? t->cfg.max_ttl_ms : ttl_ms;
    size_t free_idx = t->cfg.max_listeners;
    size_t link_count = 0;

    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (!e->active) {
            if (free_idx == t->cfg.max_listeners) free_idx = i;
            continue;
        }
        if (e->link == link) {
            link_count++;
            if (e->listener_id == listener_id && memcmp(e->group, group, 16) == 0) {
                e->joined_ms = eff_now;
                e->ttl_ms = clamped_ttl;
                t->stats.refreshes++;
                return MCAST_OK;
            }
        }
    }

    if (link_count >= t->cfg.max_per_link || free_idx == t->cfg.max_listeners) {
        t->stats.listener_full++;
        return MCAST_ERR_FULL;
    }

    struct mcast_listener_entry *slot = &t->listeners[free_idx];
    slot->active = true;
    slot->link = link;
    memcpy(slot->group, group, 16);
    slot->listener_id = listener_id;
    slot->joined_ms = eff_now;
    slot->ttl_ms = clamped_ttl;
    t->stats.joins++;
    return MCAST_OK;
}

enum mcast_status mcast_leave(struct mcast_tracker *t, enum mcast_link link,
                              const uint8_t group[16], uint64_t listener_id,
                              uint64_t now_ms)
{
    if (!t || !t->initialized || !group) return MCAST_ERR_INVALID_ARG;
    if (!valid_link(link)) return MCAST_ERR_INVALID_LINK;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && e->link == link && e->listener_id == listener_id &&
            memcmp(e->group, group, 16) == 0) {
            memset(e, 0, sizeof(*e));
            t->stats.leaves++;
            return MCAST_OK;
        }
    }
    return MCAST_ERR_NOT_FOUND;
}

size_t mcast_leave_group(struct mcast_tracker *t, enum mcast_link link,
                         const uint8_t group[16], uint64_t now_ms)
{
    if (!t || !t->initialized || !group || !valid_link(link)) return 0;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    size_t removed = 0;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && e->link == link && memcmp(e->group, group, 16) == 0) {
            memset(e, 0, sizeof(*e));
            t->stats.leaves++;
            removed++;
        }
    }
    return removed;
}

static void apply_shorten(struct mcast_tracker *t, struct mcast_listener_entry *e,
                          uint32_t clamped_max, uint64_t eff_now)
{
    if (clamped_max == 0) {
        memset(e, 0, sizeof(*e));
        t->stats.leaves++;
        return;
    }
    uint64_t elapsed = eff_now >= e->joined_ms ? (eff_now - e->joined_ms) : 0;
    uint64_t rem = elapsed >= e->ttl_ms ? 0 : ((uint64_t)e->ttl_ms - elapsed);
    if (rem > clamped_max) {
        e->joined_ms = eff_now;
        e->ttl_ms = clamped_max;
    }
}

enum mcast_status mcast_shorten_ttl(struct mcast_tracker *t, enum mcast_link link,
                                    const uint8_t group[16], uint64_t listener_id,
                                    uint32_t max_remaining_ms, uint64_t now_ms)
{
    if (!t || !t->initialized || !group) return MCAST_ERR_INVALID_ARG;
    if (!valid_link(link)) return MCAST_ERR_INVALID_LINK;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    uint32_t clamped = max_remaining_ms > t->cfg.max_ttl_ms ? t->cfg.max_ttl_ms : max_remaining_ms;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && e->link == link && e->listener_id == listener_id &&
            memcmp(e->group, group, 16) == 0) {
            apply_shorten(t, e, clamped, eff_now);
            return MCAST_OK;
        }
    }
    return MCAST_ERR_NOT_FOUND;
}

size_t mcast_shorten_group_ttl(struct mcast_tracker *t, enum mcast_link link,
                               const uint8_t group[16], uint32_t max_remaining_ms,
                               uint64_t now_ms)
{
    if (!t || !t->initialized || !group || !valid_link(link)) return 0;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    uint32_t clamped = max_remaining_ms > t->cfg.max_ttl_ms ? t->cfg.max_ttl_ms : max_remaining_ms;
    size_t matched = 0;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && e->link == link && memcmp(e->group, group, 16) == 0) {
            apply_shorten(t, e, clamped, eff_now);
            matched++;
        }
    }
    return matched;
}

size_t mcast_clear_link(struct mcast_tracker *t, enum mcast_link link, uint64_t now_ms)
{
    if (!t || !t->initialized) return 0;
    if (link != MCAST_LINK_NONE && !valid_link(link)) return 0;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    size_t removed = 0;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && (link == MCAST_LINK_NONE || e->link == link)) {
            memset(e, 0, sizeof(*e));
            t->stats.leaves++;
            removed++;
        }
    }
    return removed;
}

void mcast_clear_dedup(struct mcast_tracker *t)
{
    if (!t || !t->initialized) return;
    memset(t->dedup, 0, sizeof(t->dedup));
}

size_t mcast_prune(struct mcast_tracker *t, uint64_t now_ms)
{
    if (!t || !t->initialized) return 0;
    uint64_t eff_now = advance_clock(t, now_ms);
    return prune_at(t, eff_now);
}

static bool has_active_listener_at(const struct mcast_tracker *t, enum mcast_link link,
                                   const uint8_t group[16], uint64_t eff_now)
{
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        const struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && e->link == link &&
            !elapsed_at_least(e->joined_ms, e->ttl_ms, eff_now) &&
            memcmp(e->group, group, 16) == 0) {
            return true;
        }
    }
    return false;
}

bool mcast_has_listener(struct mcast_tracker *t, enum mcast_link link,
                        const uint8_t group[16], uint64_t now_ms)
{
    if (!t || !t->initialized || !group || !valid_link(link)) return false;
    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);
    return has_active_listener_at(t, link, group, eff_now);
}

size_t mcast_active_count(const struct mcast_tracker *t, enum mcast_link link, uint64_t now_ms)
{
    if (!t || !t->initialized) return 0;
    if (link != MCAST_LINK_NONE && !valid_link(link)) return 0;
    uint64_t eff_now = peek_clock(t, now_ms);
    size_t count = 0;
    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        const struct mcast_listener_entry *e = &t->listeners[i];
        if (e->active && (link == MCAST_LINK_NONE || e->link == link) &&
            !elapsed_at_least(e->joined_ms, e->ttl_ms, eff_now)) {
            count++;
        }
    }
    return count;
}

size_t mcast_dedup_count(const struct mcast_tracker *t, uint64_t now_ms)
{
    if (!t || !t->initialized) return 0;
    uint64_t eff_now = peek_clock(t, now_ms);
    size_t count = 0;
    for (size_t i = 0; i < t->cfg.dedup_capacity; i++) {
        const struct mcast_dedup_entry *d = &t->dedup[i];
        if (d->active && !elapsed_at_least(d->seen_ms, d->window_ms, eff_now)) {
            count++;
        }
    }
    return count;
}

bool mcast_next_expiry_delay_ms(const struct mcast_tracker *t, uint64_t now_ms,
                                uint64_t *delay_ms)
{
    if (!t || !t->initialized || !delay_ms) return false;
    uint64_t eff_now = peek_clock(t, now_ms);
    bool found = false;
    uint64_t min_rem = 0;

    for (size_t i = 0; i < t->cfg.max_listeners; i++) {
        const struct mcast_listener_entry *e = &t->listeners[i];
        if (!e->active) continue;
        uint64_t rem = 0;
        if (!elapsed_at_least(e->joined_ms, e->ttl_ms, eff_now)) {
            uint64_t elapsed = eff_now >= e->joined_ms ? (eff_now - e->joined_ms) : 0;
            rem = (uint64_t)e->ttl_ms - elapsed;
        }
        if (!found || rem < min_rem) {
            min_rem = rem;
            found = true;
        }
    }
    if (found) *delay_ms = min_rem;
    return found;
}

static bool dedup_check_and_insert(struct mcast_tracker *t, const uint8_t src[16],
                                   const uint8_t dst[16], uint8_t next_header,
                                   const uint8_t *payload, uint16_t payload_len,
                                   uint64_t eff_now)
{
    static const uint64_t k0_a = 0x4f70656e42524d34ULL; // "OpenBRM4"
    static const uint64_t k1_a = 0x6d63617374646564ULL; // "mcastded"
    static const uint64_t k0_b = 0x9e3779b97f4a7c15ULL;
    static const uint64_t k1_b = 0xbf58476d1ce4e5b9ULL;

    uint64_t ha = siphash24(k0_a, k1_a, payload, payload_len);
    uint64_t hb = siphash24(k0_b, k1_b, payload, payload_len);

    size_t free_idx = t->cfg.dedup_capacity;
    size_t evict_idx = 0;
    uint64_t evict_rem = UINT64_MAX;
    uint64_t evict_seq = UINT64_MAX;

    for (size_t i = 0; i < t->cfg.dedup_capacity; i++) {
        struct mcast_dedup_entry *d = &t->dedup[i];
        if (!d->active) {
            if (free_idx == t->cfg.dedup_capacity) free_idx = i;
            continue;
        }
        if (d->next_header == next_header && d->payload_len == payload_len &&
            d->hash_a == ha && d->hash_b == hb &&
            memcmp(d->src, src, 16) == 0 && memcmp(d->dst, dst, 16) == 0) {
            return true; // Duplicate suppressed; fixed window is not extended.
        }
        uint64_t elapsed = eff_now >= d->seen_ms ? (eff_now - d->seen_ms) : 0;
        uint64_t rem = elapsed >= d->window_ms ? 0 : ((uint64_t)d->window_ms - elapsed);
        if (rem < evict_rem || (rem == evict_rem && d->seq < evict_seq)) {
            evict_rem = rem;
            evict_seq = d->seq;
            evict_idx = i;
        }
    }

    size_t target = free_idx;
    if (target == t->cfg.dedup_capacity) {
        target = evict_idx;
        t->stats.dedup_evictions++;
    }

    struct mcast_dedup_entry *slot = &t->dedup[target];
    slot->active = true;
    memcpy(slot->src, src, 16);
    memcpy(slot->dst, dst, 16);
    slot->payload_len = payload_len;
    slot->next_header = next_header;
    slot->hash_a = ha;
    slot->hash_b = hb;
    slot->seen_ms = eff_now;
    slot->window_ms = t->cfg.dedup_window_ms;
    slot->seq = ++t->dedup_seq;
    return false;
}

static uint32_t sum_be16_words(const uint8_t *buf, size_t len)
{
    uint32_t sum = 0;
    size_t i = 0;
    for (; i + 1u < len; i += 2u) {
        sum += ((uint32_t)buf[i] << 8) | buf[i + 1u];
    }
    if (i < len) {
        sum += (uint32_t)buf[i] << 8;
    }
    return sum;
}

// RFC 8200 Section 8.1 / RFC 4443 Section 2.3 one's-complement checksum over
// the IPv6 pseudo-header and upper-layer payload (excluding link padding).
uint16_t mcast_ipv6_checksum(const uint8_t src[16], const uint8_t dst[16],
                             uint8_t next_header, const uint8_t *payload, uint16_t payload_len)
{
    uint32_t sum = 0;
    sum += sum_be16_words(src, 16u);
    sum += sum_be16_words(dst, 16u);
    sum += (uint32_t)payload_len;
    sum += (uint32_t)next_header;
    sum += sum_be16_words(payload, payload_len);

    while (sum >> 16) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return (uint16_t)(~sum & 0xffffu);
}

static bool protocol_allowed(const struct mcast_config *cfg,
                             const uint8_t src[16], const uint8_t dst[16],
                             uint8_t next_header, const uint8_t *payload,
                             uint16_t payload_len)
{
    // Exclude extension headers (0, 43, 44, 50, 51, 60, ...), TCP (6), No Next Header (59),
    // and link-control ICMPv6 (MLD, ND, errors).
    if (next_header == 17u) { // UDP (Matter group commands, CoAP, etc.)
        if (payload_len < 8u) return false;
        uint16_t dst_port = (uint16_t)(((uint16_t)payload[2] << 8) | payload[3]);
        uint16_t udp_len = (uint16_t)(((uint16_t)payload[4] << 8) | payload[5]);
        uint16_t udp_cksum = (uint16_t)(((uint16_t)payload[6] << 8) | payload[7]);
        // RFC 8200 Section 8.1 forbids zero IPv6 UDP checksums and requires
        // pseudo-header checksum verification.
        if (dst_port == 0u || udp_len != payload_len || udp_cksum == 0u) return false;
        return mcast_ipv6_checksum(src, dst, next_header, payload, payload_len) == 0u;
    }
    if (next_header == 58u) { // ICMPv6
        if (!cfg->allow_icmp_echo || payload_len < 8u) return false;
        // Echo Request (128, code 0) only; Echo Replies are unicast, MLD/ND stay link-local.
        if (payload[0] != 128u || payload[1] != 0u) return false;
        return mcast_ipv6_checksum(src, dst, next_header, payload, payload_len) == 0u;
    }
    return false;
}

struct mcast_decision mcast_decide(struct mcast_tracker *t, enum mcast_link ingress,
                                   const uint8_t *pkt, size_t pkt_len, uint64_t now_ms)
{
    struct mcast_decision out = { .egress = MCAST_LINK_NONE, .reason = MCAST_DENY_MALFORMED, .scope = 0 };
    if (!t || !t->initialized) {
        out.reason = MCAST_DENY_DISABLED;
        return out;
    }

    if (!t->enabled) {
        t->stats.denied_disabled++;
        out.reason = MCAST_DENY_DISABLED;
        return out;
    }

    if (!valid_link(ingress)) {
        t->stats.denied_malformed++;
        out.reason = MCAST_DENY_INVALID_LINK;
        return out;
    }

    if (!pkt) {
        t->stats.denied_malformed++;
        out.reason = MCAST_DENY_MALFORMED;
        return out;
    }

    uint64_t eff_now = advance_clock(t, now_ms);
    prune_at(t, eff_now);

    if (pkt_len < 40u || (pkt[0] >> 4) != 6u) {
        t->stats.denied_malformed++;
        out.reason = MCAST_DENY_MALFORMED;
        return out;
    }

    uint16_t payload_len = (uint16_t)(((uint16_t)pkt[4] << 8) | pkt[5]);
    size_t wire_len = 40u + (size_t)payload_len;
    if (wire_len > pkt_len || wire_len > MCAST_MAX_PACKET_LEN) {
        t->stats.denied_malformed++;
        out.reason = MCAST_DENY_MALFORMED;
        return out;
    }

    const uint8_t *src = pkt + 8;
    const uint8_t *dst = pkt + 24;
    if (dst[0] == 0xffu) out.scope = (uint8_t)(dst[1] & 0x0fu);

    enum mcast_status gv = mcast_validate_group(dst, t->cfg.max_scope);
    if (gv != MCAST_OK) {
        t->stats.denied_scope++;
        out.reason = gv == MCAST_ERR_NOT_MULTICAST ? MCAST_DENY_NOT_MULTICAST :
                     gv == MCAST_ERR_BAD_SCOPE ? MCAST_DENY_BAD_SCOPE : MCAST_DENY_BAD_GROUP;
        return out;
    }

    if (!valid_source_addr(&t->cfg, src) ||
        (t->cfg.has_omr_prefix && ((ingress == MCAST_LINK_THREAD) !=
                                    (memcmp(src, t->cfg.omr_prefix, 8) == 0)))) {
        t->stats.denied_source++;
        out.reason = MCAST_DENY_BAD_SOURCE;
        return out;
    }

    if (pkt[7] <= 1u) {
        t->stats.denied_hop_limit++;
        out.reason = MCAST_DENY_HOP_LIMIT;
        return out;
    }

    uint8_t next_header = pkt[6];
    const uint8_t *payload = pkt + 40;
    if (!protocol_allowed(&t->cfg, src, dst, next_header, payload, payload_len)) {
        t->stats.denied_protocol++;
        out.reason = MCAST_DENY_BAD_PROTOCOL;
        return out;
    }

    enum mcast_link egress = opposite_link(ingress);
    if (!has_active_listener_at(t, egress, dst, eff_now)) {
        t->stats.denied_no_listener++;
        out.reason = MCAST_DENY_NO_LISTENER;
        return out;
    }

    if (dedup_check_and_insert(t, src, dst, next_header, payload, payload_len, eff_now)) {
        t->stats.denied_duplicate++;
        out.reason = MCAST_DENY_DUPLICATE;
        return out;
    }

    out.egress = egress;
    out.reason = MCAST_ALLOW;
    if (egress == MCAST_LINK_THREAD) t->stats.forwarded_to_thread++;
    else t->stats.forwarded_to_ethernet++;
    return out;
}

struct mcast_stats mcast_get_stats(const struct mcast_tracker *t)
{
    struct mcast_stats zero;
    memset(&zero, 0, sizeof(zero));
    if (!t || !t->initialized) return zero;
    return t->stats;
}

const char *mcast_reason_str(enum mcast_reason reason)
{
    switch (reason) {
    case MCAST_ALLOW: return "allow";
    case MCAST_DENY_DISABLED: return "disabled";
    case MCAST_DENY_INVALID_LINK: return "invalid_link";
    case MCAST_DENY_MALFORMED: return "malformed";
    case MCAST_DENY_NOT_MULTICAST: return "not_multicast";
    case MCAST_DENY_BAD_SCOPE: return "bad_scope";
    case MCAST_DENY_BAD_GROUP: return "bad_group";
    case MCAST_DENY_BAD_SOURCE: return "bad_source";
    case MCAST_DENY_HOP_LIMIT: return "hop_limit";
    case MCAST_DENY_BAD_PROTOCOL: return "bad_protocol";
    case MCAST_DENY_NO_LISTENER: return "no_listener";
    case MCAST_DENY_DUPLICATE: return "duplicate";
    default: return "unknown";
    }
}

const char *mcast_status_str(enum mcast_status status)
{
    switch (status) {
    case MCAST_OK: return "ok";
    case MCAST_ERR_INVALID_ARG: return "invalid_arg";
    case MCAST_ERR_INVALID_LINK: return "invalid_link";
    case MCAST_ERR_INVALID_TTL: return "invalid_ttl";
    case MCAST_ERR_NOT_MULTICAST: return "not_multicast";
    case MCAST_ERR_BAD_SCOPE: return "bad_scope";
    case MCAST_ERR_BAD_GROUP: return "bad_group";
    case MCAST_ERR_FULL: return "full";
    case MCAST_ERR_NOT_FOUND: return "not_found";
    default: return "unknown";
    }
}
