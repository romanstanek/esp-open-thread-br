// Simulate only the attachment gate, policy and TCP/IP scheduler.
// The OpenThread notifier, CoAP socket, platform adapter and lwIP are real.
#include "btmf_lan.h"
#include <openthread/tasklet.h>

otDeviceRole fixture_role(otInstance *instance)
{
    (void)instance;
    return OT_DEVICE_ROLE_LEADER;
}

static unsigned frames;
static ip6_addr_t group;
static err_t capture(struct netif *net, struct pbuf *p, const ip6_addr_t *dst)
{
    if (pbuf_get_at(p, 6) != 17) return ERR_OK;
    uint8_t bytes[128];
    assert(in_tcpip && net == &lan && p->tot_len <= sizeof(bytes));
    assert(p->tot_len >= 48 + sizeof(body) && pbuf_copy_partial(p, bytes, p->tot_len, 0) == p->tot_len);
    assert(bytes[7] == 1 && !memcmp(bytes + 8, local, 16));
    assert(!memcmp(bytes + 24, dst->addr, 16) && ip6_addr_cmp_zoneless(dst, &group));
    assert((bytes[40] << 8 | bytes[41]) == PORT && (bytes[42] << 8 | bytes[43]) == PORT);
    // Ignore the CoAP token and message ID. Check the POST and URI options.
    unsigned offset = 52 + (bytes[48] & 15);
    assert((bytes[48] & 0xf0) == 0x50 && bytes[49] == 2 && p->tot_len == offset + sizeof(body) - 4);
    assert(!memcmp(bytes + offset, body + 4, sizeof(body) - 4));
    frames++;
    return ERR_OK;
}

void stack_cycle(otInstance *instance, void (*post)(void), unsigned expected)
{
    if (!expected) init_lan();
    assert(ip6addr_aton("ff32:40::3", &group));
    memcpy((uint8_t *)group.addr + 4, otThreadGetMeshLocalPrefix(instance)->m8, 8);
    ip6_addr_assign_zone(&group, IP6_MULTICAST, &lan);
    assert(lab_btmf_start(instance, &lan));
    drain();
    lab_btmf_poll(instance, true);
    while (otTaskletsArePending(instance)) otTaskletsProcess(instance);
    assert(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_SECONDARY);
    drain();
    post();
    assert(frames == expected);
    drain();
    assert(frames == expected + 1);
    inject(expected ? (uint8_t *)group.addr : local, 1);
    lab_btmf_poll(instance, true);
    lab_btmf_status();
    if (expected) {
        epoch++;
        lab_btmf_poll(instance, true);
    } else {
        lab_btmf_stop(instance);
    }
    while (otTaskletsArePending(instance)) otTaskletsProcess(instance);
    drain();
    assert(otBackboneRouterGetState(instance) == OT_BACKBONE_ROUTER_STATE_DISABLED);
    assert(!mld6_lookfor_group(&lan, &group));
}
