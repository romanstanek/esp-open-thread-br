#include "group_tx.h"
#include "group.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <openthread/backbone_router_ftd.h>
#include <openthread/ip6.h>
#include <openthread/message.h>
#include <openthread/thread.h>

static unsigned token = 1;
static uint64_t clock_ms = 1000;
static bool advance_on_append;
static bool enqueue_on_clock;
static otDeviceRole role = OT_DEVICE_ROLE_ROUTER;
static otBackboneRouterState bbr = OT_BACKBONE_ROUTER_STATE_PRIMARY;
static bool stalled, enabled = true, member = true, expired, fail_alloc, fail_append, fail_send, revoke, inject;
static uint8_t packet[1280] = {
    [0] = 0x60, [5] = 8, [6] = 17, [7] = 1, [8] = 0xfd, [23] = 1,
    [24] = 0xff, [25] = 0x35, [27] = 64, [28] = 0xfd, [39] = 3,
    [40] = 0x12, [41] = 0x34, [42] = 0x15, [43] = 0xa4, [45] = 8, [46] = 1,
};
static int instance, storage;
static otInstance *const ot = (otInstance *)&instance;
static otMessage *const message = (otMessage *)&storage;
static bool allocated, untrusted, no_loop;
static unsigned attempts, releases, oracle, expected_len = 48;

uint64_t lab_group_now(void)
{
    uint64_t sample = clock_ms;
    if (enqueue_on_clock) {
        enqueue_on_clock = false;
        clock_ms++;
        assert(lab_group_enqueue(token, packet, 48, clock_ms));
    }
    return sample;
}

unsigned lab_btmf_standby(void) { return 3; }
unsigned lab_group_token(void) { return token; }
bool otIp6IsEnabled(otInstance *p) { assert(p == ot); return enabled; }
otDeviceRole otThreadGetDeviceRole(otInstance *p) { assert(p == ot); return role; }
otBackboneRouterState otBackboneRouterGetState(otInstance *p) { assert(p == ot); return bbr; }

otError otBackboneRouterMulticastListenerGetNext(otInstance *p, otBackboneRouterMulticastListenerIterator *it,
                                                 otBackboneRouterMulticastListenerInfo *info)
{
    assert(p == ot);
    if (stalled) { memset(info, 0, sizeof(*info)); return OT_ERROR_NONE; }
    if (*it >= 2) return OT_ERROR_NOT_FOUND;
    memcpy(info->mAddress.mFields.m8, packet + 24, 16);
    if (!(*it)++ || !member) info->mAddress.mFields.m8[15]++;
    info->mTimeout = expired ? 0 : 30;
    return OT_ERROR_NONE;
}

otMessage *otIp6NewMessage(otInstance *p, const otMessageSettings *settings)
{
    assert(p == ot && !allocated && settings && settings->mLinkSecurityEnabled);
    assert(settings->mPriority == OT_MESSAGE_PRIORITY_NORMAL);
    if (fail_alloc) return NULL;
    allocated = true;
    no_loop = untrusted = false;
    return message;
}

void otMessageSetOrigin(otMessage *m, otMessageOrigin origin)
{
    assert(allocated && m == message);
    untrusted = origin == OT_MESSAGE_ORIGIN_HOST_UNTRUSTED;
}

void otMessageSetLoopbackToHostAllowed(otMessage *m, bool allow)
{
    assert(allocated && m == message);
    no_loop = !allow;
}

otError otMessageAppend(otMessage *m, const void *buf, uint16_t len)
{
    const uint8_t *bytes = buf;
    assert(allocated && m == message && len == expected_len && bytes[7] == 1);
    if (oracle) assert(bytes[23] == oracle++);
    if (advance_on_append) clock_ms++;
    if (revoke) token++;
    return fail_append ? OT_ERROR_NO_BUFS : OT_ERROR_NONE;
}

void otMessageFree(otMessage *m)
{
    assert(m == message && allocated);
    allocated = false;
    releases++;
}

otError otIp6Send(otInstance *p, otMessage *m)
{
    assert(p == ot && no_loop && untrusted);
    if (advance_on_append) assert(clock_ms == 1500);
    attempts++;
    otMessageFree(m);
    if (inject) {
        inject = false;
        assert(lab_group_enqueue(token, packet, 48, 1000));
    }
    return fail_send ? OT_ERROR_DROP : OT_ERROR_NONE;
}

static void deny(otInstance *p, uint64_t now)
{
    unsigned dropped = lab_group_dropped(), sent = lab_group_sent();
    assert(lab_group_enqueue(token, packet, 48, 1000));
    clock_ms = now;
    lab_group_drain(p);
    assert(!allocated && lab_group_dropped() == dropped + 1 && lab_group_sent() == sent);
}

int main(void)
{
    assert(!lab_group_preflight(ot, packet + 24)); // primary
    bbr = OT_BACKBONE_ROUTER_STATE_SECONDARY;
    assert(!lab_group_preflight(ot, packet + 24)); // retained listener
    member = false;
    assert(lab_group_preflight(ot, packet + 24) == 3);
    stalled = true;
    assert(!lab_group_preflight(ot, packet + 24));
    stalled = false;
    member = true;
    bbr = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    puts("PASS  standby refuses retained listener registrations and incomplete tables");
    assert(!lab_group_enqueue(0, packet, 48, 0));
    assert(!lab_group_enqueue(2, packet, 48, 0));
    assert(!lab_group_enqueue(1, NULL, 48, 0));
    assert(!lab_group_enqueue(1, packet, 47, 0));
    assert(!lab_group_enqueue(1, packet, 49, 0));
    assert(!lab_group_enqueue(1, packet, 1281, 0));
    for (unsigned i = 40; i <= 42; i += 2) {
        uint8_t saved[2];
        memcpy(saved, packet + i, 2);
        for (unsigned j = 0; j < 2; j++) {
            unsigned port = j ? 61631 : 5353;
            packet[i] = port >> 8;
            packet[i + 1] = (uint8_t)port;
            assert(!lab_group_enqueue(token, packet, 48, 0));
        }
        memcpy(packet + i, saved, 2);
    }
    assert(lab_group_dropped() == 10);
    deny(NULL, 1000);
    deny(ot, 999);
    deny(ot, 1501);
    enabled = false; deny(ot, 1000); enabled = true;
    role = OT_DEVICE_ROLE_CHILD; deny(ot, 1000); role = OT_DEVICE_ROLE_ROUTER;
    bbr = OT_BACKBONE_ROUTER_STATE_SECONDARY; deny(ot, 1000); bbr = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    member = false; deny(ot, 1000); member = true;
    expired = true; deny(ot, 1000); expired = false;
    fail_alloc = true; deny(ot, 1000); fail_alloc = false;
    assert(lab_group_enqueue(token, packet, 48, 1000));
    token++;
    lab_group_drain(ot);
    assert(!attempts && !releases && lab_group_dropped() == 20);
    fail_append = true; deny(ot, 1000); fail_append = false;
    revoke = true; deny(ot, 1000); revoke = false;
    fail_send = true; deny(ot, 1000); fail_send = false;
    assert(attempts == 1 && releases == 3);

    for (unsigned i = 1; i <= 4; i++) {
        packet[23] = i;
        assert(lab_group_enqueue(token, packet, 48, 1000));
    }
    packet[23] = 9;
    assert(!lab_group_enqueue(token, packet, 48, 1000));
    oracle = 1;
    clock_ms = 1500;
    lab_group_drain(ot);
    assert(oracle == 5 && lab_group_sent() == 4 && lab_group_dropped() == 24);
    oracle = 0;
    clock_ms = 1000;
    role = OT_DEVICE_ROLE_LEADER;
    inject = true;
    assert(lab_group_enqueue(token, packet, 48, 1000));
    lab_group_drain(ot);
    assert(lab_group_sent() == 5);
    lab_group_drain(ot);
    assert(lab_group_sent() == 6);
    expected_len = sizeof(packet);
    packet[4] = packet[44] = 4;
    packet[5] = packet[45] = 216;
    assert(lab_group_enqueue(token, packet, sizeof(packet), 1000));
    lab_group_drain(ot);
    assert(lab_group_sent() == 7 && lab_group_dropped() == 24 && !allocated);
    packet[4] = packet[44] = 0;
    packet[5] = packet[45] = 8;
    expected_len = 48;
    // Both packets start draining at age 499 ms. Copying takes one
    // millisecond each. Only the first is still eligible at handoff.
    unsigned sent = lab_group_sent(), dropped = lab_group_dropped();
    unsigned tries = attempts, freed = releases;
    assert(lab_group_enqueue(token, packet, 48, 1000));
    assert(lab_group_enqueue(token, packet, 48, 1000));
    advance_on_append = true;
    clock_ms = 1499;
    lab_group_drain(ot);
    advance_on_append = false;
    assert(clock_ms == 1501 && attempts == tries + 1 && releases == freed + 2 && !allocated);
    assert(lab_group_sent() == sent + 1 && lab_group_dropped() == dropped + 1);
    puts("PASS  Thread group handoff accepts age 500 ms and frees a packet reaching 501 ms during append");

    // Simulate a producer publishing just after the drain clock sample.
    // The second packet must wait for the next batch.
    sent = lab_group_sent();
    dropped = lab_group_dropped();
    clock_ms = 2000;
    assert(lab_group_enqueue(token, packet, 48, clock_ms));
    enqueue_on_clock = true;
    lab_group_drain(ot);
    assert(!enqueue_on_clock && clock_ms == 2001 && lab_group_sent() == sent + 1);
    lab_group_drain(ot);
    assert(lab_group_sent() == sent + 2 && lab_group_dropped() == dropped);
    puts("PASS  Thread group drain snapshots its batch before sampling the clock");

    stalled = true;
    deny(ot, 1000);
    packet[7] = 0;
    assert(!lab_group_enqueue(token, packet, 48, 1000));
    packet[7] = 1;
    packet[25] = 2;
    assert(!lab_group_enqueue(token, packet, 48, 1000));
    puts("PASS  Thread group queue bounds, freshness, primary listener recheck and message ownership");
}
