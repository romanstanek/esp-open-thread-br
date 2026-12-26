#include "bbr_observer.h"
#include <string.h>

static bool read_table(otInstance *instance, struct thread_listeners_entry *entries, size_t *out)
{
    otBackboneRouterMulticastListenerIterator it = OT_BACKBONE_ROUTER_MULTICAST_LISTENER_ITERATOR_INIT;
    otBackboneRouterMulticastListenerInfo info;
    size_t count = 0;
    otError err;
    while ((err = otBackboneRouterMulticastListenerGetNext(instance, &it, &info)) == OT_ERROR_NONE) {
        // Whole seconds remaining. Never turn a subsecond tail into a default lease.
        if (!info.mTimeout) continue;
        if (count == THREAD_LISTENERS_MAX_SNAPSHOT) return false;
        memcpy(entries[count].group, info.mAddress.mFields.m8, 16);
        entries[count++].ttl_ms = thread_listeners_ttl_from_seconds(info.mTimeout);
    }
    if (err != OT_ERROR_NOT_FOUND) return false;
    *out = count;
    return true;
}

enum listener_snapshot_status bbr_capture(struct bbr_producer *producer, otInstance *instance,
                                          bool attached, otBackboneRouterState role, uint64_t now_ms,
                                          uint8_t *frame, size_t cap, size_t *len)
{
    if (len) *len = 0;
    if (!producer || producer->seq == UINT64_MAX) return LISTENER_SNAPSHOT_ERR_INVALID_ARG;
    uint8_t flags = 0;
    size_t count = 0;
    if (attached && role == OT_BACKBONE_ROUTER_STATE_PRIMARY) {
        flags = LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE;
        if (!instance || !read_table(instance, producer->entries, &count)) {
            flags |= LISTENER_SNAPSHOT_FLAG_OVERFLOW;
        }
    }
    enum listener_snapshot_status status = listener_snapshot_encode(
        frame, cap, producer->seq + 1, now_ms, flags, producer->entries, count, len);
    if (status == LISTENER_SNAPSHOT_OK) producer->seq++;
    return status;
}
