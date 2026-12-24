#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <openthread/border_router.h>
#include <openthread/border_routing.h>
#include <openthread/netdata.h>
#include <openthread/thread.h>

// Owned by the automatic routing worker under the OT lock. Only watch a
// sampled low -> medium transition on the same qualified router and prefixes.
struct lab_route_repair {
    unsigned epoch;
    uint32_t partition;
    uint16_t rloc;
    bool low, watching, mismatch;
    int64_t started_ms, mismatch_ms;
};

static inline bool lab_repair_ula(const otExternalRouteConfig *route)
{
    return route->mStable && !route->mNat64 && route->mPrefix.mLength == 7 &&
           route->mPrefix.mPrefix.mFields.m8[0] == 0xfc;
}

static inline bool lab_learned_low(otInstance *ot, uint16_t rloc)
{
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otExternalRouteConfig entry;
    otError error;
    bool found = false;
    while ((error = otNetDataGetNextRoute(ot, &it, &entry)) == OT_ERROR_NONE) {
        if (entry.mRloc16 != rloc) continue;
        if (found || !lab_repair_ula(&entry) || entry.mPreference != OT_ROUTE_PREFERENCE_LOW) return false;
        found = true;
    }
    return error == OT_ERROR_NOT_FOUND && found;
}

// A true result consumes the only attempt. The caller rechecks the link
// before requesting registration. Only a later Network Data read proves it.
static inline bool lab_route_repair_due(struct lab_route_repair *r, otInstance *ot,
                                        unsigned epoch, int64_t now_ms)
{
    otRoutePreference pref = otBorderRoutingGetRoutePreference(ot);
    if (!r->low && !r->watching && pref != OT_ROUTE_PREFERENCE_LOW) return false;
    uint16_t rloc = otThreadGetRloc16(ot);
    uint32_t partition = otThreadGetPartitionId(ot);
    otNetworkDataIterator it = OT_NETWORK_DATA_ITERATOR_INIT;
    otExternalRouteConfig local;
    // A local entry can lack its final RLOC until synchronization. Check
    // ownership by RLOC only in the learned copy.
    if ((rloc & 0x3ff) || rloc >= 0xfc00 ||
        otBorderRouterGetNextRoute(ot, &it, &local) != OT_ERROR_NONE ||
        !lab_repair_ula(&local) || local.mPreference != pref ||
        otBorderRouterGetNextRoute(ot, &it, &local) != OT_ERROR_NOT_FOUND) {
        r->low = r->watching = false;
        return false;
    }
    if (pref == OT_ROUTE_PREFERENCE_LOW) {
        r->epoch = epoch;
        r->partition = partition;
        r->rloc = rloc;
        r->low = true;
        r->watching = false;
        return false;
    }
    if (pref != OT_ROUTE_PREFERENCE_MED || r->epoch != epoch || r->partition != partition || r->rloc != rloc) {
        r->low = r->watching = false;
        return false;
    }
    if (r->low) {
        r->low = r->mismatch = false;
        r->watching = true;
        r->started_ms = now_ms;
    }
    // The learned copy can still say medium at clear time, then receive
    // the old low publication several seconds later.
    if (now_ms - r->started_ms >= 30000) {
        r->watching = false;
        return false;
    }
    if (!lab_learned_low(ot, rloc)) {
        r->mismatch = false;
        return false;
    }
    if (!r->mismatch) {
        r->mismatch = true;
        r->mismatch_ms = now_ms;
    }
    if (now_ms - r->mismatch_ms < 1000) return false;
    r->watching = false;
    return true;
}
