#pragma once
#include <stdatomic.h>

#include "listener_snapshot.h"

// Caller-owned, latest-wins handoff. Initialize before either task starts.
// Never copy, reset, or read the mailbox directly while tasks are active.
struct listener_exchange {
    atomic_flag busy;
    unsigned session;
    struct listener_snapshot_mailbox slot;
};

#define LISTENER_EXCHANGE_INIT { .busy = ATOMIC_FLAG_INIT }

// One attempt only. Contention or invalid input leaves pending data intact.
// A failed post does not revoke an older frame. Keep sending fresh snapshots
// (including role-loss markers) and enforce receiver expiry independently.
bool listener_exchange_post(struct listener_exchange *exchange, const uint8_t *frame, size_t len, unsigned session);

// Returns zero on contention, empty slot, or unsuitable output buffer.
// Apply the private copy or poll receiver expiry after this call returns.
size_t listener_exchange_take(struct listener_exchange *exchange, uint8_t *buf, size_t cap, unsigned *session);
