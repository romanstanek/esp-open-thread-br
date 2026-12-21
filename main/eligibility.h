#pragma once
#include <stdbool.h>
#include <string.h>
#include "openthread/thread.h"
#include "openthread/thread_ftd.h"
#include "openthread/dataset.h"

#define LAB_NAME "OpenBR-Lab"

static inline bool lab_role_allowed(otDeviceRole role, bool automatic)
{
    return role == OT_DEVICE_ROLE_LEADER || (automatic && role == OT_DEVICE_ROLE_ROUTER);
}

static inline bool lab_same_dataset(const otOperationalDatasetTlvs *a, const otOperationalDatasetTlvs *b)
{
    return a->mLength && a->mLength <= sizeof(a->mTlvs) && a->mLength == b->mLength &&
           !memcmp(a->mTlvs, b->mTlvs, a->mLength);
}

enum lab_action { LAB_KEEP, LAB_CANCEL, LAB_PAUSE, LAB_RESUME };

static inline enum lab_action lab_transition(otChangedFlags flags, otDeviceRole role, bool armed)
{
    if (flags & (OT_CHANGED_ACTIVE_DATASET | OT_CHANGED_THREAD_NETWORK_NAME | OT_CHANGED_THREAD_EXT_PANID))
        return LAB_CANCEL;
    if (!(flags & OT_CHANGED_THREAD_ROLE)) return LAB_KEEP;
    if (role == OT_DEVICE_ROLE_DISABLED) return LAB_CANCEL;
    if (!armed) return lab_role_allowed(role, false) ? LAB_KEEP : LAB_CANCEL;
    return lab_role_allowed(role, true) ? LAB_RESUME : LAB_PAUSE;
}

// OpenThread derives its local Ethernet ULA from the extended PAN ID.
// A favored prefix learned from another router need not match this value.
static inline bool lab_local_prefix_matches(const uint8_t *prefix, const uint8_t *xpan)
{
    return prefix[0] == 0xfd && !memcmp(prefix + 1, xpan, 5) && !memcmp(prefix + 6, xpan + 6, 2);
}

// A lone leader can have the correct dataset and still be on the wrong
// partition. Require a neighbor continuously for three seconds before
// advertising. This cannot detect a split with neighbors on both sides.
enum { LAB_ELECTION_MS = 5000 };
struct lab_partition {
    bool tracking, stable;
    int64_t missing_until_ms;
    uint32_t id;
    int64_t since_ms;
    int64_t election_until_ms;
    bool qualified_router;
    int64_t retry_until_ms;
    int64_t next_query_ms;
    unsigned restarts;
};

// BecomeLeader clears the router table before neighbors can reattach.
// Only a live, qualified router on the same dataset may bridge this gap.
// A second partition change cannot extend the deadline.
static inline bool lab_takeover(struct lab_partition *p, uint32_t id, int64_t now_ms)
{
    if (!p->qualified_router || p->id == id) return false;
    p->qualified_router = false;
    p->missing_until_ms = 0;
    p->id = id;
    p->election_until_ms = now_ms + LAB_ELECTION_MS;
    p->retry_until_ms = now_ms + LAB_ELECTION_MS;
    p->next_query_ms = now_ms;
    p->restarts = 0;
    return true;
}

static inline bool lab_partition_ready(struct lab_partition *p, uint32_t id,
                                       bool neighbor, int64_t now_ms)
{
    if (p->tracking && p->id == id && now_ms < p->election_until_ms) {
        if (neighbor) {
            p->election_until_ms = 0;
            p->stable = true;
        }
        return true;
    }
    // Debounce only a previously qualified, unchanged partition.
    if (!p->election_until_ms && p->stable && p->id == id) {
        if (neighbor) p->missing_until_ms = 0;
        else if (!p->missing_until_ms) p->missing_until_ms = now_ms + 1500;
        if (!p->missing_until_ms || now_ms < p->missing_until_ms) return true;
    }
    if (p->election_until_ms || !neighbor || !p->tracking || p->id != id) {
        *p = (struct lab_partition){.tracking = neighbor, .id = id, .since_ms = now_ms};
        return false;
    }
    p->stable = now_ms - p->since_ms >= 3000;
    return p->stable;
}

// RestartAddressQueries operates on both pending lists. Ignore completed
// entries and refuse the batch if any pending target is outside this OMR.
enum query_action { QUERY_SKIP, QUERY_RESTART, QUERY_BLOCK };

static inline enum query_action lab_election_query(const otCacheEntryInfo *entry, const uint8_t *omr)
{
    if (entry->mState == OT_CACHE_ENTRY_STATE_CACHED || entry->mState == OT_CACHE_ENTRY_STATE_SNOOPED)
        return QUERY_SKIP;
    if ((entry->mState != OT_CACHE_ENTRY_STATE_QUERY && entry->mState != OT_CACHE_ENTRY_STATE_RETRY_QUERY) ||
        entry->mRampDown || !entry->mTimeout || memcmp(entry->mTarget.mFields.m8, omr, 8))
        return QUERY_BLOCK;
    return QUERY_RESTART;
}

static inline bool lab_retry_due(const struct lab_partition *p, int64_t now_ms)
{
    return p->restarts < 2 && now_ms >= p->next_query_ms && now_ms < p->retry_until_ms;
}

static inline void lab_retried(struct lab_partition *p, int64_t now_ms)
{
    p->restarts++;
    p->next_query_ms = now_ms + 750;
}
