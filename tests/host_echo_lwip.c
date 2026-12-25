// Feed an OpenThread host callback to the pinned lwIP ICMPv6 responder.
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "../main/forward.h"
#include "lwip/init.h"
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/prot/icmp6.h"

#ifdef NDEBUG
#error "The lwIP echo fixture requires active assertions"
#endif

enum { MESH_BYTES = 80, WIRED_BYTES = 1280 };

struct output {
    uint8_t *reply;
    uint16_t size;
    bool reject;
    bool called;
    int (*submit)(const uint8_t *, bool, unsigned);
    bool missed;
};

uint32_t sys_now(void) { return 0; }
unsigned int lwip_port_rand(void) { return 42; }

static void verify_echo(struct pbuf *p, const uint8_t *wire, uint8_t type)
{
    ip6_addr_t src = {0}, dst = {0};
    assert((p->tot_len == MESH_BYTES || p->tot_len == WIRED_BYTES) && (wire[0] >> 4) == 6);
    const uint16_t length = p->tot_len - 40;
    assert((wire[4] << 8 | wire[5]) == length && wire[6] == IP6_NEXTH_ICMP6 && wire[7]);
    assert(wire[40] == type && !wire[41]);
    memcpy(src.addr, wire + 8, 16);
    memcpy(dst.addr, wire + 24, 16);
    assert(pbuf_remove_header(p, 40) == 0);
    assert(ip6_chksum_pseudo(p, IP6_NEXTH_ICMP6, length, &src, &dst) == 0);
    assert(pbuf_add_header(p, 40) == 0);
}

static err_t capture(struct netif *net, struct pbuf *p, const ip6_addr_t *dst)
{
    struct output *out = net->state;
    assert(!out->called && p->tot_len == out->size);
    assert(pbuf_copy_partial(p, out->reply, out->size, 0) == out->size);
    assert(!memcmp(out->reply + 24, dst->addr, 16));
    verify_echo(p, out->reply, ICMP6_TYPE_EREP);
    out->called = true;
    if (out->reject) return ERR_MEM;
    if (out->submit) {
        int result = out->submit(out->reply, out->missed, out->size);
        assert(result == (out->missed ? 2 : 0));
        // ESP-IDF esp_openthread_lwip_netif.c maps ESP_FAIL to ERR_ABRT.
        if (result == 2) return ERR_ABRT;
    }
    return ERR_OK;
}

static err_t setup(struct netif *net)
{
    net->name[0] = 'o';
    net->name[1] = 't';
    net->mtu = 1280;
    net->output_ip6 = capture;
    return ERR_OK;
}

static struct output out;
static struct netif net;

static void open_peer(const uint8_t *address)
{
    static bool initialized;
    ip6_addr_t local = {0};
    memcpy(local.addr, address, 16);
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
}

void wired_peer_start(const uint8_t *host, const uint8_t *peer)
{
    open_peer(peer);
    netif_set_default(&net);
    lab_bind(NULL, &net);
    struct lab_peer_trace trace = {.start = true};
    memcpy(trace.host, host, 16);
    memcpy(trace.peer, peer, 16);
    lab_peer_control(&trace);
    assert(trace.ok);
}

void wired_peer_finish(unsigned received, unsigned failed)
{
    struct lab_peer_trace trace = {0};
    lab_peer_control(&trace);
    assert(trace.ok && !trace.conflict && trace.identifier == 123 && trace.payload == 1232);
    assert(trace.received == received && trace.failed == failed && trace.accepted == (received & ~failed));
}

static int respond(const uint8_t *request, uint8_t *reply, bool reject, unsigned size,
                   int (*submit)(const uint8_t *, bool, unsigned), bool missed)
{
    static const uint8_t locator[] = {0, 0, 0, 0xff, 0xfe, 0};
    assert(size == MESH_BYTES || size == WIRED_BYTES);
    if (size == MESH_BYTES) {
        // Both peers are ML-EIDs on the same mesh-local prefix.
        assert(request[8] == 0xfd && !memcmp(request + 8, request + 24, 8));
        assert(memcmp(request + 16, request + 32, 8));
        assert(memcmp(request + 16, locator, sizeof(locator)));
    } else {
        // The wired host is off-link from the peer's Thread OMR address.
        assert(memcmp(request + 8, request + 24, 8));
    }
    assert(memcmp(request + 32, locator, sizeof(locator)));
    open_peer(request + 24);
    out = (struct output){.reply = reply, .size = (uint16_t)size, .reject = reject,
                          .submit = submit, .missed = missed};

    struct pbuf *p = pbuf_alloc(PBUF_RAW, out.size, PBUF_RAM);
    assert(p && pbuf_take(p, request, out.size) == ERR_OK);
    verify_echo(p, request, ICMP6_TYPE_EREQ);
    assert(ip6_input(p, &net) == ERR_OK);
    out.reply = NULL;

    // lwIP consumes the request even when the output driver refuses the reply.
    assert(out.called);
    assert(!memcmp(reply + 8, request + 24, 16) && !memcmp(reply + 24, request + 8, 16));
    assert(!memcmp(reply + 44, request + 44, size - 44)); // identifier, sequence and data
    return reject || missed ? 0 : (int)size;
}

int host_echo_lwip(const uint8_t *request, uint8_t *reply, bool reject)
{
    return respond(request, reply, reject, MESH_BYTES, NULL, false);
}

int wired_peer_echo(const uint8_t *request, bool reject, bool missed, int (*submit)(const uint8_t *, bool, unsigned))
{
    uint8_t reply[WIRED_BYTES];
    assert(submit && !(reject && missed));
    return respond(request, reply, reject, WIRED_BYTES, submit, missed);
}
