// Exercise the real lwIP IPv6 input, route lookup and forwarding code.
// The two output callbacks take the place of Ethernet and the Thread radio.
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "lwip/inet_chksum.h"
#include "forward.h"

static struct netif eth, ot;
static struct netif *sent;
static uint8_t wire[56];

unsigned int lwip_port_rand(void) { return 42; }

static err_t capture(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(!sent && p->tot_len == sizeof(wire));
    assert(pbuf_copy_partial(p, wire, sizeof(wire), 0) == sizeof(wire));
    assert(!memcmp(dst->addr, wire + 24, 16));
    sent = out;
    return ERR_OK;
}

static err_t setup(struct netif *n)
{
    n->output_ip6 = capture;
    n->name[0] = n == &eth ? 'e' : 'o';
    n->name[1] = 't';
    n->mtu = n == &eth ? 1500 : 1280;
    return ERR_OK;
}

static void inject(struct netif *in, unsigned ttl, struct netif *expected)
{
    ip6_addr_t host, peer;
    assert(ip6addr_aton("fd5a:33b4:1701:1::2", &host));
    assert(ip6addr_aton("fd5a:33b4:1701:2::1234", &peer));
    ip6_addr_t *src = in == &eth ? &host : &peer;
    ip6_addr_t *dst = in == &eth ? &peer : &host;
    uint8_t packet[56] = { 0x60, 0, 0, 0, 0, 16, 58, ttl,
                            [40] = in == &eth ? 128 : 129, [45] = 5, [47] = 1 };
    memcpy(packet + 8, src->addr, 16);
    memcpy(packet + 24, dst->addr, 16);
    memcpy(packet + 48, "lab-ping", 8);
    uint16_t checksum;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(packet), PBUF_RAM);
    assert(p && pbuf_take(p, packet, sizeof(packet)) == ERR_OK);
    assert(pbuf_remove_header(p, 40) == 0);
    checksum = ip6_chksum_pseudo(p, 58, 16, src, dst);
    memcpy(packet + 42, &checksum, 2);
    assert(pbuf_add_header(p, 40) == 0);
    assert(pbuf_take(p, packet, sizeof(packet)) == ERR_OK);
    sent = NULL;
    assert(ip6_input(p, in) == ERR_OK);
    assert(sent == expected);
    if (sent) {
        packet[7]--;
        assert(!memcmp(packet, wire, sizeof(wire)));
    }
}

static void feed_capture(struct netif *in, struct netif *expected)
{
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(wire), PBUF_RAM);
    assert(p && pbuf_take(p, wire, sizeof(wire)) == ERR_OK);
    sent = NULL;
    assert(ip6_input(p, in) == ERR_OK);
    assert(sent == expected);
}

// Temporarily present a separate peer endpoint to lwIP for local ICMP
// processing. Never assign the target address to either router interface.
static void round_trip(void)
{
    inject(&eth, 64, &ot);
    struct netif peer = {0};
    ip6_addr_t peer_ip, host_ip;
    assert(ip6addr_aton("fd5a:33b4:1701:2::1234", &peer_ip));
    assert(ip6addr_aton("fd5a:33b4:1701:1::2", &host_ip));
    assert(netif_add_noaddr(&peer, NULL, setup, ip6_input) == &peer);
    ip6_addr_t ll;
    assert(ip6addr_aton("fe80::c", &ll));
    ip6_addr_assign_zone(&ll, IP6_UNICAST, &peer);
    netif_ip6_addr_set(&peer, 0, &ll);
    netif_ip6_addr_set_state(&peer, 0, IP6_ADDR_PREFERRED);
    netif_ip6_addr_set(&peer, 1, &peer_ip);
    netif_ip6_addr_set_state(&peer, 1, IP6_ADDR_PREFERRED);
    netif_set_link_up(&peer);
    netif_set_up(&peer);
    feed_capture(&peer, &peer);
    netif_remove(&peer);

    assert(wire[40] == 129);
    unsigned ttl = wire[7];
    feed_capture(&ot, &eth);
    assert(wire[7] == ttl - 1 && wire[40] == 129);
    assert(!memcmp(wire + 8, peer_ip.addr, 16));
    assert(!memcmp(wire + 24, host_ip.addr, 16));
    assert(!memcmp(wire + 44, "\x00\x05\x00\x01" "lab-ping", 12));
    struct pbuf *echo = pbuf_alloc(PBUF_RAW, 16, PBUF_RAM);
    assert(echo && pbuf_take(echo, wire + 40, 16) == ERR_OK);
    assert(ip6_chksum_pseudo(echo, 58, 16, &peer_ip, &host_ip) == 0);
    pbuf_free(echo);
    puts("PASS  simulated peer returned a valid echo reply to the Ethernet host");
}

int main(void)
{
    lwip_init();
    struct netif *nets[] = { &eth, &ot };
    for (unsigned i = 0; i < 2; i++) {
        struct netif *n = nets[i];
        assert(netif_add_noaddr(n, NULL, setup, ip6_input) == n);
        ip6_addr_t addr;
        assert(ip6addr_aton(i ? "fe80::b" : "fe80::a", &addr));
        ip6_addr_assign_zone(&addr, IP6_UNICAST, n);
        netif_ip6_addr_set(n, 0, &addr);
        netif_ip6_addr_set_state(n, 0, IP6_ADDR_PREFERRED);
        netif_set_link_up(n);
        netif_set_up(n);
    }
    lab_bind(&eth, &ot);
    inject(&eth, 64, NULL);
    lab_enable();
    inject(&eth, 64, &ot);
    inject(&ot, 63, &eth);
    inject(&eth, 1, NULL);
    netif_set_link_down(&ot);
    inject(&eth, 64, NULL);
    netif_set_link_up(&ot);
    inject(&eth, 64, &ot);
    round_trip();
    lab_stats();
    puts("PASS  lwIP forwards request and reply, decrements hop limit once, gates link loss");
}
