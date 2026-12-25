// Feed an OpenThread host callback to the pinned lwIP ICMPv6 responder.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "lwip/init.h"
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/prot/icmp6.h"

#ifdef NDEBUG
#error "The lwIP echo fixture requires active assertions"
#endif

enum { PACKET_BYTES = 80, ECHO_BYTES = 40 };

struct output {
    uint8_t *reply;
    bool reject;
    bool called;
};

uint32_t sys_now(void) { return 0; }
unsigned int lwip_port_rand(void) { return 42; }

static void verify_echo(struct pbuf *p, const uint8_t *wire, uint8_t type)
{
    ip6_addr_t src = {0}, dst = {0};
    assert(p->tot_len == PACKET_BYTES && (wire[0] >> 4) == 6);
    assert(wire[4] == 0 && wire[5] == ECHO_BYTES && wire[6] == IP6_NEXTH_ICMP6 && wire[7]);
    assert(wire[40] == type && !wire[41]);
    memcpy(src.addr, wire + 8, 16);
    memcpy(dst.addr, wire + 24, 16);
    assert(pbuf_remove_header(p, 40) == 0);
    assert(ip6_chksum_pseudo(p, IP6_NEXTH_ICMP6, ECHO_BYTES, &src, &dst) == 0);
    assert(pbuf_add_header(p, 40) == 0);
}

static err_t capture(struct netif *net, struct pbuf *p, const ip6_addr_t *dst)
{
    struct output *out = net->state;
    assert(!out->called && p->tot_len == PACKET_BYTES);
    assert(pbuf_copy_partial(p, out->reply, PACKET_BYTES, 0) == PACKET_BYTES);
    assert(!memcmp(out->reply + 24, dst->addr, 16));
    verify_echo(p, out->reply, ICMP6_TYPE_EREP);
    out->called = true;
    return out->reject ? ERR_MEM : ERR_OK;
}

static err_t setup(struct netif *net)
{
    net->name[0] = 'o';
    net->name[1] = 't';
    net->mtu = 1280;
    net->output_ip6 = capture;
    return ERR_OK;
}

int host_echo_lwip(const uint8_t *request, uint8_t *reply, bool reject)
{
    static bool initialized;
    static const uint8_t locator[] = {0, 0, 0, 0xff, 0xfe, 0};
    static struct output out;
    static struct netif net;
    ip6_addr_t local = {0};

    // Both peers are ML-EIDs on the same mesh-local prefix.
    assert(request[8] == 0xfd && !memcmp(request + 8, request + 24, 8));
    assert(memcmp(request + 16, request + 32, 8));
    assert(memcmp(request + 16, locator, sizeof(locator)));
    assert(memcmp(request + 32, locator, sizeof(locator)));
    memcpy(local.addr, request + 24, 16);
    // Keep the same interface across rejection, delayed delivery and recovery.
    out = (struct output){.reply = reply, .reject = reject};
    if (!initialized) {
        lwip_init();
        assert(netif_add_noaddr(&net, &out, setup, ip6_input) == &net);
        netif_ip6_addr_set(&net, 1, &local);
        netif_ip6_addr_set_state(&net, 1, IP6_ADDR_PREFERRED);
        netif_set_link_up(&net);
        netif_set_up(&net);
        initialized = true;
    }
    assert(ip6_addr_cmp(netif_ip6_addr(&net, 1), &local));

    struct pbuf *p = pbuf_alloc(PBUF_RAW, PACKET_BYTES, PBUF_RAM);
    assert(p && pbuf_take(p, request, PACKET_BYTES) == ERR_OK);
    verify_echo(p, request, ICMP6_TYPE_EREQ);
    assert(ip6_input(p, &net) == ERR_OK);
    out.reply = NULL;

    // lwIP consumes the request even when the output driver refuses the reply.
    assert(out.called);
    assert(!memcmp(reply + 8, request + 24, 16) && !memcmp(reply + 24, request + 8, 16));
    assert(!memcmp(reply + 44, request + 44, 36)); // identifier, sequence and data
    return reject ? 0 : PACKET_BYTES;
}
