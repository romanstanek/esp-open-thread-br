#pragma once

#include <openthread/platform/alarm-milli.h>
#include <openthread/thread_ftd.h>

enum { LAB_ROUTER_DEPTH = 8 };

struct lab_router_events {
    uint32_t count;
    uint32_t ms[LAB_ROUTER_DEPTH];
    uint8_t tag[LAB_ROUTER_DEPTH];
};

// Called mid-update. Copy only the temporary router ID and local tick.
// Never query the neighbor table from within its callback.
static inline void lab_router_record(struct lab_router_events *events, otNeighborTableEvent event,
                                     const otNeighborTableEntryInfo *entry)
{
    if (event != OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED && event != OT_NEIGHBOR_TABLE_EVENT_ROUTER_REMOVED)
        return;
    unsigned slot = events->count++ % LAB_ROUTER_DEPTH;
    events->tag[slot] = (entry->mInfo.mRouter.mRloc16 >> 10) |
                        (event == OT_NEIGHBOR_TABLE_EVENT_ROUTER_ADDED ? 0x80 : 0);
    events->ms[slot] = otPlatAlarmMilliGetNow();
}
