#pragma once
#include <openthread/backbone_router_ftd.h>
#include "listener_snapshot.h"

// Host integration only. One serialized owner must hold the OpenThread lock,
// own the single listener callback and serialize tracker access with MLD.
// Zero-initialize once. Stop before destroying or changing the instance.
struct bbr_observer {
    otInstance *instance;
    struct mcast_tracker *tracker;
    struct thread_listeners source;
    struct thread_listeners_entry entries[THREAD_LISTENERS_MAX_SNAPSHOT];
    uint64_t sampled_ms;
    bool dirty;
};

// Supply the current BBR role on every poll and on role/attachment changes.
// False means inactive or incomplete. No partial Thread table is retained.
bool bbr_observer_poll(struct bbr_observer *o, otInstance *instance, struct mcast_tracker *tracker,
                       otBackboneRouterState role, uint64_t now_ms);
void bbr_observer_stop(struct bbr_observer *o, uint64_t now_ms);

// Independent snapshot producer. Zero-initialize once and retain across role changes.
// Capture under the OpenThread lock. OK means send the frame, including markers.
// The caller supplies attachment and role from the same sampling instant.
struct bbr_producer {
    uint64_t seq;
    struct thread_listeners_entry entries[THREAD_LISTENERS_MAX_SNAPSHOT];
};

enum listener_snapshot_status bbr_capture(struct bbr_producer *producer, otInstance *instance,
                                          bool attached, otBackboneRouterState role, uint64_t now_ms,
                                          uint8_t *frame, size_t cap, size_t *len);
