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
}

bool bbr_observer_poll(struct bbr_observer *o, otInstance *instance, struct mcast_tracker *tracker,
                       otBackboneRouterState role, uint64_t now_ms)
{
    if (!o) return false;
    if (!instance || !tracker || !tracker->initialized || now_ms < tracker->last_now_ms ||
        role != OT_BACKBONE_ROUTER_STATE_PRIMARY ||
        (o->instance && (instance != o->instance || tracker != o->tracker || now_ms < o->sampled_ms))) {
        bbr_observer_stop(o, now_ms);
        return false;
    }
    if (!o->instance) {
        if (thread_listeners_init(&o->source, NULL) != THREAD_LISTENERS_OK) return false;
        o->instance = instance;
        o->tracker = tracker;
        thread_listeners_set_active(&o->source, tracker, true, now_ms);
        o->dirty = true;
        otBackboneRouterSetMulticastListenerCallback(instance, changed, o);
    }

    // Renewals of existing groups do not fire ADDED in the pinned SDK.
    if (!o->dirty && now_ms - o->sampled_ms < 1000) {
        thread_listeners_expire(&o->source, tracker, now_ms);
        return true;
    }

    otBackboneRouterMulticastListenerIterator it = OT_BACKBONE_ROUTER_MULTICAST_LISTENER_ITERATOR_INIT;
    otBackboneRouterMulticastListenerInfo info;
    size_t count = 0;
    otError err;
    struct thread_listeners_result result;
    while ((err = otBackboneRouterMulticastListenerGetNext(instance, &it, &info)) == OT_ERROR_NONE) {
        // Whole seconds remaining. Never turn a subsecond tail into a default lease.
        if (!info.mTimeout) continue;
        if (count == THREAD_LISTENERS_MAX_SNAPSHOT) goto incomplete;
        memcpy(o->entries[count].group, info.mAddress.mFields.m8, 16);
        o->entries[count++].ttl_ms = thread_listeners_ttl_from_seconds(info.mTimeout);
    }
    if (err != OT_ERROR_NOT_FOUND ||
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
