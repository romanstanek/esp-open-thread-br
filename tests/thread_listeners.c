#include <arpa/inet.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "thread_listeners.h"
#include "mcast_fixture.h"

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

struct fixture {
    struct mcast_tracker t;
    struct thread_listeners a;
};

static void setup(struct fixture *f, bool active)
{
    assert(mcast_tracker_init(&f->t, NULL) == MCAST_OK);
    assert(thread_listeners_init(&f->a, NULL) == THREAD_LISTENERS_OK);
    if (active) assert(thread_listeners_set_active(&f->a, &f->t, true, 0) == 0);
}

static enum thread_listeners_status add(struct fixture *f, const uint8_t g[16], uint32_t ttl,
                                        uint64_t now)
{
    return thread_listeners_event(&f->a, &f->t, THREAD_LISTENERS_EVENT_ADDED, g, ttl, now);
}

static enum thread_listeners_status del(struct fixture *f, const uint8_t g[16], uint64_t now)
{
    return thread_listeners_event(&f->a, &f->t, THREAD_LISTENERS_EVENT_REMOVED, g, 0, now);
}

static size_t thread_count(const struct fixture *f, uint64_t now)
{
    return mcast_active_count(&f->t, MCAST_LINK_THREAD, now);
}

static size_t eth_count(const struct fixture *f, uint64_t now)
{
    return mcast_active_count(&f->t, MCAST_LINK_ETHERNET, now);
}

static void test_init_and_fail_closed(void)
{
    struct fixture f;
    uint8_t g[16];
    parse_ip6(g, "ff05::abcd");

    assert(thread_listeners_init(NULL, NULL) == THREAD_LISTENERS_ERR_INVALID_ARG);
    struct thread_listeners_config cfg = thread_listeners_config_default();
    assert(cfg.default_ttl_ms == THREAD_LISTENERS_DEFAULT_TTL_MS);
    cfg.default_ttl_ms = 0;
    memset(&f.a, 0xff, sizeof(f.a));
    assert(thread_listeners_init(&f.a, &cfg) == THREAD_LISTENERS_ERR_INVALID_ARG);
    assert(!f.a.initialized && !f.a.active);
    cfg = thread_listeners_config_default();
    cfg.max_snapshot = 0;
    assert(thread_listeners_init(&f.a, &cfg) == THREAD_LISTENERS_ERR_INVALID_ARG);
    cfg.max_snapshot = THREAD_LISTENERS_MAX_SNAPSHOT + 1u;
    assert(thread_listeners_init(&f.a, &cfg) == THREAD_LISTENERS_ERR_INVALID_ARG);

    // Uninitialized adapter or tracker: nothing happens.
    assert(mcast_tracker_init(&f.t, NULL) == MCAST_OK);
    assert(add(&f, g, 0, 1) == THREAD_LISTENERS_ERR_INVALID_ARG);
    assert(thread_listeners_set_active(&f.a, &f.t, true, 1) == 0);
    assert(!thread_listeners_is_active(&f.a));
    assert(thread_listeners_reset(&f.a, &f.t, 1) == 0);
    assert(thread_listeners_expire(&f.a, &f.t, 1) == 0);
    assert(thread_listeners_get_stats(&f.a).resets == 0);
    assert(thread_listeners_get_stats(NULL).added == 0);

    assert(thread_listeners_init(&f.a, NULL) == THREAD_LISTENERS_OK);
    struct mcast_tracker zero;
    memset(&zero, 0, sizeof(zero));
    assert(thread_listeners_event(&f.a, &zero, THREAD_LISTENERS_EVENT_ADDED, g, 0, 1) ==
           THREAD_LISTENERS_ERR_INVALID_ARG);
    assert(thread_listeners_event(&f.a, NULL, THREAD_LISTENERS_EVENT_ADDED, g, 0, 1) ==
           THREAD_LISTENERS_ERR_INVALID_ARG);
    assert(thread_listeners_event(&f.a, &f.t, THREAD_LISTENERS_EVENT_ADDED, NULL, 0, 1) ==
           THREAD_LISTENERS_ERR_INVALID_ARG);
    assert(thread_listeners_reconcile(&f.a, &f.t, NULL, 1, 1, NULL) ==
           THREAD_LISTENERS_ERR_INVALID_ARG);

    // Starts inactive: events and snapshots are rejected without mutation.
    assert(!thread_listeners_is_active(&f.a));
    assert(add(&f, g, 0, 1) == THREAD_LISTENERS_ERR_INACTIVE);
    struct thread_listeners_entry snap[1];
    memcpy(snap[0].group, g, 16);
    snap[0].ttl_ms = 0;
    struct thread_listeners_result r;
    memset(&r, 0xff, sizeof(r));
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 1, 1, &r) == THREAD_LISTENERS_ERR_INACTIVE);
    assert(r.added == 0 && r.removed == 0);
    assert(thread_count(&f, 1) == 0);
    assert(thread_listeners_get_stats(&f.a).rejected_inactive == 2);
    assert(mcast_get_stats(&f.t).joins == 0);
    puts("PASS  init validation and inactive fail-closed behavior");
}

static void test_events_and_invalid_input(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g1[16], g2[16], bad[16];
    parse_ip6(g1, "ff05::abcd");
    parse_ip6(g2, "ff04::1234");

    assert(add(&f, g1, 0, 100) == THREAD_LISTENERS_OK);
    assert(add(&f, g2, 60000, 100) == THREAD_LISTENERS_OK);
    assert(thread_count(&f, 100) == 2);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 100));
    assert(!mcast_has_listener(&f.t, MCAST_LINK_ETHERNET, g1, 100));
    // Aggregate registration: repeated ADDED refreshes rather than duplicates.
    assert(add(&f, g1, 0, 200) == THREAD_LISTENERS_OK);
    assert(thread_count(&f, 200) == 2);
    struct thread_listeners_stats s = thread_listeners_get_stats(&f.a);
    assert(s.added == 2 && s.refreshed == 1);

    // Invalid events and groups leave the tracker untouched.
    struct mcast_stats before = mcast_get_stats(&f.t);
    assert(thread_listeners_event(&f.a, &f.t, THREAD_LISTENERS_EVENT_NONE, g1, 0, 200) ==
           THREAD_LISTENERS_ERR_BAD_EVENT);
    assert(thread_listeners_event(&f.a, &f.t, (enum thread_listeners_event)3, g1, 0, 200) ==
           THREAD_LISTENERS_ERR_BAD_EVENT);
    parse_ip6(bad, "fd00::1");
    assert(add(&f, bad, 0, 200) == THREAD_LISTENERS_ERR_NOT_MULTICAST);
    assert(del(&f, bad, 200) == THREAD_LISTENERS_ERR_NOT_MULTICAST);
    static const char *const scoped[] = {"ff02::1", "ff03::fc", "ff01::1", "ff0e::1234", "ff08::1"};
    for (size_t i = 0; i < sizeof(scoped) / sizeof(scoped[0]); i++) {
        parse_ip6(bad, scoped[i]);
        assert(add(&f, bad, 0, 200) == THREAD_LISTENERS_ERR_OUT_OF_SCOPE);
    }
    parse_ip6(bad, "ff05::");
    assert(add(&f, bad, 0, 200) == THREAD_LISTENERS_ERR_BAD_GROUP);
    parse_ip6(bad, "ff35::8000:1"); // source-specific multicast
    assert(add(&f, bad, 0, 200) == THREAD_LISTENERS_ERR_BAD_GROUP);
    struct mcast_stats after = mcast_get_stats(&f.t);
    assert(memcmp(&before, &after, sizeof(before)) == 0);
    assert(thread_count(&f, 200) == 2);
    s = thread_listeners_get_stats(&f.a);
    assert(s.rejected_event == 2 && s.rejected_group == 4 && s.rejected_scope == 5);

    // Removal, including a group that was never registered.
    assert(del(&f, g1, 300) == THREAD_LISTENERS_OK);
    assert(del(&f, g1, 300) == THREAD_LISTENERS_ERR_NOT_FOUND);
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 300));
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g2, 300));
    s = thread_listeners_get_stats(&f.a);
    assert(s.removed == 1 && s.rejected_unknown == 1);

    assert(strcmp(thread_listeners_status_str(THREAD_LISTENERS_ERR_NOT_FOUND), "not_found") == 0);
    assert(strcmp(thread_listeners_status_str((enum thread_listeners_status)99), "unknown") == 0);
    puts("PASS  added, refreshed, removed and invalid events");
}

static void test_expiry_and_ttl(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g1[16], g2[16], g3[16], ge[16];
    group_n(g1, 1);
    group_n(g2, 2);
    group_n(g3, 3);
    parse_ip6(ge, "ff05::e");

    assert(thread_listeners_ttl_from_seconds(0) == 1u);
    assert(thread_listeners_ttl_from_seconds(300) == 300000u);
    assert(thread_listeners_ttl_from_seconds(4294967u) == 4294967000u);
    assert(thread_listeners_ttl_from_seconds(4294968u) == UINT32_MAX);
    assert(thread_listeners_ttl_from_seconds(UINT32_MAX) == UINT32_MAX);

    assert(add(&f, g1, 1000, 0) == THREAD_LISTENERS_OK);
    assert(add(&f, g2, 0, 0) == THREAD_LISTENERS_OK);          // default 1 h
    assert(add(&f, g3, UINT32_MAX, 0) == THREAD_LISTENERS_OK); // clamped to tracker max 1 h
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, ge, 7, 1000, 0) == MCAST_OK);

    assert(thread_listeners_expire(&f.a, &f.t, 999) == 0);
    assert(thread_count(&f, 999) == 3);
    // The Ethernet entry expires in the same pass but is not counted as Thread.
    assert(thread_listeners_expire(&f.a, &f.t, 1000) == 1);
    assert(thread_count(&f, 1000) == 2 && eth_count(&f, 1000) == 0);
    assert(mcast_get_stats(&f.t).expiries == 2);
    assert(thread_listeners_get_stats(&f.a).expired == 1);

    // A refresh restarts the timeout; an expired entry cannot be removed.
    assert(add(&f, g1, 1000, 2000) == THREAD_LISTENERS_OK);
    assert(add(&f, g1, 1000, 2900) == THREAD_LISTENERS_OK);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g1, 3899));
    assert(del(&f, g1, 3900) == THREAD_LISTENERS_ERR_NOT_FOUND);
    assert(thread_listeners_get_stats(&f.a).expired == 2);

    // Expiry seen first by an event is still attributed to the Thread link.
    assert(add(&f, g1, 10, 4000) == THREAD_LISTENERS_OK);
    assert(add(&f, g1, 10, 4010) == THREAD_LISTENERS_OK);
    struct thread_listeners_stats s = thread_listeners_get_stats(&f.a);
    assert(s.expired == 3 && s.added == 6 && s.refreshed == 1);

    // Default and clamped entries both end at the tracker's 1 h bound.
    assert(thread_listeners_expire(&f.a, &f.t, 3599999) == 1); // g1 from 4010
    assert(thread_count(&f, 3599999) == 2);
    assert(thread_listeners_expire(&f.a, &f.t, 3600000) == 2);
    assert(thread_count(&f, 3600000) == 0);

    // Clock regression is clamped by the tracker: nothing expires early or late.
    assert(add(&f, g1, 1000, 3600000) == THREAD_LISTENERS_OK);
    assert(thread_listeners_expire(&f.a, &f.t, 5) == 0);
    assert(mcast_get_stats(&f.t).clock_regressions == 1);
    assert(thread_listeners_expire(&f.a, &f.t, 3601000) == 1);

    // An Ethernet refresh can prune both links before the next adapter poll.
    uint32_t baseline = thread_listeners_get_stats(&f.a).expired;
    assert(add(&f, g1, 10, 3601000) == THREAD_LISTENERS_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, ge, 7, 10, 3601000) == MCAST_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, ge, 7, 10, 3601010) == MCAST_OK);
    assert(thread_listeners_expire(&f.a, &f.t, 3601010) == 0);
    assert(thread_listeners_get_stats(&f.a).expired == baseline + 1);
    assert(thread_listeners_expire(&f.a, &f.t, 3601020) == 0);
    assert(thread_listeners_get_stats(&f.a).expired == baseline + 1);
    struct thread_listeners replacement;
    assert(thread_listeners_init(&replacement, NULL) == THREAD_LISTENERS_OK);
    assert(thread_listeners_expire(&replacement, &f.t, 3601020) == 0);
    assert(thread_listeners_get_stats(&replacement).expired == 0);
    puts("PASS  expiry, TTL defaults, clamping and clock regression");
}

static void test_reset_and_activation(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g1[16], g2[16], ge[16];
    group_n(g1, 1);
    group_n(g2, 2);
    parse_ip6(ge, "ff05::e");

    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, ge, 7, 60000, 0) == MCAST_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, g1, 0, 60000, 0) == MCAST_OK);
    assert(add(&f, g1, 0, 0) == THREAD_LISTENERS_OK);
    assert(add(&f, g2, 0, 0) == THREAD_LISTENERS_OK);

    // Reset drops Thread entries only and keeps the adapter active.
    assert(thread_listeners_reset(&f.a, &f.t, 10) == 2);
    assert(thread_count(&f, 10) == 0 && eth_count(&f, 10) == 2);
    assert(mcast_has_listener(&f.t, MCAST_LINK_ETHERNET, g1, 10));
    assert(thread_listeners_is_active(&f.a));
    assert(thread_listeners_reset(&f.a, &f.t, 10) == 0);
    assert(add(&f, g1, 0, 20) == THREAD_LISTENERS_OK);

    // Deactivation clears and then rejects; same-state calls are no-ops.
    assert(thread_listeners_set_active(&f.a, &f.t, true, 30) == 0);
    assert(thread_count(&f, 30) == 1);
    assert(thread_listeners_set_active(&f.a, &f.t, false, 30) == 1);
    assert(thread_count(&f, 30) == 0 && eth_count(&f, 30) == 2);
    assert(add(&f, g1, 0, 40) == THREAD_LISTENERS_ERR_INACTIVE);
    assert(del(&f, g1, 40) == THREAD_LISTENERS_ERR_INACTIVE);
    assert(thread_listeners_set_active(&f.a, &f.t, false, 40) == 0);

    // Entries injected while inactive do not survive activation.
    assert(mcast_join(&f.t, MCAST_LINK_THREAD, g2, 0, 60000, 40) == MCAST_OK);
    assert(thread_listeners_set_active(&f.a, &f.t, true, 50) == 1);
    assert(thread_count(&f, 50) == 0 && eth_count(&f, 50) == 2);

    struct thread_listeners_stats s = thread_listeners_get_stats(&f.a);
    assert(s.resets == 2 && s.reset_cleared == 4 && s.expired == 0);
    puts("PASS  reset and activation clear only Thread entries");
}

static void test_reconcile(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g[6][16], ge[16];
    for (unsigned i = 0; i < 6; i++) group_n(g[i], i + 1);
    parse_ip6(ge, "ff05::e");
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, ge, 7, 60000, 0) == MCAST_OK);
    assert(add(&f, g[0], 0, 0) == THREAD_LISTENERS_OK);
    assert(add(&f, g[1], 0, 0) == THREAD_LISTENERS_OK);
    assert(add(&f, g[2], 500, 0) == THREAD_LISTENERS_OK);

    // Snapshot keeps g1, drops g0 and g2, adds g3, ignores invalid entries and
    // applies a duplicate once.
    struct thread_listeners_entry snap[6];
    memset(snap, 0, sizeof(snap));
    memcpy(snap[0].group, g[1], 16);
    snap[0].ttl_ms = 2000;
    memcpy(snap[1].group, g[3], 16);
    snap[1].ttl_ms = 2500;
    parse_ip6(snap[2].group, "ff03::fc");
    parse_ip6(snap[3].group, "fe80::1");
    memcpy(snap[4].group, g[3], 16);
    snap[4].ttl_ms = 3000;
    struct thread_listeners_result r;
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 5, 100, &r) == THREAD_LISTENERS_OK);
    assert(r.added == 1 && r.refreshed == 1 && r.removed == 2 && r.ignored == 2 && r.full == 0);
    assert(thread_count(&f, 100) == 2 && eth_count(&f, 100) == 1);
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[0], 100));
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[1], 100));
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[3], 100));
    assert(thread_listeners_get_stats(&f.a).refreshed == 1);
    // Snapshot timeouts replace the old ones.
    assert(!mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[1], 2100));
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[3], 3099));

    // Entries already expired are counted as expired, not removed.
    assert(add(&f, g[4], 100, 3099) == THREAD_LISTENERS_OK);
    struct thread_listeners_stats before = thread_listeners_get_stats(&f.a);
    assert(thread_listeners_reconcile(&f.a, &f.t, NULL, 0, 3200, &r) == THREAD_LISTENERS_OK);
    assert(r.removed == 0 && r.added == 0);
    assert(thread_listeners_get_stats(&f.a).expired == before.expired + 2);
    assert(thread_count(&f, 3200) == 0 && eth_count(&f, 3200) == 1);

    // An empty snapshot removes everything on the Thread link, even entries
    // that carry a non-aggregate listener_id.
    assert(add(&f, g[0], 0, 3200) == THREAD_LISTENERS_OK);
    assert(mcast_join(&f.t, MCAST_LINK_THREAD, g[1], 42, 60000, 3200) == MCAST_OK);
    assert(thread_listeners_reconcile(&f.a, &f.t, NULL, 0, 3300, NULL) == THREAD_LISTENERS_OK);
    assert(thread_count(&f, 3300) == 0 && eth_count(&f, 3300) == 1);

    // Oversized snapshots are rejected with zero mutations.
    struct thread_listeners_config cfg = thread_listeners_config_default();
    cfg.max_snapshot = 2;
    assert(thread_listeners_init(&f.a, &cfg) == THREAD_LISTENERS_OK);
    assert(thread_listeners_set_active(&f.a, &f.t, true, 3300) == 0);
    assert(add(&f, g[5], 0, 3300) == THREAD_LISTENERS_OK);
    struct mcast_stats tb = mcast_get_stats(&f.t);
    memset(&r, 0xff, sizeof(r));
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 3, 3400, &r) == THREAD_LISTENERS_ERR_TOO_MANY);
    struct mcast_stats ta = mcast_get_stats(&f.t);
    assert(memcmp(&tb, &ta, sizeof(tb)) == 0);
    assert(r.added == 0 && r.removed == 0 && r.ignored == 0);
    assert(mcast_has_listener(&f.t, MCAST_LINK_THREAD, g[5], 3400));
    assert(thread_listeners_get_stats(&f.a).rejected_too_many == 1);
    puts("PASS  snapshot reconcile adds, refreshes, removes and bounds input");
}

static void snap_set(struct thread_listeners_entry *e, const uint8_t g[16], uint32_t ttl)
{
    memcpy(e->group, g, 16);
    e->ttl_ms = ttl;
}

static void test_snapshot_duplicates_and_ownership(void)
{
    uint8_t g[16], other[16];
    group_n(g, 1);
    group_n(other, 2);
    struct thread_listeners_entry snap[THREAD_LISTENERS_MAX_SNAPSHOT];
    struct thread_listeners_result r;

    // A repeated group ages by its longest timeout in either order, and is
    // one registration in both the result and the stats.
    for (unsigned order = 0; order < 2; order++) {
        struct fixture f;
        setup(&f, true);
        memset(snap, 0, sizeof(snap));
        snap_set(&snap[0], g, order ? 1000 : 5000);
        snap_set(&snap[1], other, 2000);
        snap_set(&snap[2], g, order ? 5000 : 1000);
        assert(thread_listeners_reconcile(&f.a, &f.t, snap, 3, 100, &r) == THREAD_LISTENERS_OK);
        assert(r.added == 2 && r.refreshed == 0 && r.removed == 0 && r.ignored == 0 && r.full == 0);
        assert(thread_count(&f, 100) == 2);
        // Read-only counts: looking ahead must not advance the tracker clock.
        assert(thread_count(&f, 2099) == 2 && thread_count(&f, 2100) == 1);
        assert(thread_count(&f, 5099) == 1 && thread_count(&f, 5100) == 0);
        struct thread_listeners_stats s = thread_listeners_get_stats(&f.a);
        assert(s.added == 2 && s.refreshed == 0);
        assert(mcast_get_stats(&f.t).joins == 2 && mcast_get_stats(&f.t).refreshes == 0);

        // A held group repeated in the next snapshot is one refresh, and the
        // default timeout outlasts an explicit shorter one.
        snap_set(&snap[0], g, order ? THREAD_LISTENERS_TTL_DEFAULT : 1000);
        snap_set(&snap[1], g, order ? 1000 : THREAD_LISTENERS_TTL_DEFAULT);
        assert(thread_listeners_reconcile(&f.a, &f.t, snap, 2, 200, &r) == THREAD_LISTENERS_OK);
        assert(r.added == 0 && r.refreshed == 1 && r.removed == 1);
        assert(thread_count(&f, 200) == 1 && mcast_has_listener(&f.t, MCAST_LINK_THREAD, g, 200));
        assert(thread_count(&f, 200 + 3599999) == 1 && thread_count(&f, 200 + 3600000) == 0);
        assert(thread_listeners_get_stats(&f.a).refreshed == 1);
    }

    struct fixture f;
    setup(&f, true);
    size_t per_link = f.t.cfg.max_per_link;
    assert(2 * per_link + 3 <= THREAD_LISTENERS_MAX_SNAPSHOT);

    // Duplicates take no capacity: a full share listed twice still fits.
    memset(snap, 0, sizeof(snap));
    for (unsigned i = 0; i < 2 * per_link; i++) group_n(snap[i].group, 0x100 + i % per_link);
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 2 * per_link, 0, &r) == THREAD_LISTENERS_OK);
    assert(r.added == per_link && r.refreshed == 0 && r.full == 0);
    assert(thread_count(&f, 0) == per_link);

    // A group that does not fit is one capacity failure however often it is
    // listed, and the held groups keep their slots.
    for (unsigned i = 0; i < 3; i++) group_n(snap[2 * per_link + i].group, 0x900);
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 2 * per_link + 3, 1, &r) ==
           THREAD_LISTENERS_OK);
    assert(r.added == 0 && r.refreshed == per_link && r.removed == 0 && r.full == 1);
    assert(thread_listeners_get_stats(&f.a).tracker_full == 1);
    assert(mcast_get_stats(&f.t).listener_full == 1);
    assert(thread_count(&f, 1) == per_link);

    // A non-aggregate Thread entry for a snapshot group is replaced, so it
    // neither holds a second slot nor outlives the snapshot's timeout.
    setup(&f, true);
    assert(mcast_join(&f.t, MCAST_LINK_THREAD, g, 42, 60000, 0) == MCAST_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, g, 42, 60000, 0) == MCAST_OK);
    snap_set(&snap[0], g, 1000);
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 1, 10, &r) == THREAD_LISTENERS_OK);
    assert(r.removed == 1 && r.added == 1 && r.refreshed == 0);
    assert(thread_count(&f, 10) == 1 && eth_count(&f, 10) == 1);
    assert(thread_count(&f, 1009) == 1 && thread_count(&f, 1010) == 0);
    assert(eth_count(&f, 1010) == 1);

    // At capacity the replacement still fits: removals precede joins.
    setup(&f, true);
    for (unsigned i = 0; i < per_link; i++) {
        group_n(snap[i].group, 0x100 + i);
        snap[i].ttl_ms = 1000;
        assert(mcast_join(&f.t, MCAST_LINK_THREAD, snap[i].group, 42, 60000, 0) == MCAST_OK);
    }
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, per_link, 10, &r) == THREAD_LISTENERS_OK);
    assert(r.removed == per_link && r.added == per_link && r.full == 0);
    assert(thread_count(&f, 1009) == per_link && thread_count(&f, 1010) == 0);

    // A REMOVED event drops the group under every listener_id, once.
    setup(&f, true);
    assert(add(&f, g, 0, 0) == THREAD_LISTENERS_OK);
    assert(mcast_join(&f.t, MCAST_LINK_THREAD, g, 42, 60000, 0) == MCAST_OK);
    assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, g, 42, 60000, 0) == MCAST_OK);
    assert(del(&f, g, 1) == THREAD_LISTENERS_OK);
    assert(thread_count(&f, 1) == 0 && eth_count(&f, 1) == 1);
    assert(del(&f, g, 1) == THREAD_LISTENERS_ERR_NOT_FOUND);
    struct thread_listeners_stats s = thread_listeners_get_stats(&f.a);
    assert(s.removed == 1 && s.rejected_unknown == 1);
    puts("PASS  snapshot duplicates, capacity and Thread link ownership");
}

static void test_capacity_and_ethernet_isolation(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g[16];
    size_t per_link = f.t.cfg.max_per_link;

    // Fill the Ethernet share first: Thread still gets its own share.
    for (unsigned i = 0; i < per_link; i++) {
        group_n(g, 0x100 + i);
        assert(mcast_join(&f.t, MCAST_LINK_ETHERNET, g, 1, 60000, 0) == MCAST_OK);
    }
    for (unsigned i = 0; i < per_link; i++) {
        group_n(g, 0x200 + i);
        assert(add(&f, g, 0, 0) == THREAD_LISTENERS_OK);
    }
    group_n(g, 0x300);
    assert(add(&f, g, 0, 0) == THREAD_LISTENERS_ERR_FULL);
    assert(thread_listeners_get_stats(&f.a).tracker_full == 1);
    assert(thread_count(&f, 0) == per_link && eth_count(&f, 0) == per_link);
    // A refresh of a held group still succeeds at capacity.
    group_n(g, 0x200);
    assert(add(&f, g, 0, 1) == THREAD_LISTENERS_OK);

    // Reconcile with more groups than fit: removals happen first, the excess
    // is reported, and Ethernet entries are never displaced.
    struct thread_listeners_entry snap[THREAD_LISTENERS_MAX_SNAPSHOT];
    memset(snap, 0, sizeof(snap));
    for (unsigned i = 0; i < THREAD_LISTENERS_MAX_SNAPSHOT; i++) group_n(snap[i].group, 0x400 + i);
    struct thread_listeners_result r;
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, THREAD_LISTENERS_MAX_SNAPSHOT, 2, &r) ==
           THREAD_LISTENERS_OK);
    assert(r.removed == per_link && r.added == per_link);
    assert(r.full == THREAD_LISTENERS_MAX_SNAPSHOT - per_link && r.refreshed == 0);
    assert(thread_count(&f, 2) == per_link && eth_count(&f, 2) == per_link);
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, THREAD_LISTENERS_MAX_SNAPSHOT + 1u, 2, &r) ==
           THREAD_LISTENERS_ERR_TOO_MANY);

    // Soak: churn far more groups than capacity without leaking slots.
    for (unsigned i = 0; i < 5000; i++) {
        group_n(g, 0x1000 + i);
        enum thread_listeners_status st = add(&f, g, 50, 10 + i);
        assert(st == THREAD_LISTENERS_OK || st == THREAD_LISTENERS_ERR_FULL);
        if (i % 7 == 0 && st == THREAD_LISTENERS_OK) assert(del(&f, g, 10 + i) == THREAD_LISTENERS_OK);
        if (i % 500 == 499) thread_listeners_reset(&f.a, &f.t, 10 + i);
        assert(thread_count(&f, 10 + i) <= per_link);
        assert(eth_count(&f, 10 + i) == per_link);
    }
    assert(thread_listeners_reset(&f.a, &f.t, 100000) == 0);
    assert(mcast_active_count(&f.t, MCAST_LINK_NONE, 100000) == 0);
    puts("PASS  bounded capacity, Ethernet isolation and churn soak");
}

static void test_forwarding_stays_disabled(void)
{
    struct fixture f;
    setup(&f, true);
    uint8_t g[16];
    parse_ip6(g, "ff05::abcd");

    // Seed the duplicate cache through a manually enabled tracker.
    uint8_t pkt[48];
    memset(pkt, 0, sizeof(pkt));
    pkt[0] = 0x60;
    pkt[5] = 8;
    pkt[6] = 17;
    pkt[7] = 64;
    parse_ip6(pkt + 8, "2001:db8::1");
    memcpy(pkt + 24, g, 16);
    pkt[41] = 1;
    pkt[43] = 2;
    pkt[45] = 8;
    set_udp_checksum(pkt, 8);
    assert(add(&f, g, 0, 0) == THREAD_LISTENERS_OK);
    mcast_set_enabled(&f.t, true);
    assert(mcast_decide(&f.t, MCAST_LINK_ETHERNET, pkt, sizeof(pkt), 0).reason == MCAST_ALLOW);
    mcast_set_enabled(&f.t, false);
    assert(mcast_dedup_count(&f.t, 1) == 1);

    // No adapter entry point enables forwarding or clears the dedup cache.
    struct thread_listeners_entry snap[1];
    memcpy(snap[0].group, g, 16);
    snap[0].ttl_ms = 0;
    assert(add(&f, g, 0, 1) == THREAD_LISTENERS_OK);
    assert(thread_listeners_reconcile(&f.a, &f.t, snap, 1, 1, NULL) == THREAD_LISTENERS_OK);
    assert(thread_listeners_expire(&f.a, &f.t, 1) == 0);
    assert(thread_listeners_reset(&f.a, &f.t, 1) == 1);
    assert(thread_listeners_set_active(&f.a, &f.t, false, 1) == 0);
    assert(thread_listeners_set_active(&f.a, &f.t, true, 1) == 0);
    assert(add(&f, g, 0, 1) == THREAD_LISTENERS_OK);
    assert(!mcast_is_enabled(&f.t));
    assert(mcast_dedup_count(&f.t, 1) == 1);
    struct mcast_decision d = mcast_decide(&f.t, MCAST_LINK_ETHERNET, pkt, sizeof(pkt), 1);
    assert(d.reason == MCAST_DENY_DISABLED && d.egress == MCAST_LINK_NONE);
    assert(mcast_get_stats(&f.t).forwarded_to_thread == 1);
    puts("PASS  adapter never enables forwarding or clears duplicate cache");
}

int main(void)
{
    test_init_and_fail_closed();
    test_events_and_invalid_input();
    test_expiry_and_ttl();
    test_reset_and_activation();
    test_reconcile();
    test_snapshot_duplicates_and_ownership();
    test_capacity_and_ethernet_isolation();
    test_forwarding_stays_disabled();
    puts("PASS  all M4 Thread listener adapter tests");
    return 0;
}
