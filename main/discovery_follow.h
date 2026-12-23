#pragma once
#include <stdbool.h>
#include <stdint.h>

// Volatile discovery opt-in. The caller serializes transitions under the
// OpenThread lock and is responsible for the actual service operations.
enum lab_follow_state { FOLLOW_OFF, FOLLOW_ACTIVE, FOLLOW_PENDING };
enum lab_follow_action { LAB_FOLLOW_WAIT, LAB_FOLLOW_WITHDRAW, LAB_FOLLOW_RESTART, LAB_FOLLOW_CANCEL };

struct lab_follow {
    enum lab_follow_state state;
    unsigned session, link, epoch;
    int64_t started_ms, last_ms;
};

static inline void lab_follow_arm(struct lab_follow *f, unsigned session, unsigned link, unsigned epoch)
{
    f->state = FOLLOW_ACTIVE;
    f->session = session;
    f->link = link;
    f->epoch = epoch;
}

// direct_swap requires consecutive installed routes, the same Ethernet
// prefix, a different OMR and a working old socket. CANCEL revokes follow
// only. Normal SRP and socket ownership checks still govern teardown.
static inline enum lab_follow_action lab_follow_step(struct lab_follow *f, int64_t now_ms,
    unsigned session, unsigned link, unsigned epoch, bool ready, bool direct_swap, bool owned, bool idle)
{
    if (f->state == FOLLOW_OFF) return LAB_FOLLOW_WAIT;
    if (!ready || now_ms < 0 || session != f->session || link != f->link) goto cancel;
    if (f->state == FOLLOW_ACTIVE) {
        if (!owned) goto cancel;
        if (epoch == f->epoch && !direct_swap) return LAB_FOLLOW_WAIT;
        if (!direct_swap || epoch != f->epoch + 1) goto cancel;
        f->state = FOLLOW_PENDING;
        f->epoch = epoch;
        f->started_ms = f->last_ms = now_ms;
        return LAB_FOLLOW_WITHDRAW;
    }

    if (!idle || direct_swap || epoch != f->epoch || now_ms < f->last_ms || now_ms - f->last_ms > 1000)
        goto cancel;
    f->last_ms = now_ms;
    if (now_ms - f->started_ms < 3000) return LAB_FOLLOW_WAIT;
    // Consume the request before trying the restart. Only success re-arms.
    f->state = FOLLOW_OFF;
    return LAB_FOLLOW_RESTART;

cancel:
    f->state = FOLLOW_OFF;
    return LAB_FOLLOW_CANCEL;
}
