#include "thread_listeners.h"

#include <string.h>

// The Backbone Router reports groups, not the devices behind them.
#define THREAD_AGGREGATE_ID 0u

static bool usable(const struct thread_listeners *a, const struct mcast_tracker *tracker)
{
    return a && a->initialized && tracker && tracker->initialized;
}

// Ethernet operations can prune both links between adapter calls. Account
// for those expiries once, but return only those pruned by this call.
static size_t expire_thread(struct thread_listeners *a, struct mcast_tracker *tracker,
                            uint64_t now_ms)
{
    uint32_t before = tracker->stats.thread_expiries;
    mcast_prune(tracker, now_ms);
    uint32_t after = tracker->stats.thread_expiries;
    if (a->active) a->stats.expired += after - a->seen_thread_expiries;
    a->seen_thread_expiries = after;
    return after - before;
}

static enum thread_listeners_status check_group(struct thread_listeners *a,
                                                const struct mcast_tracker *tracker,
                                                const uint8_t group[16])
{
    switch (mcast_validate_group(group, tracker->cfg.max_scope)) {
    case MCAST_OK:
        return THREAD_LISTENERS_OK;
    case MCAST_ERR_BAD_SCOPE:
        a->stats.rejected_scope++;
        return THREAD_LISTENERS_ERR_OUT_OF_SCOPE;
    case MCAST_ERR_NOT_MULTICAST:
        a->stats.rejected_group++;
        return THREAD_LISTENERS_ERR_NOT_MULTICAST;
    default:
        a->stats.rejected_group++;
        return THREAD_LISTENERS_ERR_BAD_GROUP;
    }
}

static uint32_t resolve_ttl(const struct thread_listeners *a, uint32_t ttl_ms)
{
    return ttl_ms == THREAD_LISTENERS_TTL_DEFAULT ? a->cfg.default_ttl_ms : ttl_ms;
}

// Caller has validated group and pruned at now_ms.
static enum thread_listeners_status add_group(struct thread_listeners *a,
                                              struct mcast_tracker *tracker,
                                              const uint8_t group[16], uint32_t ttl_ms,
                                              uint64_t now_ms, bool *refreshed)
{
    uint32_t refreshes = tracker->stats.refreshes;
    enum mcast_status st = mcast_join(tracker, MCAST_LINK_THREAD, group, THREAD_AGGREGATE_ID,
                                      resolve_ttl(a, ttl_ms), now_ms);
    if (st == MCAST_ERR_FULL) {
        a->stats.tracker_full++;
        return THREAD_LISTENERS_ERR_FULL;
    }
    if (st != MCAST_OK) return THREAD_LISTENERS_ERR_INVALID_ARG;
    *refreshed = tracker->stats.refreshes != refreshes;
    if (*refreshed) {
        a->stats.refreshed++;
    } else {
        a->stats.added++;
    }
    return THREAD_LISTENERS_OK;
}

struct thread_listeners_config thread_listeners_config_default(void)
{
    struct thread_listeners_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.default_ttl_ms = THREAD_LISTENERS_DEFAULT_TTL_MS;
    cfg.max_snapshot = THREAD_LISTENERS_MAX_SNAPSHOT;
    return cfg;
}

enum thread_listeners_status thread_listeners_init(struct thread_listeners *a,
                                                   const struct thread_listeners_config *cfg)
{
    if (!a) return THREAD_LISTENERS_ERR_INVALID_ARG;
    struct thread_listeners_config c = cfg ? *cfg : thread_listeners_config_default();
    memset(a, 0, sizeof(*a));
    if (c.default_ttl_ms == 0) return THREAD_LISTENERS_ERR_INVALID_ARG;
    if (c.max_snapshot == 0 || c.max_snapshot > THREAD_LISTENERS_MAX_SNAPSHOT) {
        return THREAD_LISTENERS_ERR_INVALID_ARG;
    }
    a->cfg = c;
    a->initialized = true;
    return THREAD_LISTENERS_OK;
}

static size_t clear_thread(struct thread_listeners *a, struct mcast_tracker *tracker,
                           uint64_t now_ms)
{
    // Only charge expiries to the adapter that owned the old view.
    if (a->active) expire_thread(a, tracker, now_ms);
    size_t cleared = mcast_clear_link(tracker, MCAST_LINK_THREAD, now_ms);
    a->stats.reset_cleared += (uint32_t)cleared;
    return cleared;
}

size_t thread_listeners_set_active(struct thread_listeners *a, struct mcast_tracker *tracker,
                                   bool active, uint64_t now_ms)
{
    if (!usable(a, tracker) || a->active == active) return 0;
    size_t cleared = clear_thread(a, tracker, now_ms);
    a->seen_thread_expiries = tracker->stats.thread_expiries;
    a->active = active;
    return cleared;
}

bool thread_listeners_is_active(const struct thread_listeners *a)
{
    return a && a->initialized && a->active;
}

enum thread_listeners_status thread_listeners_event(struct thread_listeners *a,
                                                    struct mcast_tracker *tracker,
                                                    enum thread_listeners_event event,
                                                    const uint8_t group[16], uint32_t ttl_ms,
                                                    uint64_t now_ms)
{
    if (!usable(a, tracker) || !group) return THREAD_LISTENERS_ERR_INVALID_ARG;
    if (!a->active) {
        a->stats.rejected_inactive++;
        return THREAD_LISTENERS_ERR_INACTIVE;
    }
    if (event != THREAD_LISTENERS_EVENT_ADDED && event != THREAD_LISTENERS_EVENT_REMOVED) {
        a->stats.rejected_event++;
        return THREAD_LISTENERS_ERR_BAD_EVENT;
    }
    enum thread_listeners_status st = check_group(a, tracker, group);
    if (st != THREAD_LISTENERS_OK) return st;

    expire_thread(a, tracker, now_ms);
    if (event == THREAD_LISTENERS_EVENT_ADDED) {
        bool refreshed;
        return add_group(a, tracker, group, ttl_ms, now_ms, &refreshed);
    }
    // The adapter owns the whole Thread link: a removal drops the group under
    // every listener_id, so no stray registration keeps it forwarding.
    if (mcast_leave_group(tracker, MCAST_LINK_THREAD, group, now_ms) == 0) {
        a->stats.rejected_unknown++;
        return THREAD_LISTENERS_ERR_NOT_FOUND;
    }
    a->stats.removed++;
    return THREAD_LISTENERS_OK;
}

static bool in_snapshot(const struct thread_listeners_entry *entries, size_t count,
                        const uint8_t group[16])
{
    for (size_t i = 0; i < count; i++) {
        if (memcmp(entries[i].group, group, 16) == 0) return true;
    }
    return false;
}

// Longest timeout any snapshot entry from index first onward gives group, so
// a repeated group ages the same way whatever order its entries arrive in.
static uint32_t snapshot_ttl(const struct thread_listeners *a,
                             const struct thread_listeners_entry *entries, size_t count,
                             size_t first)
{
    uint32_t ttl = resolve_ttl(a, entries[first].ttl_ms);
    for (size_t i = first + 1; i < count; i++) {
        if (memcmp(entries[i].group, entries[first].group, 16) != 0) continue;
        uint32_t other = resolve_ttl(a, entries[i].ttl_ms);
        if (other > ttl) ttl = other;
    }
    return ttl;
}

enum thread_listeners_status thread_listeners_reconcile(struct thread_listeners *a,
                                                        struct mcast_tracker *tracker,
                                                        const struct thread_listeners_entry *entries,
                                                        size_t count, uint64_t now_ms,
                                                        struct thread_listeners_result *out)
{
    if (out) memset(out, 0, sizeof(*out));
    if (!usable(a, tracker) || (count > 0 && !entries)) return THREAD_LISTENERS_ERR_INVALID_ARG;
    if (!a->active) {
        a->stats.rejected_inactive++;
        return THREAD_LISTENERS_ERR_INACTIVE;
    }
    if (count > a->cfg.max_snapshot) {
        a->stats.rejected_too_many++;
        return THREAD_LISTENERS_ERR_TOO_MANY;
    }

    struct thread_listeners_result r;
    memset(&r, 0, sizeof(r));
    a->stats.reconciles++;
    expire_thread(a, tracker, now_ms);

    // Remove first so departed groups free capacity for the snapshot's joins.
    // The adapter owns the whole Thread link, whatever listener_id an entry has:
    // a non-aggregate entry goes even when its group stays, or it would hold a
    // second slot and outlive the snapshot's timeout.
    for (size_t i = 0; i < tracker->cfg.max_listeners; i++) {
        const struct mcast_listener_entry *e = &tracker->listeners[i];
        if (!e->active || e->link != MCAST_LINK_THREAD) continue;
        if (e->listener_id == THREAD_AGGREGATE_ID && in_snapshot(entries, count, e->group)) {
            continue;
        }
        uint8_t group[16];
        memcpy(group, e->group, sizeof(group));
        if (mcast_leave(tracker, MCAST_LINK_THREAD, group, e->listener_id, now_ms) == MCAST_OK) {
            a->stats.removed++;
            r.removed++;
        }
    }

    for (size_t i = 0; i < count; i++) {
        if (check_group(a, tracker, entries[i].group) != THREAD_LISTENERS_OK) {
            r.ignored++;
            continue;
        }
        // A repeated group is one registration: applied once, at its first
        // entry, and not counted again as a refresh or a capacity failure.
        if (in_snapshot(entries, i, entries[i].group)) continue;
        bool refreshed = false;
        enum thread_listeners_status st =
            add_group(a, tracker, entries[i].group, snapshot_ttl(a, entries, count, i), now_ms,
                      &refreshed);
        if (st == THREAD_LISTENERS_ERR_FULL) {
            r.full++;
        } else if (st == THREAD_LISTENERS_OK && refreshed) {
            r.refreshed++;
        } else if (st == THREAD_LISTENERS_OK) {
            r.added++;
        }
    }

    if (out) *out = r;
    return THREAD_LISTENERS_OK;
}

size_t thread_listeners_reset(struct thread_listeners *a, struct mcast_tracker *tracker,
                              uint64_t now_ms)
{
    if (!usable(a, tracker)) return 0;
    a->stats.resets++;
    return clear_thread(a, tracker, now_ms);
}

size_t thread_listeners_expire(struct thread_listeners *a, struct mcast_tracker *tracker,
                               uint64_t now_ms)
{
    if (!usable(a, tracker)) return 0;
    return expire_thread(a, tracker, now_ms);
}

uint32_t thread_listeners_ttl_from_seconds(uint32_t seconds)
{
    if (seconds == 0) return 1u;
    if (seconds > UINT32_MAX / 1000u) return UINT32_MAX;
    return seconds * 1000u;
}

struct thread_listeners_stats thread_listeners_get_stats(const struct thread_listeners *a)
{
    struct thread_listeners_stats empty;
    memset(&empty, 0, sizeof(empty));
    return a && a->initialized ? a->stats : empty;
}

const char *thread_listeners_status_str(enum thread_listeners_status status)
{
    switch (status) {
    case THREAD_LISTENERS_OK: return "ok";
    case THREAD_LISTENERS_ERR_INVALID_ARG: return "invalid_arg";
    case THREAD_LISTENERS_ERR_INACTIVE: return "inactive";
    case THREAD_LISTENERS_ERR_BAD_EVENT: return "bad_event";
    case THREAD_LISTENERS_ERR_NOT_MULTICAST: return "not_multicast";
    case THREAD_LISTENERS_ERR_OUT_OF_SCOPE: return "out_of_scope";
    case THREAD_LISTENERS_ERR_BAD_GROUP: return "bad_group";
    case THREAD_LISTENERS_ERR_FULL: return "full";
    case THREAD_LISTENERS_ERR_NOT_FOUND: return "not_found";
    case THREAD_LISTENERS_ERR_TOO_MANY: return "too_many";
    }
    return "unknown";
}
