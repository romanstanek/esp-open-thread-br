#pragma once
#include <stdint.h>
#include "eligibility.h"

// A retained child is not evidence that the router table has recovered.
// Child IDs occupy the low ten RLOC16 bits. Bound the wait for networks
// whose only remaining peers are children.
static inline bool lab_neighbor_ready(otInstance *ot, bool snapshot, int64_t now,
                                      uint32_t retained_children[32], const struct lab_partition *partition)
{
    otNeighborInfoIterator it = OT_NEIGHBOR_INFO_ITERATOR_INIT;
    otNeighborInfo info;
    if (snapshot) memset(retained_children, 0, 32 * sizeof(*retained_children));
    while (otThreadGetNextNeighborInfo(ot, &it, &info) == OT_ERROR_NONE) {
        if (!info.mIsChild) {
            // OpenThread can retain a router and reset its age after repeated
            // missing ACKs. OpenThread prices the link using the lower
            // of its two qualities. Zero in either direction is unusable.
            otRouterInfo router;
            if (!snapshot && otThreadGetRouterInfo(ot, info.mRloc16, &router) == OT_ERROR_NONE &&
                router.mLinkEstablished && router.mLinkQualityIn && router.mLinkQualityOut) return true;
            continue;
        }
        unsigned child = info.mRloc16 & 0x3ff;
        uint32_t bit = UINT32_C(1) << (child % 32);
        // The first router sighting clears election_until_ms, even if
        // that router disappears again before the prefixes recover.
        if (snapshot) {
            retained_children[child / 32] |= bit;
        } else if (!partition->retry_until_ms ||
                   !(retained_children[child / 32] & bit) ||
                   now >= partition->retry_until_ms - LAB_ELECTION_MS + 1500) {
            return true;
        }
    }
    return false;
}

#ifdef __cplusplus
extern "C"
#endif
void lab_restart_queries(otInstance *instance);

// The caller checks that both favored prefixes are valid under the OT lock.
static inline unsigned lab_retry_queries(otInstance *ot, const otIp6Prefix *omr, int64_t now,
                                         uint32_t retained[32], struct lab_partition *partition)
{
    if (!lab_retry_due(partition, now) || otThreadGetDeviceRole(ot) != OT_DEVICE_ROLE_LEADER ||
        partition->election_until_ms || !lab_neighbor_ready(ot, false, now, retained, partition)) return 0;
    otCacheEntryIterator it = {0};
    otCacheEntryInfo entry;
    unsigned count = 0;
    otError err;
    while ((err = otThreadGetNextCacheEntry(ot, &entry, &it)) == OT_ERROR_NONE) {
        enum query_action action = lab_election_query(&entry, omr->mPrefix.mFields.m8);
        if (action == QUERY_BLOCK) return 0;
        if (action == QUERY_RESTART) count++;
    }
    if (err == OT_ERROR_NOT_FOUND && count) {
        lab_retried(partition, now);
        lab_restart_queries(ot);
        return count;
    }
    return 0;
}
