#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "listener_snapshot.h"

enum { AUTH = LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE, OVER = LISTENER_SNAPSHOT_FLAG_OVERFLOW };

static void parse_ip6(uint8_t out[16], const char *text)
{
    assert(inet_pton(AF_INET6, text, out) == 1);
}

static void group_n(uint8_t out[16], unsigned n)
{
    parse_ip6(out, "ff05::1:0");
    out[14] = (uint8_t)(n >> 8);
    out[15] = (uint8_t)(n & 0xffu);
    if (n == 0) out[15] = 1;
}

// Independent of the production CRC so crafted frames stay honest.
static uint32_t ref_crc32(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xffffffffu;
    while (len--) {
        crc ^= *data++;
        for (int i = 0; i < 8; i++) crc = (crc & 1u) ? (crc >> 1) ^ 0xedb88320u : crc >> 1;
    }
    return crc ^ 0xffffffffu;
}

static void reseal(uint8_t *frame, size_t len)
{
    uint32_t crc = ref_crc32(frame, len - 4u);
    frame[len - 4u] = (uint8_t)(crc >> 24);
    frame[len - 3u] = (uint8_t)(crc >> 16);
    frame[len - 2u] = (uint8_t)(crc >> 8);
    frame[len - 1u] = (uint8_t)crc;
}

struct fixture {
    struct mcast_tracker t;
    struct listener_snapshot_rx rx;
    uint8_t eth_group[16];
};

// Every fixture carries one Ethernet listener that no handoff may disturb.
static void setup(struct fixture *f)
{
    assert(mcast_tracker_init(&f->t, NULL) == MCAST_OK);
    assert(listener_snapshot_rx_init(&f->rx, NULL) == LISTENER_SNAPSHOT_OK);
    parse_ip6(f->eth_group, "ff05::e");
    assert(mcast_join(&f->t, MCAST_LINK_ETHERNET, f->eth_group, 7, 3600000u, 0) == MCAST_OK);
}

static size_t thread_count(const struct fixture *f, uint64_t now)
{
    return mcast_active_count(&f->t, MCAST_LINK_THREAD, now);
}

static void check_closed(struct fixture *f, uint64_t now)
{
    assert(!listener_snapshot_is_live(&f->rx));
    assert(!thread_listeners_is_active(&f->rx.source));
    assert(thread_count(f, now) == 0);
    assert(mcast_active_count(&f->t, MCAST_LINK_ETHERNET, now) == 1);
    assert(!mcast_is_enabled(&f->t));
}

static void check_live(struct fixture *f, size_t groups, uint64_t now)
{
    assert(listener_snapshot_is_live(&f->rx));
    assert(thread_count(f, now) == groups);
    assert(mcast_active_count(&f->t, MCAST_LINK_ETHERNET, now) == 1);
    assert(!mcast_is_enabled(&f->t));
}

static size_t make(uint8_t *buf, uint64_t seq, uint64_t captured, uint8_t flags, unsigned groups,
                   uint32_t ttl)
{
    static struct thread_listeners_entry e[LISTENER_SNAPSHOT_MAX_ENTRIES];
    assert(groups <= LISTENER_SNAPSHOT_MAX_ENTRIES);
    for (unsigned i = 0; i < groups; i++) {
        group_n(e[i].group, i + 1u);
        e[i].ttl_ms = ttl;
    }
    size_t len = 0;
    assert(listener_snapshot_encode(buf, LISTENER_SNAPSHOT_MAX_LEN, seq, captured, flags, e,
                                    groups, &len) == LISTENER_SNAPSHOT_OK);
    assert(len == listener_snapshot_size(groups));
    return len;
}

// Applies from an exact-size heap copy so any overread trips the sanitizer.
static enum listener_snapshot_status apply(struct fixture *f, const uint8_t *frame, size_t len,
                                           uint64_t now, struct listener_snapshot_result *out)
{
    uint8_t *copy = malloc(len ? len : 1u);
    assert(copy);
    memcpy(copy, frame, len);
    enum listener_snapshot_status st =
        listener_snapshot_apply(&f->rx, &f->t, len ? copy : NULL, len, now, out);
    free(copy);
    return st;
}

static enum listener_snapshot_status deliver(struct fixture *f, uint64_t seq, uint64_t captured,
                                          uint8_t flags, unsigned groups, uint32_t ttl,
                                          uint64_t now)
{
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len = make(buf, seq, captured, flags, groups, ttl);
    return apply(f, buf, len, now, NULL);
}

static void test_init_and_fail_closed(void)
{
    struct fixture f;
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];

    assert(listener_snapshot_rx_init(NULL, NULL) == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    struct listener_snapshot_config cfg = listener_snapshot_config_default();
    assert(cfg.max_age_ms == LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);
    cfg.max_age_ms = 0;
    memset(&f.rx, 0xff, sizeof(f.rx));
    assert(listener_snapshot_rx_init(&f.rx, &cfg) == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(!f.rx.initialized && !f.rx.live);

    // Uninitialized consumer or tracker: nothing happens.
    size_t len = make(buf, 1, 0, AUTH, 2, 60000);
    assert(mcast_tracker_init(&f.t, NULL) == MCAST_OK);
    assert(listener_snapshot_apply(&f.rx, &f.t, buf, len, 0, NULL) ==
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(!listener_snapshot_poll(&f.rx, &f.t, 0));
    assert(listener_snapshot_stop(&f.rx, &f.t, 0) == 0);
    assert(listener_snapshot_get_stats(&f.rx).applied == 0);
    assert(mcast_active_count(&f.t, MCAST_LINK_NONE, 0) == 0);

    setup(&f);
    struct mcast_tracker blank;
    memset(&blank, 0, sizeof(blank));
    assert(listener_snapshot_apply(&f.rx, &blank, buf, len, 0, NULL) ==
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(listener_snapshot_apply(NULL, &f.t, buf, len, 0, NULL) ==
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    check_closed(&f, 0);
    assert(!listener_snapshot_poll(&f.rx, &f.t, 0));

    assert(strcmp(listener_snapshot_status_str(LISTENER_SNAPSHOT_ROLE_LOST), "role_lost") == 0);
    assert(strcmp(listener_snapshot_status_str((enum listener_snapshot_status)99), "unknown") == 0);
}

static void test_encode(void)
{
    static struct thread_listeners_entry e[LISTENER_SNAPSHOT_MAX_ENTRIES + 1u];
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN + 8u];
    uint8_t untouched[sizeof(buf)];
    for (unsigned i = 0; i < LISTENER_SNAPSHOT_MAX_ENTRIES + 1u; i++) {
        group_n(e[i].group, i + 1u);
        e[i].ttl_ms = 1000;
    }
    memset(buf, 0xa5, sizeof(buf));
    memset(untouched, 0xa5, sizeof(untouched));
    size_t len = 77;

    assert(listener_snapshot_size(0) == 28);
    assert(listener_snapshot_size(LISTENER_SNAPSHOT_MAX_ENTRIES) == LISTENER_SNAPSHOT_MAX_LEN);
    assert(listener_snapshot_size(LISTENER_SNAPSHOT_MAX_ENTRIES + 1u) == 0);

#define REJECT(expr, status)                                  \
    do {                                                      \
        len = 77;                                             \
        assert((expr) == (status));                           \
        assert(len == 0);                                     \
        assert(memcmp(buf, untouched, sizeof(buf)) == 0);     \
    } while (0)
    REJECT(listener_snapshot_encode(NULL, sizeof(buf), 1, 0, AUTH, e, 1, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(listener_snapshot_encode(buf, sizeof(buf), 1, 0, AUTH, e, 1, NULL) ==
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 0, 0, AUTH, e, 1, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, 0x04, e, 0, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, AUTH, NULL, 1, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    // Markers never carry a table.
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, 0, e, 1, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, AUTH | OVER, e, 1, &len),
           LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, AUTH, e,
                                    LISTENER_SNAPSHOT_MAX_ENTRIES + 1u, &len),
           LISTENER_SNAPSHOT_ERR_OVERFLOW);
    REJECT(listener_snapshot_encode(buf, listener_snapshot_size(3) - 1u, 1, 0, AUTH, e, 3, &len),
           LISTENER_SNAPSHOT_ERR_NO_SPACE);
    e[2].ttl_ms = 0;
    REJECT(listener_snapshot_encode(buf, sizeof(buf), 1, 0, AUTH, e, 3, &len),
           LISTENER_SNAPSHOT_ERR_MALFORMED);
    e[2].ttl_ms = 1000;
#undef REJECT

    // Exact fit, nothing written past the frame, fixed wire layout.
    assert(listener_snapshot_encode(buf, listener_snapshot_size(2), 0x0102030405060708ull,
                                    0x1112131415161718ull, AUTH, e, 2,
                                    &len) == LISTENER_SNAPSHOT_OK);
    assert(len == 68);
    assert(memcmp(buf + len, untouched, sizeof(buf) - len) == 0);
    static const uint8_t head[24] = {'T', 'L', 'S', 'H', 1, 1, 0, 2,
                                     1,   2,   3,   4,   5, 6, 7, 8,
                                     0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18};
    assert(memcmp(buf, head, sizeof(head)) == 0);
    assert(memcmp(buf + 24, e[0].group, 16) == 0);
    assert(buf[40] == 0 && buf[41] == 0 && buf[42] == 0x03 && buf[43] == 0xe8);
    uint32_t crc = ref_crc32(buf, len - 4u);
    assert(buf[64] == (uint8_t)(crc >> 24) && buf[67] == (uint8_t)crc);
    assert(ref_crc32((const uint8_t *)"123456789", 9) == 0xcbf43926u);

    assert(listener_snapshot_encode(buf, sizeof(buf), 2, 0, 0, NULL, 0, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(len == 28);
    assert(listener_snapshot_encode(buf, sizeof(buf), 2, 0, AUTH, e, LISTENER_SNAPSHOT_MAX_ENTRIES,
                                    &len) == LISTENER_SNAPSHOT_OK);
    assert(len == LISTENER_SNAPSHOT_MAX_LEN);
}

static void test_apply_and_replace(void)
{
    struct fixture f;
    struct listener_snapshot_result r;
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    uint8_t g1[16], g3[16], g4[16];
    group_n(g1, 1);
    group_n(g3, 3);
    group_n(g4, 4);
    setup(&f);

    size_t len = make(buf, 1, 1000, AUTH, 3, 60000);
    assert(apply(&f, buf, len, 1000, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.table.added == 3 && r.table.removed == 0 && r.transit_expired == 0);
    // Rejected calls must not age the valid snapshot or move its clock.
    size_t n = len;
    assert(listener_snapshot_prepare(&f.rx, &f.t, MCAST_LINK_THREAD, buf, &n, 999999).reason == MCAST_DENY_DISABLED);
    assert(f.rx.live && f.t.last_now_ms == 1000);
    mcast_set_enabled(&f.t, true);
    assert(listener_snapshot_prepare(&f.rx, &f.t, MCAST_LINK_NONE, buf, &n, 999999).reason == MCAST_DENY_INVALID_LINK);
    assert(listener_snapshot_prepare(&f.rx, &f.t, MCAST_LINK_THREAD, NULL, &n, 999999).reason == MCAST_DENY_MALFORMED);
    assert(listener_snapshot_prepare(&f.rx, &f.t, MCAST_LINK_THREAD, buf, NULL, 999999).reason == MCAST_DENY_MALFORMED);
    assert(f.rx.live && f.t.last_now_ms == 1000);
    mcast_set_enabled(&f.t, false);
    check_live(&f, 3, 1000);
    assert(thread_listeners_is_active(&f.rx.source));
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g3, 1000));
    assert(!mcast_has_listener(&f.t, MCAST_LINK_ETHERNET, g3, 1000));
    for (size_t i = 0; i < MCAST_MAX_LISTENERS; i++) {
        if (f.t.listeners[i].active && f.t.listeners[i].link == MCAST_LINK_THREAD) {
            assert(f.t.listeners[i].listener_id == 0);
        }
    }

    // A later snapshot is the whole truth: missing groups go, the rest refresh.
    len = make(buf, 2, 2000, AUTH, 1, 60000);
    assert(apply(&f, buf, len, 2000, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.table.refreshed == 1 && r.table.removed == 2 && r.table.added == 0);
    check_live(&f, 1, 2000);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 2000));
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g3, 2000));

    // An empty authoritative table is a valid, live view.
    assert(deliver(&f, 3, 3000, AUTH, 0, 0, 3000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 0, 3000);
    assert(deliver(&f, 4, 4000, AUTH, 4, 60000, 4000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 4, 4000);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g4, 4000));

    // Out-of-scope and non-multicast groups are filtered, not fatal. A
    // repeated group counts once.
    struct thread_listeners_entry e[5];
    memset(e, 0, sizeof(e));
    group_n(e[0].group, 1);
    parse_ip6(e[1].group, "ff02::fb");
    parse_ip6(e[2].group, "ff0e::1234");
    parse_ip6(e[3].group, "fd00::1");
    group_n(e[4].group, 1);
    for (int i = 0; i < 5; i++) e[i].ttl_ms = 60000;
    assert(listener_snapshot_encode(buf, sizeof(buf), 5, 5000, AUTH, e, 5, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 5000, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.table.ignored == 3 && r.table.refreshed == 1 && r.table.removed == 3);
    check_live(&f, 1, 5000);

    struct listener_snapshot_stats s = listener_snapshot_get_stats(&f.rx);
    assert(s.applied == 5 && s.replayed == 0 && s.malformed == 0);

    assert(listener_snapshot_stop(&f.rx, &f.t, 5000) == 1);
    check_closed(&f, 5000);
    assert(deliver(&f, 5, 5000, AUTH, 1, 60000, 5000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    check_closed(&f, 5000);
    assert(deliver(&f, 6, 5000, AUTH, 1, 60000, 5000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 1, 5000);
}

static void test_transit_ageing(void)
{
    struct fixture f;
    struct listener_snapshot_result r;
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    uint8_t g1[16], g2[16];
    group_n(g1, 1);
    group_n(g2, 2);
    struct listener_snapshot_config cfg = {.max_age_ms = 100000};
    setup(&f);
    assert(listener_snapshot_rx_init(&f.rx, &cfg) == LISTENER_SNAPSHOT_OK);

    // Captured at 1000 with 3000 ms left, applied 1500 ms later: the entry
    // must still end at 4000, not at 5500.
    struct thread_listeners_entry e[2];
    memset(e, 0, sizeof(e));
    group_n(e[0].group, 1);
    e[0].ttl_ms = 3000;
    group_n(e[1].group, 2);
    e[1].ttl_ms = 1500; // runs out exactly at apply time
    size_t len;
    assert(listener_snapshot_encode(buf, sizeof(buf), 1, 1000, AUTH, e, 2, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 2500, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.table.added == 1 && r.transit_expired == 1);
    assert(listener_snapshot_get_stats(&f.rx).transit_expired == 1);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 3999));
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g2, 2500));
    assert(listener_snapshot_poll(&f.rx, &f.t, 3999));
    assert(thread_count(&f, 3999) == 1);
    assert(listener_snapshot_poll(&f.rx, &f.t, 4000));
    assert(thread_count(&f, 4000) == 0);
    assert(thread_listeners_get_stats(&f.rx.source).expired == 1);

    // An entry already in the tracker is dropped when its refresh ran out
    // in transit.
    e[1].ttl_ms = 60000;
    assert(listener_snapshot_encode(buf, sizeof(buf), 2, 4000, AUTH, e, 2, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 4000, &r) == LISTENER_SNAPSHOT_OK);
    assert(thread_count(&f, 4000) == 2);
    e[1].ttl_ms = 10;
    assert(listener_snapshot_encode(buf, sizeof(buf), 3, 4100, AUTH, e, 2, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 4200, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.transit_expired == 1 && r.table.removed == 1 && r.table.refreshed == 1);
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g2, 4200));
    check_live(&f, 1, 4200);

    // Lifetimes above the tracker limit stay clamped by the tracker.
    e[0].ttl_ms = UINT32_MAX;
    assert(listener_snapshot_encode(buf, sizeof(buf), 4, 5000, AUTH, e, 1, &len) ==
           LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 5000, NULL) == LISTENER_SNAPSHOT_OK);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 5000 + MCAST_DEFAULT_MAX_TTL_MS - 1u));
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 5000 + MCAST_DEFAULT_MAX_TTL_MS));
}

static void test_replay_and_reorder(void)
{
    struct fixture f;
    uint8_t g2[16];
    group_n(g2, 2);
    setup(&f);

    // seq 0 can never be encoded, and a first frame needs seq >= 1.
    assert(deliver(&f, 5, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 2, 1000);
    struct mcast_stats before = mcast_get_stats(&f.t);

    // Same or older sequence: no tracker mutation at all.
    assert(deliver(&f, 5, 1000, AUTH, 0, 0, 1100) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(deliver(&f, 4, 1100, AUTH, 9, 60000, 1100) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(deliver(&f, 1, 1100, 0, 0, 0, 1100) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(deliver(&f, 3, 1100, AUTH | OVER, 0, 0, 1100) == LISTENER_SNAPSHOT_ERR_REPLAY);
    check_live(&f, 2, 1100);
    struct mcast_stats after = mcast_get_stats(&f.t);
    assert(after.joins == before.joins && after.refreshes == before.refreshes &&
           after.leaves == before.leaves);
    assert(listener_snapshot_get_stats(&f.rx).replayed == 4);

    // A rejected newer frame still supersedes older ones.
    assert(deliver(&f, 9, 9000, AUTH, 1, 60000, 1200) == LISTENER_SNAPSHOT_ERR_CLOCK);
    check_closed(&f, 1200);
    assert(deliver(&f, 8, 1200, AUTH, 1, 60000, 1200) == LISTENER_SNAPSHOT_ERR_REPLAY);
    check_closed(&f, 1200);
    assert(deliver(&f, 10, 1200, AUTH, 1, 60000, 1200) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 1, 1200);

    // Replays cannot keep an ageing view alive.
    assert(deliver(&f, 10, 1200, AUTH, 1, 60000, 1200 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS) ==
           LISTENER_SNAPSHOT_ERR_REPLAY);
    check_live(&f, 1, 1200 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);
    assert(deliver(&f, 10, 1200, AUTH, 1, 60000, 1201 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS) ==
           LISTENER_SNAPSHOT_ERR_REPLAY);
    check_closed(&f, 1201 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);
    assert(listener_snapshot_get_stats(&f.rx).aged_out == 1);

    // Highest possible sequence, then nothing can follow until reinit.
    setup(&f);
    assert(deliver(&f, UINT64_MAX, 0, AUTH, 1, 60000, 0) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 0, AUTH, 2, 60000, 0) == LISTENER_SNAPSHOT_ERR_REPLAY);
    check_live(&f, 1, 0);
}

static void test_stale(void)
{
    struct fixture f;
    const uint32_t max = LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;
    setup(&f);

    // Exactly max_age old is still accepted, one millisecond more is not.
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000 + max) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 2, 1000 + max);
    // That view was captured at 1000, so it is already at its limit.
    assert(!listener_snapshot_poll(&f.rx, &f.t, 1001 + max));
    check_closed(&f, 1001 + max);

    assert(deliver(&f, 2, 10000, AUTH, 2, 60000, 10000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 2, 10000);
    // A newer but too old frame clears the even older live view.
    assert(deliver(&f, 3, 10001, AUTH, 3, 60000, 10002 + max) == LISTENER_SNAPSHOT_ERR_STALE);
    check_closed(&f, 10002 + max);
    assert(listener_snapshot_get_stats(&f.rx).stale == 1);

    // Heartbeats keep the view live, silence drops it.
    uint64_t now = 20000;
    uint64_t seq = 10;
    assert(deliver(&f, seq++, now, AUTH, 2, 60000, now) == LISTENER_SNAPSHOT_OK);
    for (int i = 0; i < 20; i++) {
        now += 1000;
        assert(listener_snapshot_poll(&f.rx, &f.t, now));
        assert(deliver(&f, seq++, now, AUTH, 2, 60000, now) == LISTENER_SNAPSHOT_OK);
    }
    check_live(&f, 2, now);
    assert(listener_snapshot_poll(&f.rx, &f.t, now + max));
    check_live(&f, 2, now + max);
    assert(!listener_snapshot_poll(&f.rx, &f.t, now + max + 1u));
    check_closed(&f, now + max + 1u);
    assert(!listener_snapshot_poll(&f.rx, &f.t, now + max + 2u));
    assert(listener_snapshot_get_stats(&f.rx).aged_out == 2);

    // Adapter events stay rejected while the view is closed.
    uint8_t g[16];
    group_n(g, 1);
    assert(thread_listeners_event(&f.rx.source, &f.t, THREAD_LISTENERS_EVENT_ADDED, g, 1000,
                                  now + max + 2u) == THREAD_LISTENERS_ERR_INACTIVE);
    check_closed(&f, now + max + 2u);
}

static void test_role_loss(void)
{
    struct fixture f;
    setup(&f);

    assert(deliver(&f, 1, 1000, AUTH, 3, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 3, 1000);
    assert(deliver(&f, 3, 1200, 0, 0, 0, 1200) == LISTENER_SNAPSHOT_ROLE_LOST);
    check_closed(&f, 1200);
    assert(thread_listeners_get_stats(&f.rx.source).reset_cleared == 3);

    // A table read before the role was lost arrives late and stays out.
    assert(deliver(&f, 2, 1100, AUTH, 3, 60000, 1300) == LISTENER_SNAPSHOT_ERR_REPLAY);
    check_closed(&f, 1300);
    assert(!listener_snapshot_poll(&f.rx, &f.t, 1300));

    // Repeated markers are harmless and the role can be regained.
    assert(deliver(&f, 4, 1400, OVER, 0, 0, 1400) == LISTENER_SNAPSHOT_ROLE_LOST);
    check_closed(&f, 1400);
    assert(deliver(&f, 5, 1500, AUTH, 2, 60000, 1500) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 2, 1500);
    struct listener_snapshot_stats s = listener_snapshot_get_stats(&f.rx);
    assert(s.role_lost == 2 && s.applied == 2 && s.replayed == 1 && s.overflow == 0);

    // Role loss wins even when the marker itself is old.
    assert(deliver(&f, 6, 1500, 0, 0, 0, 1500 + 10u * LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS) ==
           LISTENER_SNAPSHOT_ROLE_LOST);
    check_closed(&f, 1500 + 10u * LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);
}

static void test_overflow(void)
{
    struct fixture f;
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN + LISTENER_SNAPSHOT_ENTRY_LEN];
    setup(&f);

    // Producer overflow marker.
    assert(deliver(&f, 1, 1000, AUTH, 3, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 2, 1100, AUTH | OVER, 0, 0, 1100) == LISTENER_SNAPSHOT_ERR_OVERFLOW);
    check_closed(&f, 1100);
    assert(deliver(&f, 3, 1200, AUTH, 3, 60000, 1200) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 3, 1200);

    // More in-scope groups than the Thread link may hold: no partial table.
    struct listener_snapshot_result r;
    size_t len = make(buf, 4, 1300, AUTH, 17, 60000);
    assert(apply(&f, buf, len, 1300, &r) == LISTENER_SNAPSHOT_ERR_FULL);
    assert(r.table.full == 1);
    check_closed(&f, 1300);
    assert(listener_snapshot_get_stats(&f.rx).tracker_full == 1);
    assert(deliver(&f, 5, 1400, AUTH, 16, 60000, 1400) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 16, 1400);

    // The largest frame is accepted when the surplus is out of scope.
    static struct thread_listeners_entry e[LISTENER_SNAPSHOT_MAX_ENTRIES];
    for (unsigned i = 0; i < LISTENER_SNAPSHOT_MAX_ENTRIES; i++) {
        group_n(e[i].group, i + 1u);
        if (i >= 16) e[i].group[1] = 0x02;
        e[i].ttl_ms = 60000;
    }
    assert(listener_snapshot_encode(buf, sizeof(buf), 6, 1500, AUTH, e,
                                    LISTENER_SNAPSHOT_MAX_ENTRIES, &len) == LISTENER_SNAPSHOT_OK);
    assert(apply(&f, buf, len, 1500, &r) == LISTENER_SNAPSHOT_OK);
    assert(r.table.refreshed == 16 && r.table.ignored == LISTENER_SNAPSHOT_MAX_ENTRIES - 16);
    check_live(&f, 16, 1500);

    // A crafted frame claiming one entry too many, correctly sealed.
    len = sizeof(buf);
    memset(buf + LISTENER_SNAPSHOT_MAX_LEN - 4u, 0x11, LISTENER_SNAPSHOT_ENTRY_LEN + 4u);
    buf[6] = (uint8_t)((LISTENER_SNAPSHOT_MAX_ENTRIES + 1u) >> 8);
    buf[7] = (uint8_t)(LISTENER_SNAPSHOT_MAX_ENTRIES + 1u);
    buf[15] = 7; // seq
    reseal(buf, len);
    assert(apply(&f, buf, len, 1600, NULL) == LISTENER_SNAPSHOT_ERR_OVERFLOW);
    check_closed(&f, 1600);
    assert(listener_snapshot_get_stats(&f.rx).overflow == 2);
    // Its sequence was never trusted.
    assert(deliver(&f, 7, 1700, AUTH, 1, 60000, 1700) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 1, 1700);
}

static void test_malformed(void)
{
    struct fixture f;
    uint8_t good[LISTENER_SNAPSHOT_MAX_LEN];
    uint8_t bad[LISTENER_SNAPSHOT_MAX_LEN + 1u];
    size_t len = make(good, 2, 1000, AUTH, 3, 60000);
    uint64_t malformed = 0;

    // Every single-bit error closes a live view.
    for (size_t bit = 0; bit < len * 8u; bit++) {
        setup(&f);
        assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
        memcpy(bad, good, len);
        bad[bit / 8u] ^= (uint8_t)(1u << (bit % 8u));
        assert(apply(&f, bad, len, 1000, NULL) == LISTENER_SNAPSHOT_ERR_MALFORMED);
        check_closed(&f, 1000);
        // The damaged frame did not consume its sequence number.
        assert(apply(&f, good, len, 1000, NULL) == LISTENER_SNAPSHOT_OK);
        check_live(&f, 3, 1000);
    }

    // Every truncation and a one-byte extension.
    for (size_t cut = 0; cut <= len + 1u; cut++) {
        if (cut == len) continue;
        setup(&f);
        assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
        memcpy(bad, good, len);
        bad[len] = 0;
        assert(apply(&f, bad, cut, 1000, NULL) == LISTENER_SNAPSHOT_ERR_MALFORMED);
        check_closed(&f, 1000);
        malformed++;
    }
    assert(malformed == len + 1u);

    // Correctly sealed frames that break the contract.
    struct { size_t offset; uint8_t value; } cases[] = {
        {4, 2},     // unknown version
        {5, 0x05},  // unknown flag
        {5, 0x00},  // role-loss marker with a table
        {5, 0x03},  // overflow marker with a table
        {15, 0},    // seq 0
        {24 + 19, 0}, // zero lifetime would become a default lease
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        setup(&f);
        assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
        memcpy(bad, good, len);
        if (cases[i].offset == 24 + 19) memset(bad + 24 + 16, 0, 4);
        bad[cases[i].offset] = cases[i].value;
        reseal(bad, len);
        assert(apply(&f, bad, len, 1000, NULL) == LISTENER_SNAPSHOT_ERR_MALFORMED);
        check_closed(&f, 1000);
        assert(listener_snapshot_get_stats(&f.rx).malformed == 1);
    }

    // Count disagreeing with the length, in both directions.
    for (uint8_t count = 2; count <= 4; count += 2) {
        setup(&f);
        assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
        memcpy(bad, good, len);
        bad[7] = count;
        reseal(bad, len);
        assert(apply(&f, bad, len, 1000, NULL) == LISTENER_SNAPSHOT_ERR_MALFORMED);
        check_closed(&f, 1000);
    }

    // A missing frame is damage, not a caller error to ignore.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_apply(&f.rx, &f.t, NULL, 28, 1000, NULL) ==
           LISTENER_SNAPSHOT_ERR_MALFORMED);
    check_closed(&f, 1000);
}

static void test_clock(void)
{
    struct fixture f;
    setup(&f);

    // Captured after the consumer's now: the two sides disagree on time.
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 2, 1101, AUTH, 2, 60000, 1100) == LISTENER_SNAPSHOT_ERR_CLOCK);
    check_closed(&f, 1100);

    // Consumer time behind the tracker's clock.
    assert(deliver(&f, 3, 2000, AUTH, 2, 60000, 2000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 2, 2000);
    assert(deliver(&f, 4, 1500, AUTH, 2, 60000, 1999) == LISTENER_SNAPSHOT_ERR_CLOCK);
    check_closed(&f, 2000);
    assert(f.t.last_now_ms == 2000);

    assert(deliver(&f, 5, 3000, AUTH, 2, 60000, 3000) == LISTENER_SNAPSHOT_OK);
    assert(!listener_snapshot_poll(&f.rx, &f.t, 2999));
    check_closed(&f, 3000);
    assert(listener_snapshot_get_stats(&f.rx).clock == 3);

    // A newer sequence cannot resurrect a table captured before role loss.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 1, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 2, 1200, 0, 0, 0, 1200) == LISTENER_SNAPSHOT_ROLE_LOST);
    assert(deliver(&f, 3, 1100, AUTH, 1, 60000, 1300) == LISTENER_SNAPSHOT_ERR_CLOCK);
    check_closed(&f, 1300);
    assert(deliver(&f, 4, 1200, AUTH, 1, 60000, 1300) == LISTENER_SNAPSHOT_OK);

    // Timestamps near the top of the range do not wrap.
    setup(&f);
    uint64_t top = UINT64_MAX - 10u;
    assert(deliver(&f, 1, top, AUTH, 1, 60000, top + 5u) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_is_live(&f.rx) && thread_count(&f, top + 5u) == 1);
    assert(listener_snapshot_poll(&f.rx, &f.t, UINT64_MAX));
    assert(listener_snapshot_is_live(&f.rx) && thread_count(&f, UINT64_MAX) == 1);
}

// Ethernet-side activity between frames does not disturb the handoff, and
// no failure path touches Ethernet entries or the duplicate cache.
static void test_shared_tracker(void)
{
    struct fixture f;
    uint8_t g1[16], extra[16];
    group_n(g1, 1);
    parse_ip6(extra, "ff05::e2");
    setup(&f);

    assert(deliver(&f, 1, 1000, AUTH, 2, 2000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, g1, 9, 500, 1000) == MCAST_OK);
    // Ethernet activity prunes the Thread entries when they come due.
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, extra, 9, 60000, 3000) == MCAST_OK);
    assert(thread_count(&f, 3000) == 0);
    assert(listener_snapshot_poll(&f.rx, &f.t, 3000));
    assert(thread_listeners_get_stats(&f.rx.source).expired == 2);

    assert(deliver(&f, 2, 3000, AUTH, 2, 60000, 3000) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 3, 3100, 0, 0, 0, 3100) == LISTENER_SNAPSHOT_ROLE_LOST);
    assert(thread_count(&f, 3100) == 0);
    assert(mcast_active_count(&f.t, MCAST_LINK_ETHERNET, 3100) == 2);
    assert(mcast_has_listener(&f.t, MCAST_LINK_ETHERNET, extra, 3100));
    assert(mcast_dedup_count(&f.t, 3100) == 0);
    assert(!mcast_is_enabled(&f.t));
}

// Reinitializing the consumer on a shared tracker (for example when the
// producer restarts its sequence) must still fail closed on role loss,
// markers, errors, stop, or silence, and must not attribute pre-activation
// expiries to the newly initialized adapter.
static void test_reinit_role_loss_and_expiry(void)
{
    struct fixture f;

    // Role loss after consumer reinitialization must drop stale Thread entries.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 3, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 3, 1000);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 1500, 0, 0, 0, 1500) == LISTENER_SNAPSHOT_ROLE_LOST);
    check_closed(&f, 1500);

    // Stop after consumer reinitialization must drop and report stale entries.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_stop(&f.rx, &f.t, 1500) == 2);
    check_closed(&f, 1500);

    // Overflow, stale, malformed, clock errors and silence after reinit must
    // each leave no stale Thread entries behind while preserving Ethernet.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 1500, AUTH | OVER, 0, 0, 1500) == LISTENER_SNAPSHOT_ERR_OVERFLOW);
    check_closed(&f, 1500);

    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_apply(&f.rx, &f.t, NULL, 28, 1500, NULL) ==
           LISTENER_SNAPSHOT_ERR_MALFORMED);
    check_closed(&f, 1500);

    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 1000, AUTH, 1, 60000, 1001 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS) ==
           LISTENER_SNAPSHOT_ERR_STALE);
    check_closed(&f, 1001 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);

    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 2000, AUTH, 1, 60000, 1500) == LISTENER_SNAPSHOT_ERR_CLOCK);
    check_closed(&f, 1500);

    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 2, 60000, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(!listener_snapshot_poll(&f.rx, &f.t, 1001 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS));
    check_closed(&f, 1001 + LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS);

    // An overdue Thread entry from before consumer reinitialization must not
    // be counted as an expiry of the newly activated adapter.
    setup(&f);
    assert(deliver(&f, 1, 1000, AUTH, 1, 500, 1000) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_rx_init(&f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(deliver(&f, 1, 2000, AUTH, 1, 60000, 2000) == LISTENER_SNAPSHOT_OK);
    check_live(&f, 1, 2000);
    assert(thread_listeners_get_stats(&f.rx.source).expired == 0);
}

// Producer and consumer contexts joined only by the one-slot mailbox.
struct link {
    struct fixture f;
    struct listener_snapshot_mailbox mb;
};

static enum listener_snapshot_status post(struct link *l, uint64_t seq, uint64_t captured,
                                          uint8_t flags, unsigned groups, uint32_t ttl)
{
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len = make(buf, seq, captured, flags, groups, ttl);
    return listener_snapshot_post(&l->mb, buf, len);
}

// One consumer turn: take under the (simulated) lock, then service the copy.
static bool drain(struct link *l, uint64_t now, enum listener_snapshot_status *st)
{
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len = listener_snapshot_take(&l->mb, buf, sizeof(buf));
    return listener_snapshot_service(&l->f.rx, &l->f.t, buf, len, now, st);
}

static void link_setup(struct link *l)
{
    setup(&l->f);
    memset(&l->mb, 0xa5, sizeof(l->mb));
    listener_snapshot_mailbox_init(&l->mb);
}

static void test_mailbox_post_and_take(void)
{
    struct link l;
    link_setup(&l);
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN], out[LISTENER_SNAPSHOT_MAX_LEN + 1u];
    size_t len = make(buf, 1, 0, AUTH, 3, 60000);

    listener_snapshot_mailbox_init(NULL);
    assert(listener_snapshot_post(NULL, buf, len) == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(listener_snapshot_take(NULL, out, sizeof(out)) == 0);
    assert(listener_snapshot_mailbox_get_stats(NULL).posted == 0);
    assert(listener_snapshot_take(&l.mb, out, sizeof(out)) == 0);

    // Refused posts leave an empty slot empty.
    assert(listener_snapshot_post(&l.mb, NULL, len) == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(listener_snapshot_post(&l.mb, buf, 0) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    assert(listener_snapshot_post(&l.mb, buf, 27) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    assert(listener_snapshot_post(&l.mb, out, sizeof(out)) == LISTENER_SNAPSHOT_ERR_OVERFLOW);
    uint8_t bad[LISTENER_SNAPSHOT_MAX_LEN];
    memcpy(bad, buf, len);
    bad[0] ^= 1u;
    assert(listener_snapshot_post(&l.mb, bad, len) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    bad[0] ^= 1u;
    bad[4]++;
    assert(listener_snapshot_post(&l.mb, bad, len) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    bad[4]--;
    memset(bad + 8, 0, 8); // zero sequence
    assert(listener_snapshot_post(&l.mb, bad, len) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    assert(!l.mb.pending && l.mb.last_seq == 0);
    assert(listener_snapshot_take(&l.mb, out, sizeof(out)) == 0);
    assert(listener_snapshot_mailbox_get_stats(&l.mb).rejected == 7);

    // The exact bytes come out once. A short buffer keeps the frame.
    uint8_t *exact = malloc(len);
    assert(exact);
    memcpy(exact, buf, len);
    assert(listener_snapshot_post(&l.mb, exact, len) == LISTENER_SNAPSHOT_OK);
    free(exact);
    assert(listener_snapshot_take(&l.mb, out, len - 1u) == 0);
    assert(listener_snapshot_take(&l.mb, NULL, len) == 0);
    memset(out, 0, sizeof(out));
    assert(listener_snapshot_take(&l.mb, out, len) == len);
    assert(memcmp(out, buf, len) == 0 && out[len] == 0);
    assert(listener_snapshot_take(&l.mb, out, sizeof(out)) == 0);

    // The largest frame fits.
    len = make(buf, 2, 0, AUTH, LISTENER_SNAPSHOT_MAX_ENTRIES, 60000);
    assert(len == LISTENER_SNAPSHOT_MAX_LEN);
    assert(listener_snapshot_post(&l.mb, buf, len) == LISTENER_SNAPSHOT_OK);
    assert(listener_snapshot_take(&l.mb, out, LISTENER_SNAPSHOT_MAX_LEN) == len);
    assert(memcmp(out, buf, len) == 0);

    assert(post(&l, 3, 0, AUTH, 3, 60000) == LISTENER_SNAPSHOT_OK);
    enum listener_snapshot_status st = LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    assert(drain(&l, 10, &st) && st == LISTENER_SNAPSHOT_OK);
    check_live(&l.f, 3, 10);

    struct listener_snapshot_mailbox_stats s = listener_snapshot_mailbox_get_stats(&l.mb);
    assert(s.posted == 3 && s.taken == 3 && s.superseded == 0 && s.rejected == 7);
}

static void test_mailbox_latest_wins(void)
{
    struct link l;
    link_setup(&l);
    enum listener_snapshot_status st;

    // An undelivered table is replaced by a newer role-loss marker, so the
    // consumer never activates a view the producer has already withdrawn.
    assert(post(&l, 1, 0, AUTH, 4, 60000) == LISTENER_SNAPSHOT_OK);
    assert(post(&l, 2, 10, 0, 0, 0) == LISTENER_SNAPSHOT_OK);
    assert(!drain(&l, 20, &st) && st == LISTENER_SNAPSHOT_ROLE_LOST);
    check_closed(&l.f, 20);
    assert(listener_snapshot_get_stats(&l.f.rx).applied == 0);

    // A marker followed by a newer table: only the table is delivered.
    assert(post(&l, 3, 30, AUTH | OVER, 0, 0) == LISTENER_SNAPSHOT_OK);
    assert(post(&l, 4, 40, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 50, &st) && st == LISTENER_SNAPSHOT_OK);
    check_live(&l.f, 2, 50);
    assert(listener_snapshot_get_stats(&l.f.rx).overflow == 0);

    // A late older frame cannot displace a pending marker, nor refill the
    // slot after the marker was taken.
    assert(post(&l, 7, 60, 0, 0, 0) == LISTENER_SNAPSHOT_OK);
    assert(post(&l, 6, 55, AUTH, 5, 60000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(post(&l, 7, 60, AUTH, 5, 60000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(!drain(&l, 70, &st) && st == LISTENER_SNAPSHOT_ROLE_LOST);
    assert(post(&l, 6, 55, AUTH, 5, 60000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(!l.mb.pending);
    st = LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    assert(!drain(&l, 80, &st) && st == LISTENER_SNAPSHOT_ERR_INVALID_ARG); // untouched
    check_closed(&l.f, 80);

    assert(post(&l, 8, 90, AUTH, 1, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 100, &st) && st == LISTENER_SNAPSHOT_OK);
    check_live(&l.f, 1, 100);

    struct listener_snapshot_mailbox_stats s = listener_snapshot_mailbox_get_stats(&l.mb);
    assert(s.posted == 6 && s.superseded == 2 && s.taken == 4 && s.rejected == 3);

    // Restarting the producer sequence needs both halves reinitialized.
    assert(post(&l, 1, 110, AUTH, 1, 60000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    listener_snapshot_mailbox_init(&l.mb);
    assert(listener_snapshot_rx_init(&l.f.rx, NULL) == LISTENER_SNAPSHOT_OK);
    assert(!drain(&l, 115, NULL));
    check_closed(&l.f, 115);
    assert(post(&l, 1, 120, AUTH, 3, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 130, NULL));
    check_live(&l.f, 3, 130);
}

static void test_mailbox_delay_and_silence(void)
{
    struct link l;
    link_setup(&l);
    enum listener_snapshot_status st;
    const uint32_t max_age = LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;

    // Time spent waiting in the slot counts as transit: two groups, the
    // helper gives both 1500 ms, and the drain comes 1000 ms late.
    assert(post(&l, 1, 1000, AUTH, 2, 1500) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 2000, &st) && st == LISTENER_SNAPSHOT_OK);
    check_live(&l.f, 2, 2499);
    assert(drain(&l, 2500, NULL)); // empty slot: poll expires due entries
    check_live(&l.f, 0, 2500);

    // An empty slot keeps the view only until max_age_ms after capture.
    assert(post(&l, 2, 3000, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 3000, NULL));
    assert(drain(&l, 3000 + max_age, NULL));
    check_live(&l.f, 2, 3000 + max_age);
    assert(!drain(&l, 3001 + max_age, NULL));
    check_closed(&l.f, 3001 + max_age);
    assert(listener_snapshot_get_stats(&l.f.rx).aged_out == 1);

    // A frame that waited longer than max_age_ms is refused on drain.
    assert(post(&l, 3, 10000, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(!drain(&l, 10001 + max_age, &st) && st == LISTENER_SNAPSHOT_ERR_STALE);
    check_closed(&l.f, 10001 + max_age);

    // A rejected post does not refresh a live view: it ages out.
    assert(post(&l, 4, 20000, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 20000, NULL));
    assert(post(&l, 4, 24000, AUTH, 2, 60000) == LISTENER_SNAPSHOT_ERR_REPLAY);
    assert(drain(&l, 24000, NULL));
    assert(!drain(&l, 25001, NULL));
    check_closed(&l.f, 25001);

    // Reject damage before publication and recheck after taking the copy.
    assert(post(&l, 5, 30000, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 30000, NULL));
    uint8_t buf[LISTENER_SNAPSHOT_MAX_LEN];
    size_t len = make(buf, 6, 30100, AUTH, 2, 60000);
    // A corrupt high sequence must neither replace a pending role-loss
    // marker nor permanently block the next valid publication.
    assert(post(&l, 6, 30050, 0, 0, 0) == LISTENER_SNAPSHOT_OK);
    buf[8] ^= 0x80u;
    assert(listener_snapshot_post(&l.mb, buf, len) == LISTENER_SNAPSHOT_ERR_MALFORMED);
    assert(!drain(&l, 30050, &st) && st == LISTENER_SNAPSHOT_ROLE_LOST);
    assert(post(&l, 7, 30060, AUTH, 2, 60000) == LISTENER_SNAPSHOT_OK);
    assert(drain(&l, 30060, NULL));
    len = make(buf, 8, 30100, AUTH, 2, 60000);
    struct mcast_tracker blank = {0};
    assert(!listener_snapshot_service(&l.f.rx, &blank, buf, len, 30070, &st) &&
           st == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(listener_snapshot_post(&l.mb, buf, len) == LISTENER_SNAPSHOT_OK);
    l.mb.frame[LISTENER_SNAPSHOT_HEADER_LEN] ^= 0x80u;
    assert(!drain(&l, 30100, &st) && st == LISTENER_SNAPSHOT_ERR_MALFORMED);
    check_closed(&l.f, 30100);

    // Service fails closed without a usable consumer or tracker.
    len = make(buf, 9, 30200, AUTH, 1, 60000);
    st = LISTENER_SNAPSHOT_OK;
    assert(!listener_snapshot_service(&l.f.rx, &blank, buf, len, 30200, &st) &&
           st == LISTENER_SNAPSHOT_ERR_INVALID_ARG);
    assert(!listener_snapshot_service(NULL, &l.f.t, buf, 0, 30200, NULL));
    check_closed(&l.f, 30200);
}

int main(void)
{
    test_init_and_fail_closed();
    test_encode();
    test_apply_and_replace();
    test_transit_ageing();
    test_replay_and_reorder();
    test_stale();
    test_role_loss();
    test_overflow();
    test_malformed();
    test_clock();
    test_shared_tracker();
    test_reinit_role_loss_and_expiry();
    test_mailbox_post_and_take();
    test_mailbox_latest_wins();
    test_mailbox_delay_and_silence();
    puts("PASS  serialized Thread listener handoff, expiry, ordering and role loss");
    return 0;
}
