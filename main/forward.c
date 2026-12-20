#include "forward.h"
#include "policy.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include "lwip/netif.h"
#include "lwip_default_hooks.h"

#if !LWIP_IPV6_FORWARD || defined(CONFIG_OPENTHREAD_BORDER_ROUTER)
#error "This target requires lwIP forwarding without the IDF BR library"
#endif

static struct netif *lan, *mesh;
static atomic_bool enabled;
static atomic_uint requests, replies, denied;

void lab_bind(struct netif *eth, struct netif *thread)
{
    // Both interfaces live until reboot. Bind before starting either link.
    lan = eth;
    mesh = thread;
}

static void (*receive_nd)(struct pbuf *);

void lab_set_nd_receiver(void (*receiver)(struct pbuf *))
{
    receive_nd = receiver;
}

bool lab_enabled(void)
{
    return atomic_load(&enabled);
}

void lab_enable(void)
{
    atomic_store(&enabled, true);
}

void lab_disable(void)
{
    atomic_store(&enabled, false);
}

static bool ready(const struct netif *n)
{
    return n && netif_is_up(n) && netif_is_link_up(n);
}

void lab_stats(void)
{
    printf("lab enabled=%u requests=%u replies=%u denied=%u\n",
           (unsigned)atomic_load(&enabled), atomic_load(&requests),
           atomic_load(&replies), atomic_load(&denied));
}

// lwIP calls both hooks on its own TCP/IP thread. Never take the OT lock here.
struct netif *lwip_hook_ip6_route(const ip6_addr_t *src, const ip6_addr_t *dest)
{
    (void)src;
    if (!atomic_load(&enabled)) return NULL;
    switch (lab_route(dest->addr)) {
    case ETHERNET: return ready(lan) ? lan : NULL;
    case THREAD: return ready(mesh) ? mesh : NULL;
    default: return NULL;
    }
}

static bool local_destination(struct netif *in, const uint8_t *dst)
{
    // lwIP does not forward multicast or link-local destinations. Leave
    // neighbor discovery, local unicast and duplicate detection to lwIP.
    if (dst[0] == 0xff || (dst[0] == 0xfe && (dst[1] & 0xc0) == 0x80))
        return true;
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++) {
        if (ip6_addr_isvalid(netif_ip6_addr_state(in, i)) &&
            memcmp(dst, netif_ip6_addr(in, i)->addr, 16) == 0)
            return true;
    }
    return false;
}

int lwip_hook_ip6_input(struct pbuf *p, struct netif *in)
{
    uint8_t header[48];
    unsigned n = pbuf_copy_partial(p, header, sizeof(header), 0);
    if (n < 40) goto drop;
    if (local_destination(in, header + 24)) {
        if (in == lan && receive_nd && header[6] == 58 && header[7] == 255)
            receive_nd(p);
        return 0;
    }
    if (n != sizeof(header) || !atomic_load(&enabled)) goto drop;

    enum link from = in == lan ? ETHERNET : in == mesh ? THREAD : OTHER;
    enum link to = echo_route(from, header, p->tot_len);
    if (to == OTHER) goto drop;
    struct netif *out = to == THREAD ? mesh : lan;
    if (!ready(in) || !ready(out)) goto drop;
    // lwIP can deliver an ingress packet to another local interface. A
    // reply from this router would give the bench operator a false pass.
    if (local_destination(out, header + 24)) goto drop;

    atomic_fetch_add(to == THREAD ? &requests : &replies, 1);
    // lwIP owns the packet, decrements hop limit and calls output_ip6.
    return 0;
drop:
    atomic_fetch_add(&denied, 1);
    pbuf_free(p);
    return 1;
}
