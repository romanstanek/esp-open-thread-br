#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "listeners.h"

// Portable, bounded Thread-side multicast listener event adapter (Milestone 4).
// Translates validated Backbone Router listener events (added, removed, table
// snapshot, reset) into aggregate MCAST_LINK_THREAD entries in
// struct mcast_tracker. Pure C with no platform, lwIP, OpenThread, heap, or
// wall-clock dependencies: callers supply the same monotonic milliseconds
// they give the tracker and the Ethernet MLD snooper.
//
// Never enables forwarding in the tracker, never transmits, and never touches
// MCAST_LINK_ETHERNET entries or the duplicate suppression cache. Starts
// inactive and fails closed: events are rejected with zero tracker mutations
// until the caller marks the Thread listener source active.
//
// Every Thread entry is the aggregate registration listener_id == 0, because
// a Backbone Router reports groups, not the devices behind them.

enum {
    // Thread MLR default timeout (3600 s). Equal to MCAST_DEFAULT_MAX_TTL_MS,
    // so the tracker's clamp does not shorten it under default config.
    THREAD_LISTENERS_DEFAULT_TTL_MS = 3600000u,
    // Pass as ttl_ms to use cfg.default_ttl_ms.
    THREAD_LISTENERS_TTL_DEFAULT = 0u,
    // Upper bound on snapshot entries examined in one reconcile call.
    THREAD_LISTENERS_MAX_SNAPSHOT = 128u,
};

enum thread_listeners_status {
    THREAD_LISTENERS_OK = 0,
    THREAD_LISTENERS_ERR_INVALID_ARG,
    THREAD_LISTENERS_ERR_INACTIVE,
    THREAD_LISTENERS_ERR_BAD_EVENT,
    THREAD_LISTENERS_ERR_NOT_MULTICAST,
    THREAD_LISTENERS_ERR_OUT_OF_SCOPE,
    THREAD_LISTENERS_ERR_BAD_GROUP,
    THREAD_LISTENERS_ERR_FULL,
    THREAD_LISTENERS_ERR_NOT_FOUND,
    THREAD_LISTENERS_ERR_TOO_MANY,
};

// Deliberately not numerically equal to any OpenThread enum: the platform
// glue must map events explicitly, and a zeroed event is rejected.
enum thread_listeners_event {
    THREAD_LISTENERS_EVENT_NONE = 0,
    THREAD_LISTENERS_EVENT_ADDED = 1,
    THREAD_LISTENERS_EVENT_REMOVED = 2,
};

struct thread_listeners_config {
    uint32_t default_ttl_ms; // > 0; TTL when an event carries no timeout
    uint16_t max_snapshot;   // 1..THREAD_LISTENERS_MAX_SNAPSHOT
};

struct thread_listeners_stats {
    uint32_t added;
    uint32_t refreshed;
    uint32_t removed;           // explicit removals, including reconcile removals
    uint32_t expired;           // Thread entries that timed out in the tracker
    uint32_t resets;
    uint32_t reset_cleared;     // Thread entries dropped by reset or deactivation
    uint32_t reconciles;
    uint32_t tracker_full;
    uint32_t rejected_inactive;
    uint32_t rejected_event;
    uint32_t rejected_group;    // not multicast or malformed group
    uint32_t rejected_scope;    // valid multicast outside the tracker's scope bound
    uint32_t rejected_unknown;  // removal of a group that was not registered
    uint32_t rejected_too_many;
};

struct thread_listeners_entry {
    uint8_t group[16];
    uint32_t ttl_ms; // remaining timeout, or THREAD_LISTENERS_TTL_DEFAULT
};

struct thread_listeners_result {
    uint16_t added;
    uint16_t refreshed;
    uint16_t removed;
    uint16_t ignored; // snapshot entries rejected by group or scope validation
    uint16_t full;
};

struct thread_listeners {
    bool initialized;
    bool active;
    struct thread_listeners_config cfg;
    struct thread_listeners_stats stats;
    uint32_t seen_thread_expiries; // tracker counter at last synchronization
};

struct thread_listeners_config thread_listeners_config_default(void);

// Initialize adapter with cfg (or defaults when cfg == NULL). Starts inactive.
// On failure, leaves *a zeroed and uninitialized (fail-closed).
enum thread_listeners_status thread_listeners_init(struct thread_listeners *a,
                                                   const struct thread_listeners_config *cfg);

// Mark the Thread listener source usable (for example: attached and Primary
// Backbone Router). Any transition, in either direction, first clears every
// MCAST_LINK_THREAD entry so stale registrations never survive a role change.
// Returns the number of Thread entries cleared.
size_t thread_listeners_set_active(struct thread_listeners *a, struct mcast_tracker *tracker,
                                   bool active, uint64_t now_ms);
bool thread_listeners_is_active(const struct thread_listeners *a);

// REMOVED clears every Thread listener ID for the group.
// Apply one listener event for group. ttl_ms applies to ADDED only (a repeated
// ADDED refreshes the timeout) and is clamped by the tracker's max_ttl_ms.
// Any error leaves the tracker's listener set unchanged, apart from entries
// that were already due to expire at now_ms.
enum thread_listeners_status thread_listeners_event(struct thread_listeners *a,
                                                    struct mcast_tracker *tracker,
                                                    enum thread_listeners_event event,
                                                    const uint8_t group[16], uint32_t ttl_ms,
                                                    uint64_t now_ms);

// Make the tracker's Thread entries match a full listener table snapshot:
// entries absent from the snapshot are removed, present ones are added or
// refreshed. Repeated valid groups use their longest resolved lifetime and
// count once. Non-aggregate Thread entries are removed before joining.
// Entries failing group or scope validation are ignored and
// counted. count == 0 removes every Thread entry. A snapshot longer than
// cfg.max_snapshot is rejected with zero mutations. out may be NULL.
enum thread_listeners_status thread_listeners_reconcile(struct thread_listeners *a,
                                                        struct mcast_tracker *tracker,
                                                        const struct thread_listeners_entry *entries,
                                                        size_t count, uint64_t now_ms,
                                                        struct thread_listeners_result *out);

// Drop every MCAST_LINK_THREAD entry (for example on detach, dataset change,
// or Backbone Router restart) without changing the active flag. Ethernet
// entries and the duplicate suppression cache are preserved. Returns the
// number of Thread entries cleared.
size_t thread_listeners_reset(struct thread_listeners *a, struct mcast_tracker *tracker,
                              uint64_t now_ms);

// Expire entries due at now_ms. Returns the number of Thread entries expired.
// Ethernet entries due at now_ms are pruned by the same pass (the tracker has
// one clock) but are not counted here.
size_t thread_listeners_expire(struct thread_listeners *a, struct mcast_tracker *tracker,
                               uint64_t now_ms);

// Convert a timeout in seconds to a ttl_ms argument, saturating at UINT32_MAX.
// Zero seconds maps to 1 ms (due immediately), never to the default TTL.
uint32_t thread_listeners_ttl_from_seconds(uint32_t seconds);

struct thread_listeners_stats thread_listeners_get_stats(const struct thread_listeners *a);
const char *thread_listeners_status_str(enum thread_listeners_status status);
