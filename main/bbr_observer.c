#include "bbr_observer.h"
#include <string.h>

// Registration replays existing listeners synchronously. Removals can happen
// during table mutation. Defer iteration until the caller returns to poll.
static void changed(void *context, otBackboneRouterMulticastListenerEvent event, const otIp6Address *address)
{
    (void)event;
    (void)address;
    ((struct bbr_observer *)context)->dirty = true;
}

void bbr_observer_stop(struct bbr_observer *o, uint64_t now_ms)
{
    if (!o || !o->instance) return;
    otBackboneRouterSetMulticastListenerCallback(o->instance, NULL, NULL);
    thread_listeners_set_active(&o->source, o->tracker, false, now_ms);
    o->instance = NULL;
    o->tracker = NULL;
    o->dirty = false;
    o->sampled_ms = 0;
}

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

bool bbr_observer_poll(struct bbr_observer *o, otInstance *instance, struct mcast_tracker *tracker,
                       otBackboneRouterState role, uint64_t now_ms)
{
    if (!o) return false;
    if (!instance || !tracker || !tracker->initialized || now_ms < tracker->last_now_ms ||
        role != OT_BACKBONE_ROUTER_STATE_PRIMARY ||
        (o->instance && (instance != o->instance || tracker != o->tracker || now_ms < o->sampled_ms))) {
        // Stop clears the bound tracker only. A replacement can still
        // contain subscriptions inherited from an earlier observer.
        if (tracker && tracker->initialized && tracker != o->tracker)
            mcast_clear_link(tracker, MCAST_LINK_THREAD, now_ms);
        bbr_observer_stop(o, now_ms);
        return false;
    }
    if (!o->instance) {
        if (thread_listeners_init(&o->source, NULL) != THREAD_LISTENERS_OK) return false;
        o->instance = instance;
        o->tracker = tracker;
        o->sampled_ms = now_ms;
        thread_listeners_set_active(&o->source, tracker, true, now_ms);
        o->dirty = true;
        otBackboneRouterSetMulticastListenerCallback(instance, changed, o);
    }

    // Renewals of existing groups do not fire ADDED in the pinned SDK.
    if (!o->dirty && now_ms - o->sampled_ms < 1000) {
        thread_listeners_expire(&o->source, tracker, now_ms);
        return true;
    }

    size_t count;
    struct thread_listeners_result result;
    if (!read_table(instance, o->entries, &count) ||
        thread_listeners_reconcile(&o->source, tracker, o->entries, count, now_ms, &result) != THREAD_LISTENERS_OK ||
        result.full) goto incomplete;
    o->dirty = false;
    o->sampled_ms = now_ms;
    return true;

incomplete:
    thread_listeners_reset(&o->source, tracker, now_ms);
    o->dirty = true;
    return false;
}
