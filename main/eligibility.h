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
struct lab_partition {
    bool tracking;
    uint32_t id;
    int64_t since_ms;
    int64_t election_until_ms;
    bool qualified_router;
    int64_t retry_until_ms;
};

// BecomeLeader clears the router table before neighbors can reattach.
// Only a live, qualified router on the same dataset may bridge this gap.
// A second partition change cannot extend the deadline.
static inline bool lab_takeover(struct lab_partition *p, uint32_t id, int64_t now_ms)
{
    if (!p->qualified_router || p->id == id) return false;
    p->qualified_router = false;
    p->id = id;
    p->election_until_ms = now_ms + 5000;
    p->retry_until_ms = now_ms + 8000;
    return true;
}

static inline bool lab_partition_ready(struct lab_partition *p, uint32_t id,
                                       bool neighbor, int64_t now_ms)
{
    if (p->tracking && p->id == id && now_ms < p->election_until_ms) {
        if (neighbor) p->election_until_ms = 0;
        return true;
    }
    if (!neighbor || !p->tracking || p->id != id) {
        *p = (struct lab_partition){.tracking = neighbor, .id = id, .since_ms = now_ms};
        return false;
    }
    return now_ms - p->since_ms >= 3000;
}

// OpenThread exposes only a whole-cache clear. Never discard a working
// mapping, a live query, or a retry for a different network.
static inline bool lab_election_retry(const otCacheEntryInfo *entry, const uint8_t *omr)
{
    return entry->mState == OT_CACHE_ENTRY_STATE_RETRY_QUERY && !entry->mRampDown &&
           entry->mTimeout && !memcmp(entry->mTarget.mFields.m8, omr, 8);
}
