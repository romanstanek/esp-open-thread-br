// Single-threaded Ethernet fixture shared by both Backbone TMF tests.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openthread/backbone_router_ftd.h>
#include <openthread/platform/udp.h>
#include <openthread/thread.h>
#include "lwip/init.h"
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/mld6.h"
#include "lwip/tcpip.h"
#include "lwip/udp.h"
#include "btmf.h"
#include "forward.h"
#include "policy.h"

enum { PORT = 61631 };
static struct netif lan;
static const uint8_t local[16] = {0xfe, 0x80, [15] = 1};
static const uint8_t peer[16] = {0xfe, 0x80, [15] = 2};
static const uint8_t body[] = {0x50, 2, 0xaa, 0xbb, 0xb1, 'b', 3, 'b', 'm', 'r'};
static unsigned generation = 9, epoch = 11, discovery = 13;
static bool enabled = true;
static struct { tcpip_callback_fn fn; void *ctx; } jobs[32];
static unsigned queued;
static bool full, in_tcpip;
err_t tcpip_try_callback(tcpip_callback_fn fn, void *ctx)
{
    if (full || queued == 32) return ERR_MEM;
    jobs[queued].fn = fn;
    jobs[queued++].ctx = ctx;
    return ERR_OK;
}

static void drain(void)
{
    in_tcpip = true;
    for (unsigned i = 0; i < queued; i++) jobs[i].fn(jobs[i].ctx);
    queued = 0;
    in_tcpip = false;
}

u32_t lwip_port_rand(void) { return 4; }
bool lab_enabled(void) { return enabled; }
unsigned lab_generation(void) { return generation; }
unsigned lab_link_epoch(void) { return epoch; }
unsigned lab_discovery_epoch(void) { return discovery; }
static err_t capture(struct netif *, struct pbuf *, const ip6_addr_t *);

static err_t setup(struct netif *n)
{
    n->name[0] = 'e';
    n->name[1] = 'n';
    n->mtu = n->mtu6 = 1500;
    n->flags |= NETIF_FLAG_MLD6;
    n->output_ip6 = capture;
    return ERR_OK;
}

static void inject(const uint8_t *dest, unsigned hop)
{
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 48 + sizeof(body), PBUF_RAM);
    assert(p && p->len == p->tot_len);
    uint8_t *b = p->payload;
    memset(b, 0, p->len);
    b[0] = 0x60;
    b[5] = b[45] = 8 + sizeof(body);
    b[6] = 17;
    b[7] = hop;
    memcpy(b + 8, peer, 16);
    memcpy(b + 24, dest, 16);
    b[40] = b[42] = PORT >> 8;
    b[41] = b[43] = PORT & 255;
    memcpy(b + 48, body, sizeof(body));
    ip6_addr_t s = {0}, d = {0};
    memcpy(s.addr, peer, 16);
    memcpy(d.addr, dest, 16);
    assert(!pbuf_remove_header(p, 40));
    u16_t sum = ip6_chksum_pseudo(p, 17, p->tot_len, &s, &d);
    assert(!pbuf_add_header(p, 40));
    memcpy(b + 46, &sum, 2);
    in_tcpip = true;
    assert(ip6_input(p, &lan) == ERR_OK);
    in_tcpip = false;
}

static void init_lan(void)
{
    lwip_init();
    assert(netif_add_noaddr(&lan, NULL, setup, ip6_input) == &lan);
    ip6_addr_t addr = {0};
    memcpy(addr.addr, local, 16);
    ip6_addr_assign_zone(&addr, IP6_UNICAST, &lan);
    netif_ip6_addr_set(&lan, 0, &addr);
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_PREFERRED);
    netif_set_link_up(&lan);
    netif_set_up(&lan);
}
