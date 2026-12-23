#include "listener_snapshot.h"

#include <string.h>

enum {
    OFF_MAGIC = 0,
    OFF_VERSION = 4,
    OFF_FLAGS = 5,
    OFF_COUNT = 6,
    OFF_SEQ = 8,
    OFF_CAPTURED = 16,
    KNOWN_FLAGS = LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE | LISTENER_SNAPSHOT_FLAG_OVERFLOW,
};

struct header {
    uint8_t flags;
    uint16_t count;
    uint64_t seq;
    uint64_t captured_ms;
};

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

static void put32(uint8_t *p, uint32_t v)
{
    put16(p, (uint16_t)(v >> 16));
    put16(p + 2, (uint16_t)v);
}

static void put64(uint8_t *p, uint64_t v)
{
    put32(p, (uint32_t)(v >> 32));
    put32(p + 4, (uint32_t)v);
}

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static uint32_t get32(const uint8_t *p)
{
    return ((uint32_t)get16(p) << 16) | get16(p + 2);
}

static uint64_t get64(const uint8_t *p)
{
    return ((uint64_t)get32(p) << 32) | get32(p + 4);
}

static uint32_t crc32(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xffffffffu;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
        }
    }
    return ~crc;
}

// A marker frame carries no table.
static bool is_marker(uint8_t flags)
{
    return !(flags & LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE) ||
           (flags & LISTENER_SNAPSHOT_FLAG_OVERFLOW);
}

size_t listener_snapshot_size(size_t count)
{
    if (count > LISTENER_SNAPSHOT_MAX_ENTRIES) return 0;
    return LISTENER_SNAPSHOT_HEADER_LEN + count * LISTENER_SNAPSHOT_ENTRY_LEN +
           LISTENER_SNAPSHOT_TRAILER_LEN;
}

enum listener_snapshot_status listener_snapshot_encode(uint8_t *buf, size_t cap, uint64_t seq,
                                                       uint64_t captured_ms, uint8_t flags,
                                                       const struct thread_listeners_entry *entries,
                                                       size_t count, size_t *len)
{
    if (len) *len = 0;
    if (!buf || !len || seq == 0 || (flags & ~KNOWN_FLAGS) || (count > 0 && !entries)) {
        return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    }
    if (count > LISTENER_SNAPSHOT_MAX_ENTRIES) return LISTENER_SNAPSHOT_ERR_OVERFLOW;
    if (is_marker(flags) && count != 0) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    for (size_t i = 0; i < count; i++) {
        if (entries[i].ttl_ms == 0) return LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    size_t need = listener_snapshot_size(count);
    if (cap < need) return LISTENER_SNAPSHOT_ERR_NO_SPACE;

    put32(buf + OFF_MAGIC, LISTENER_SNAPSHOT_MAGIC);
    buf[OFF_VERSION] = LISTENER_SNAPSHOT_VERSION;
    buf[OFF_FLAGS] = flags;
    put16(buf + OFF_COUNT, (uint16_t)count);
    put64(buf + OFF_SEQ, seq);
    put64(buf + OFF_CAPTURED, captured_ms);
    uint8_t *p = buf + LISTENER_SNAPSHOT_HEADER_LEN;
    for (size_t i = 0; i < count; i++, p += LISTENER_SNAPSHOT_ENTRY_LEN) {
        memcpy(p, entries[i].group, 16);
        put32(p + 16, entries[i].ttl_ms);
    }
    put32(p, crc32(buf, need - LISTENER_SNAPSHOT_TRAILER_LEN));
    *len = need;
    return LISTENER_SNAPSHOT_OK;
}

// Validates everything that does not depend on consumer state. Reads no
// byte beyond len.
static enum listener_snapshot_status parse(const uint8_t *frame, size_t len, struct header *h)
{
    if (!frame || len < LISTENER_SNAPSHOT_HEADER_LEN + LISTENER_SNAPSHOT_TRAILER_LEN) {
        return LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    if (get32(frame + OFF_MAGIC) != LISTENER_SNAPSHOT_MAGIC ||
        frame[OFF_VERSION] != LISTENER_SNAPSHOT_VERSION) {
        return LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    h->flags = frame[OFF_FLAGS];
    h->count = get16(frame + OFF_COUNT);
    h->seq = get64(frame + OFF_SEQ);
    h->captured_ms = get64(frame + OFF_CAPTURED);
    // An oversized frame is refused before spending time on its checksum.
    if (len > LISTENER_SNAPSHOT_MAX_LEN) {
        return h->count > LISTENER_SNAPSHOT_MAX_ENTRIES ? LISTENER_SNAPSHOT_ERR_OVERFLOW
                                                        : LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    size_t body = len - LISTENER_SNAPSHOT_TRAILER_LEN;
    if (get32(frame + body) != crc32(frame, body)) return LISTENER_SNAPSHOT_ERR_MALFORMED;
    // Zero for a count above the maximum, which no length can match.
    if (len != listener_snapshot_size(h->count)) return LISTENER_SNAPSHOT_ERR_MALFORMED;
    if ((h->flags & ~KNOWN_FLAGS) || h->seq == 0 || (is_marker(h->flags) && h->count != 0)) {
        return LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    const uint8_t *p = frame + LISTENER_SNAPSHOT_HEADER_LEN;
    for (size_t i = 0; i < h->count; i++, p += LISTENER_SNAPSHOT_ENTRY_LEN) {
        // Zero would select the adapter's default lease.
        if (get32(p + 16) == 0) return LISTENER_SNAPSHOT_ERR_MALFORMED;
    }
    return LISTENER_SNAPSHOT_OK;
}

static bool usable(const struct listener_snapshot_rx *rx, const struct mcast_tracker *tracker)
{
    return rx && rx->initialized && tracker && tracker->initialized;
}

static bool time_regressed(const struct mcast_tracker *tracker, uint64_t now_ms)
{
    return tracker->has_time && now_ms < tracker->last_now_ms;
}

// Deactivating clears every Thread entry and rejects adapter events until
// the next complete snapshot reactivates the source.
static size_t close_view(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                         uint64_t now_ms)
{
    rx->live = false;
    // A restarted consumer can inherit a tracker from a previous producer.
    // The new adapter is already inactive, so deactivation alone is a no-op.
    if (!thread_listeners_is_active(&rx->source))
        return mcast_clear_link(tracker, MCAST_LINK_THREAD, now_ms);
    return thread_listeners_set_active(&rx->source, tracker, false, now_ms);
}

struct listener_snapshot_config listener_snapshot_config_default(void)
{
    struct listener_snapshot_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.max_age_ms = LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;
    return cfg;
}

enum listener_snapshot_status listener_snapshot_rx_init(struct listener_snapshot_rx *rx,
                                                        const struct listener_snapshot_config *cfg)
{
    if (!rx) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    struct listener_snapshot_config c = cfg ? *cfg : listener_snapshot_config_default();
    memset(rx, 0, sizeof(*rx));
    if (c.max_age_ms == 0) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    if (thread_listeners_init(&rx->source, NULL) != THREAD_LISTENERS_OK) {
        memset(rx, 0, sizeof(*rx));
        return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    }
    rx->cfg = c;
    rx->initialized = true;
    return LISTENER_SNAPSHOT_OK;
}

bool listener_snapshot_poll(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                            uint64_t now_ms)
{
    if (!usable(rx, tracker)) return false;
    if (!rx->live) {
        close_view(rx, tracker, now_ms);
        return false;
    }
    if (time_regressed(tracker, now_ms) || now_ms < rx->captured_ms) {
        rx->stats.clock++;
        close_view(rx, tracker, now_ms);
        return false;
    }
    if (now_ms - rx->captured_ms > rx->cfg.max_age_ms) {
        rx->stats.aged_out++;
        close_view(rx, tracker, now_ms);
        return false;
    }
    thread_listeners_expire(&rx->source, tracker, now_ms);
    return true;
}

enum listener_snapshot_status listener_snapshot_apply(struct listener_snapshot_rx *rx,
                                                      struct mcast_tracker *tracker,
                                                      const uint8_t *frame, size_t len,
                                                      uint64_t now_ms,
                                                      struct listener_snapshot_result *out)
{
    if (out) memset(out, 0, sizeof(*out));
    if (!usable(rx, tracker)) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;

    struct header h;
    enum listener_snapshot_status st = parse(frame, len, &h);
    if (st != LISTENER_SNAPSHOT_OK) {
        // A damaged handoff says nothing about the table, so stop trusting it.
        if (st == LISTENER_SNAPSHOT_ERR_OVERFLOW) {
            rx->stats.overflow++;
        } else {
            rx->stats.malformed++;
        }
        close_view(rx, tracker, now_ms);
        return st;
    }
    if (h.seq <= rx->last_seq) {
        // The view already reflects something newer. Replays must not keep
        // an ageing view alive either.
        rx->stats.replayed++;
        listener_snapshot_poll(rx, tracker, now_ms);
        return LISTENER_SNAPSHOT_ERR_REPLAY;
    }
    // Even a frame rejected below supersedes everything older.
    rx->last_seq = h.seq;

    if (time_regressed(tracker, now_ms) || h.captured_ms > now_ms || h.captured_ms < rx->captured_ms) {
        rx->stats.clock++;
        close_view(rx, tracker, now_ms);
        return LISTENER_SNAPSHOT_ERR_CLOCK;
    }
    // Role loss and overflow also establish a lower bound on capture time.
    rx->captured_ms = h.captured_ms;
    if (!(h.flags & LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE)) {
        rx->stats.role_lost++;
        close_view(rx, tracker, now_ms);
        return LISTENER_SNAPSHOT_ROLE_LOST;
    }
    if (h.flags & LISTENER_SNAPSHOT_FLAG_OVERFLOW) {
        rx->stats.overflow++;
        close_view(rx, tracker, now_ms);
        return LISTENER_SNAPSHOT_ERR_OVERFLOW;
    }
    uint64_t age = now_ms - h.captured_ms;
    if (age > rx->cfg.max_age_ms) {
        rx->stats.stale++;
        close_view(rx, tracker, now_ms);
        return LISTENER_SNAPSHOT_ERR_STALE;
    }

    // Lifetimes were measured at capture. Entries that ran out in transit
    // are left out, which removes them from the tracker.
    struct listener_snapshot_result r;
    memset(&r, 0, sizeof(r));
    size_t count = 0;
    const uint8_t *p = frame + LISTENER_SNAPSHOT_HEADER_LEN;
    for (size_t i = 0; i < h.count; i++, p += LISTENER_SNAPSHOT_ENTRY_LEN) {
        uint32_t ttl = get32(p + 16);
        if (ttl <= age) {
            rx->stats.transit_expired++;
            r.transit_expired++;
            continue;
        }
        memcpy(rx->entries[count].group, p, 16);
        rx->entries[count++].ttl_ms = ttl - (uint32_t)age;
    }

    thread_listeners_set_active(&rx->source, tracker, true, now_ms);
    if (thread_listeners_reconcile(&rx->source, tracker, rx->entries, count, now_ms, &r.table) !=
            THREAD_LISTENERS_OK ||
        r.table.full) {
        // Never keep a partial table.
        rx->stats.tracker_full++;
        close_view(rx, tracker, now_ms);
        if (out) *out = r;
        return LISTENER_SNAPSHOT_ERR_FULL;
    }
    rx->live = true;
    rx->stats.applied++;
    if (out) *out = r;
    return LISTENER_SNAPSHOT_OK;
}

size_t listener_snapshot_stop(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                              uint64_t now_ms)
{
    if (!usable(rx, tracker)) return 0;
    return close_view(rx, tracker, now_ms);
}

void listener_snapshot_mailbox_init(struct listener_snapshot_mailbox *mb)
{
    if (mb) memset(mb, 0, sizeof(*mb));
}

enum listener_snapshot_status listener_snapshot_post(struct listener_snapshot_mailbox *mb,
                                                     const uint8_t *frame, size_t len)
{
    if (!mb) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    // Validate before trusting the sequence. A damaged high bit could
    // otherwise suppress every subsequent update, including role loss.
    struct header h;
    enum listener_snapshot_status st;
    if (!frame) st = LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    else if (len > LISTENER_SNAPSHOT_MAX_LEN) st = LISTENER_SNAPSHOT_ERR_OVERFLOW;
    else st = parse(frame, len, &h);
    if (st == LISTENER_SNAPSHOT_OK && h.seq <= mb->last_seq) st = LISTENER_SNAPSHOT_ERR_REPLAY;
    if (st != LISTENER_SNAPSHOT_OK) {
        mb->stats.rejected++;
        return st;
    }
    if (mb->pending) mb->stats.superseded++;
    memcpy(mb->frame, frame, len);
    mb->len = (uint16_t)len;
    mb->last_seq = h.seq;
    mb->pending = true;
    mb->stats.posted++;
    return LISTENER_SNAPSHOT_OK;
}

size_t listener_snapshot_take(struct listener_snapshot_mailbox *mb, uint8_t *buf, size_t cap)
{
    if (!mb || !buf || !mb->pending || cap < mb->len) return 0;
    size_t len = mb->len;
    memcpy(buf, mb->frame, len);
    mb->pending = false;
    mb->len = 0;
    mb->stats.taken++;
    return len;
}

struct listener_snapshot_mailbox_stats
listener_snapshot_mailbox_get_stats(const struct listener_snapshot_mailbox *mb)
{
    struct listener_snapshot_mailbox_stats empty;
    memset(&empty, 0, sizeof(empty));
    return mb ? mb->stats : empty;
}

bool listener_snapshot_service(struct listener_snapshot_rx *rx, struct mcast_tracker *tracker,
                               const uint8_t *frame, size_t len, uint64_t now_ms,
                               enum listener_snapshot_status *status)
{
    if (len == 0) return listener_snapshot_poll(rx, tracker, now_ms);
    enum listener_snapshot_status st = listener_snapshot_apply(rx, tracker, frame, len, now_ms, NULL);
    if (status) *status = st;
    return st != LISTENER_SNAPSHOT_ERR_INVALID_ARG && listener_snapshot_is_live(rx);
}

bool listener_snapshot_is_live(const struct listener_snapshot_rx *rx)
{
    return rx && rx->initialized && rx->live;
}

struct listener_snapshot_stats listener_snapshot_get_stats(const struct listener_snapshot_rx *rx)
{
    struct listener_snapshot_stats empty;
    memset(&empty, 0, sizeof(empty));
    return rx && rx->initialized ? rx->stats : empty;
}

const char *listener_snapshot_status_str(enum listener_snapshot_status status)
{
    switch (status) {
    case LISTENER_SNAPSHOT_OK: return "ok";
    case LISTENER_SNAPSHOT_ERR_INVALID_ARG: return "invalid_arg";
    case LISTENER_SNAPSHOT_ERR_NO_SPACE: return "no_space";
    case LISTENER_SNAPSHOT_ERR_MALFORMED: return "malformed";
    case LISTENER_SNAPSHOT_ERR_OVERFLOW: return "overflow";
    case LISTENER_SNAPSHOT_ERR_REPLAY: return "replay";
    case LISTENER_SNAPSHOT_ERR_STALE: return "stale";
    case LISTENER_SNAPSHOT_ERR_CLOCK: return "clock";
    case LISTENER_SNAPSHOT_ERR_FULL: return "full";
    case LISTENER_SNAPSHOT_ROLE_LOST: return "role_lost";
    }
    return "unknown";
}

struct mcast_decision listener_snapshot_prepare(struct listener_snapshot_rx *rx,
                                                struct mcast_tracker *tracker,
                                                enum mcast_link ingress, uint8_t *packet,
                                                size_t *len, uint64_t now_ms)
{
    // Reject invalid calls before polling can advance the shared clock.
    // Use the tracker's own rejection reasons and counters.
    if (!mcast_is_enabled(tracker) || !packet || !len ||
        (ingress != MCAST_LINK_THREAD && ingress != MCAST_LINK_ETHERNET))
        return mcast_decide(tracker, ingress, NULL, 0, now_ms);
    if (!listener_snapshot_poll(rx, tracker, now_ms))
        return (struct mcast_decision){.reason = MCAST_DENY_DISABLED};

    struct mcast_decision result = mcast_decide(tracker, ingress, packet, *len, now_ms);
    if (result.reason == MCAST_ALLOW) {
        *len = 40u + ((size_t)packet[4] << 8) + packet[5];
        packet[7]--;
    }
    return result;
}
