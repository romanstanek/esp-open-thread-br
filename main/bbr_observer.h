#pragma once
#include <openthread/backbone_router_ftd.h>
#include "listener_snapshot.h"

// Snapshot producer. Zero-initialize once and retain across role changes.
// Capture under the OpenThread lock. OK means send the frame, including markers.
// The caller supplies attachment and role from the same sampling instant.
struct bbr_producer {
    uint64_t seq;
    struct thread_listeners_entry entries[THREAD_LISTENERS_MAX_SNAPSHOT];
};

enum listener_snapshot_status bbr_capture(struct bbr_producer *producer, otInstance *instance,
                                          bool attached, otBackboneRouterState role, uint64_t now_ms,
                                          uint8_t *frame, size_t cap, size_t *len);
