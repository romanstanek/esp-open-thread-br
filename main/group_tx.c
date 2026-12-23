#include "group_tx.h"
#include "group.h"
#include "btmf.h"
#include "thread_listeners.h"
#include <stdatomic.h>
#include <string.h>
#include <openthread/backbone_router_ftd.h>
#include <openthread/ip6.h>
#include <openthread/message.h>
#include <openthread/thread.h>

enum { DEPTH = 4, MAX_PACKET = 1280, MAX_AGE_MS = 500 };
_Static_assert((DEPTH & (DEPTH - 1)) == 0, "Ring indices must survive unsigned wrap");

struct datagram {
    uint64_t queued_ms;
    unsigned token;
    uint16_t len;
    uint8_t packet[MAX_PACKET];
};

static struct datagram queue[DEPTH];
static atomic_uint head, tail, sent, dropped;

static unsigned read16(const uint8_t *p)
{
    return ((unsigned)p[0] << 8) | p[1];
}

static bool control_port(unsigned port)
{
    return port == 5353 || port == 61631;
}

bool lab_group_enqueue(unsigned token, const uint8_t *packet, size_t len, uint64_t now_ms)
{
    unsigned write = atomic_load_explicit(&head, memory_order_relaxed);
    if (!token || token != lab_group_token() || !packet || len < 48 || len > MAX_PACKET ||
        packet[0] >> 4 != 6 || packet[6] != 17 || packet[7] == 0 ||
        packet[24] != 0xff || packet[25] != 0x35 || read16(packet + 4) != len - 40 ||
        read16(packet + 44) != len - 40 || !read16(packet + 46) || !read16(packet + 42) ||
        control_port(read16(packet + 40)) || control_port(read16(packet + 42)) ||
        write - atomic_load_explicit(&tail, memory_order_acquire) >= DEPTH) {
        atomic_fetch_add(&dropped, 1);
        return false;
    }
    struct datagram *d = &queue[write % DEPTH];
    d->queued_ms = now_ms;
    d->token = token;
    d->len = (uint16_t)len;
    memcpy(d->packet, packet, len);
    atomic_store_explicit(&head, write + 1, memory_order_release);
    return true;
}

unsigned lab_group_preflight(otInstance *ot, const uint8_t address[16])
{
    unsigned expected = lab_btmf_standby();
    if (!expected || !ot || !address ||
        otBackboneRouterGetState(ot) != OT_BACKBONE_ROUTER_STATE_SECONDARY) return 0;
    // A demoted primary can retain its old listener table. Only a new
    // registration after takeover may activate this one-shot permission.
    otBackboneRouterMulticastListenerIterator it = OT_BACKBONE_ROUTER_MULTICAST_LISTENER_ITERATOR_INIT;
    otBackboneRouterMulticastListenerInfo info;
    for (unsigned i = 0; i <= THREAD_LISTENERS_MAX_SNAPSHOT; ++i) {
        otError error = otBackboneRouterMulticastListenerGetNext(ot, &it, &info);
        if (error == OT_ERROR_NOT_FOUND) return expected == lab_btmf_standby() ? expected : 0;
        if (error != OT_ERROR_NONE || !memcmp(info.mAddress.mFields.m8, address, 16)) return 0;
    }
    return 0;
}

static bool fresh(const struct datagram *d, uint64_t now_ms)
{
    return now_ms >= d->queued_ms && now_ms - d->queued_ms <= MAX_AGE_MS;
}

static bool transmit(otInstance *ot, const struct datagram *d, uint64_t now_ms)
{
    if (!ot || d->token != lab_group_token() || !fresh(d, now_ms) || !otIp6IsEnabled(ot)) return false;
    otDeviceRole role = otThreadGetDeviceRole(ot);
    if ((role != OT_DEVICE_ROLE_ROUTER && role != OT_DEVICE_ROLE_LEADER) ||
        otBackboneRouterGetState(ot) != OT_BACKBONE_ROUTER_STATE_PRIMARY) return false;

    // The snapshot used at enqueue can predate a removal or a lease expiry.
    otBackboneRouterMulticastListenerIterator it = OT_BACKBONE_ROUTER_MULTICAST_LISTENER_ITERATOR_INIT;
    otBackboneRouterMulticastListenerInfo info;
    unsigned remaining = THREAD_LISTENERS_MAX_SNAPSHOT;
    do {
        if (!remaining-- || otBackboneRouterMulticastListenerGetNext(ot, &it, &info) != OT_ERROR_NONE) return false;
    } while (!info.mTimeout || memcmp(info.mAddress.mFields.m8, d->packet + 24, 16));

    const otMessageSettings settings = {.mLinkSecurityEnabled = true, .mPriority = OT_MESSAGE_PRIORITY_NORMAL};
    otMessage *msg = otIp6NewMessage(ot, &settings);
    if (!msg) return false;
    otMessageSetOrigin(msg, OT_MESSAGE_ORIGIN_HOST_UNTRUSTED);
    otMessageSetLoopbackToHostAllowed(msg, false);
    // The drain timestamp predates earlier packets, listener lookup and copying.
    if (otMessageAppend(msg, d->packet, d->len) != OT_ERROR_NONE ||
        d->token != lab_group_token() || !fresh(d, lab_group_now())) {
        otMessageFree(msg);
        return false;
    }
    // SendRaw adds the MPL tunnel and consumes the message on all paths.
    return otIp6Send(ot, msg) == OT_ERROR_NONE;
}

void lab_group_drain(otInstance *ot)
{
    unsigned read = atomic_load_explicit(&tail, memory_order_relaxed);
    // Snapshot the producer once to bound the work under the OT lock.
    unsigned end = atomic_load_explicit(&head, memory_order_acquire);
    if (read == end) return;
    // Sampling before head could include a concurrent enqueue timestamped
    // one tick later, making a fresh packet appear to come from the future.
    uint64_t now_ms = lab_group_now();
    while (read != end) {
        bool ok = transmit(ot, &queue[read % DEPTH], now_ms);
        atomic_fetch_add(ok ? &sent : &dropped, 1);
        atomic_store_explicit(&tail, ++read, memory_order_release);
    }
}

unsigned lab_group_sent(void) { return atomic_load(&sent); }
unsigned lab_group_dropped(void) { return atomic_load(&dropped); }
