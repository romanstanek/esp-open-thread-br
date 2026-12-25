// Exercise the real lwIP IPv6 input, route lookup and forwarding code.
// The two output callbacks take the place of Ethernet and the Thread radio.
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/ip6.h"
#include "lwip/inet_chksum.h"
#include "lwip/mld6.h"
#include "lwip/prot/nd6.h"
#include "forward.h"
#include "nd.h"
#include "policy.h"
#include <stdlib.h>
#include "lwip_default_hooks.h"

#ifdef LAB_USB_RECOVERY
static bool radio_ready = true;
bool lab_usb_available(void) { return radio_ready; }
#endif
static uint32_t clock_ms;
static bool disconnect_on_timestamp;
uint32_t sys_now(void)
{
    if (disconnect_on_timestamp) {
        disconnect_on_timestamp = false;
        lab_link_down();
    }
    return clock_ms;
}
static struct netif eth, ot;
static struct netif *sent;
static uint8_t wire[56];
static const char *host_text = "fd5a:33b4:1701:1::2";
static const char *peer_text = "fd5a:33b4:1701:2::1234";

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

static void inject_echo(struct netif *in, unsigned ttl, struct netif *expected, uint8_t type)
{
    ip6_addr_t host, peer;
    assert(ip6addr_aton(host_text, &host));
    assert(ip6addr_aton(peer_text, &peer));
    ip6_addr_t *src = in == &eth ? &host : &peer;
    ip6_addr_t *dst = in == &eth ? &peer : &host;
    uint8_t packet[56] = { 0x60, 0, 0, 0, 0, 16, 58, ttl,
                            [40] = type, [45] = 5, [47] = 1 };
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

static void inject(struct netif *in, unsigned ttl, struct netif *expected)
{
    inject_echo(in, ttl, expected, in == &eth ? 128 : 129);
}

static err_t capture_mtu(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(out == &ot && p->tot_len == 1280 && pbuf_get_at(p, 7) == 63);
    assert(pbuf_get_at(p, 40) == 128 && pbuf_get_at(p, 1279) == 0xab);
    ip6_addr_t peer;
    assert(ip6addr_aton(peer_text, &peer) && ip6_addr_cmp(dst, &peer));
    sent = out;
    return ERR_OK;
}

static void test_mtu(void)
{
    ip6_addr_t src, dst;
    assert(ip6addr_aton(host_text, &src) && ip6addr_aton(peer_text, &dst));
    ot.output_ip6 = capture_mtu;
    for (unsigned len = 1280; len <= 1281; len++) {
        uint8_t packet[1281] = {0x60, [4] = (len - 40) >> 8, [5] = (uint8_t)(len - 40), [6] = 58,
                                [7] = 64, [40] = 128, [1279] = 0xab};
        memcpy(packet + 8, src.addr, 16);
        memcpy(packet + 24, dst.addr, 16);
        struct pbuf body = { .payload = packet + 40, .len = len - 40, .tot_len = len - 40 };
        uint16_t checksum = ip6_chksum_pseudo(&body, 58, len - 40, &src, &dst);
        memcpy(packet + 42, &checksum, 2);
        struct pbuf *p = pbuf_alloc(PBUF_LINK, 43, PBUF_RAM);
        struct pbuf *tail = pbuf_alloc(PBUF_RAW, len - 43, PBUF_RAM);
        assert(p && tail);
        pbuf_cat(p, tail);
        assert(pbuf_take(p, packet, len) == ERR_OK);
        sent = NULL;
        assert(ip6_input(p, &eth) == ERR_OK);
        assert(sent == (len == 1280 ? &ot : NULL));
    }
    ot.output_ip6 = capture;
    puts("PASS  chained lwIP transit accepts 1280 bytes and drops 1281");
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
static void add_peer(struct netif *peer, const ip6_addr_t *peer_ip)
{
    assert(netif_add_noaddr(peer, NULL, setup, ip6_input) == peer);
    ip6_addr_t ll;
    assert(ip6addr_aton("fe80::c", &ll));
    ip6_addr_assign_zone(&ll, IP6_UNICAST, peer);
    netif_ip6_addr_set(peer, 0, &ll);
    netif_ip6_addr_set_state(peer, 0, IP6_ADDR_PREFERRED);
    netif_ip6_addr_set(peer, 1, peer_ip);
    netif_ip6_addr_set_state(peer, 1, IP6_ADDR_PREFERRED);
    netif_set_link_up(peer);
    netif_set_up(peer);
}

static void round_trip(bool reverse)
{
    struct netif *from = reverse ? &ot : &eth;
    struct netif *to = reverse ? &eth : &ot;
    inject_echo(from, 64, to, 128);
    struct netif peer = {0};
    ip6_addr_t peer_ip, host_ip;
    assert(ip6addr_aton(reverse ? host_text : peer_text, &peer_ip));
    assert(ip6addr_aton(reverse ? peer_text : host_text, &host_ip));
    add_peer(&peer, &peer_ip);
    feed_capture(&peer, &peer);
    netif_remove(&peer);

    assert(wire[40] == 129);
    unsigned ttl = wire[7];
    feed_capture(to, from);
    assert(wire[7] == ttl - 1 && wire[40] == 129);
    assert(!memcmp(wire + 8, peer_ip.addr, 16));
    assert(!memcmp(wire + 24, host_ip.addr, 16));
    assert(!memcmp(wire + 44, "\x00\x05\x00\x01" "lab-ping", 12));
    struct pbuf *echo = pbuf_alloc(PBUF_RAW, 16, PBUF_RAM);
    assert(echo && pbuf_take(echo, wire + 40, 16) == ERR_OK);
    assert(ip6_chksum_pseudo(echo, 58, 16, &peer_ip, &host_ip) == 0);
    pbuf_free(echo);
    puts(reverse ? "PASS  simulated wired host returned a valid echo reply to the Thread peer" :
                   "PASS  simulated peer returned a valid echo reply to the Ethernet host");
}

static uint8_t service_wire[104];
static unsigned service_len;

static err_t capture_service(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(!sent && p->tot_len <= sizeof(service_wire));
    service_len = pbuf_copy_partial(p, service_wire, p->tot_len, 0);
    assert(service_len == p->tot_len && !memcmp(dst->addr, service_wire + 24, 16));
    sent = out;
    return ERR_OK;
}

// UDP with eight data bytes or a bare 20-byte TCP SYN. lwIP forwards
// without verifying transport checksums, so compare the bytes exactly.
static uint8_t udp_variant;
static bool corrupt_udp_payload;
static uint8_t tcp_offset = 0x50, tcp_reply = 0x12;
static void inject_service(struct netif *in, uint8_t proto, unsigned sport, unsigned dport,
                           unsigned ttl, struct netif *expected)
{
    ip6_addr_t host, peer;
    assert(ip6addr_aton(host_text, &host) && ip6addr_aton(peer_text, &peer));
    unsigned payload = proto == SERVICE_TCP ? 20 : 16;
    uint8_t packet[60] = { 0x60, 0, 0, 0, 0, (uint8_t)payload, proto, (uint8_t)ttl,
                           [40] = (uint8_t)(sport >> 8), [41] = (uint8_t)sport,
                           [42] = (uint8_t)(dport >> 8), [43] = (uint8_t)dport };
    memcpy(packet + 8, (in == &eth ? &host : &peer)->addr, 16);
    memcpy(packet + 24, (in == &eth ? &peer : &host)->addr, 16);
    if (proto == SERVICE_UDP) {
        packet[45] = 16;
        memcpy(packet + 48, "lab-udp!", 8);
        packet[48] ^= udp_variant;
    } else {
        packet[52] = tcp_offset;
        packet[53] = in == &eth ? 0x02 : tcp_reply;
        packet[55] = 0xff;
    }
    unsigned len = 40 + payload;
    struct pbuf body = {.payload = packet + 40, .len = payload, .tot_len = payload};
    uint16_t sum = ip6_chksum_pseudo(&body, proto, payload, in == &eth ? &host : &peer,
                                     in == &eth ? &peer : &host);
    if (proto == SERVICE_UDP && !sum) sum = 0xffff;
    memcpy(packet + (proto == SERVICE_TCP ? 56 : 46), &sum, 2);
    if (proto == SERVICE_UDP && corrupt_udp_payload) packet[48] ^= 1;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
    assert(p && pbuf_take(p, packet, len) == ERR_OK);
    sent = NULL;
    service_len = 0;
    assert(ip6_input(p, in) == ERR_OK);
    assert(sent == expected);
    if (sent && sent != in) {
        packet[7]--;
        assert(service_len == len && !memcmp(packet, service_wire, len));
    }
}

// The real lwIP forwarder must return an error to the wired client and
// must never put either offending packet on the mesh.
static uint8_t expected_error;

static err_t capture_error(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    ip6_addr_t host;
    assert(ip6addr_aton(host_text, &host) && ip6_addr_cmp(dst, &host));
    assert(!sent && out == &eth && expected_error);
    uint8_t data[1280];
    assert(p->tot_len >= 96 && p->tot_len <= sizeof(data));
    assert(pbuf_copy_partial(p, data, p->tot_len, 0) == p->tot_len);
    unsigned len = ((unsigned)data[4] << 8) + data[5];
    assert(len + 40 == p->tot_len);
    ip6_addr_t router = {0}, peer;
    memcpy(router.addr, ethernet_router, 16);
    struct pbuf body = {.payload = data + 40, .len = len, .tot_len = len};
    assert(ip6_chksum_pseudo(&body, 58, len, &router, &host) == 0);
    assert(data[6] == 58 && data[40] == expected_error && data[41] == 0);
    assert(!memcmp(data + 8, ethernet_router, 16));
    assert(!memcmp(data + 24, host.addr, 16));
    assert(!memcmp(data + 56, host.addr, 16) && data[54] == SERVICE_UDP);
    assert(ip6addr_aton(peer_text, &peer) && !memcmp(data + 72, peer.addr, 16));
    assert(data[88] == 0xc0 && data[89] == 0);
    assert(data[90] == 0x16 && data[91] == 0x33);
    if (expected_error == 2)
        assert(!memcmp(data + 44, (uint8_t[]){0, 0, 5, 0}, 4));
    if (getenv("OPENBR_UDP_ERROR_FIXTURE")) {
        printf("RESPONSE ");
        for (unsigned j = 0; j < p->tot_len; ++j) printf("%02x", data[j]);
        putchar('\n');
    }
    sent = out;
    return ERR_OK;
}

static void test_service_errors(void)
{
    ip6_addr_t router, host, peer;
    assert(ip6addr_aton("fd5a:33b4:1701:1::1", &router));
    assert(ip6addr_aton(host_text, &host) && ip6addr_aton(peer_text, &peer));
    netif_ip6_addr_set(&eth, 1, &router);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_PREFERRED);
    eth.output_ip6 = capture_error;
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    for (unsigned i = 0; i < 6; ++i) {
        unsigned len = i % 2 ? 1281 : 64;
        unsigned body = len - 40;
        uint8_t packet[1281] = {0x60, [4] = body >> 8, [5] = (uint8_t)body,
            [6] = SERVICE_UDP, [7] = i % 2 ? 64 : 1, [40] = 0xc0,
            [42] = 0x16, [43] = i < 2 ? 0x34 : 0x33,
            [44] = body >> 8, [45] = (uint8_t)body};
        memcpy(packet + 8, host.addr, 16);
        memcpy(packet + 24, peer.addr, 16);
        struct pbuf payload = {.payload = packet + 40, .len = body, .tot_len = body};
        uint16_t checksum = ip6_chksum_pseudo(&payload, SERVICE_UDP, body, &host, &peer);
        memcpy(packet + 46, &checksum, 2);
        if (i == 4) lab_service_off();
        expected_error = i == 2 ? 3 : i == 3 ? 2 : 0;
        struct pbuf *p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
        assert(p && pbuf_take(p, packet, len) == ERR_OK);
        if (expected_error && getenv("OPENBR_UDP_ERROR_FIXTURE")) {
            printf("REQUEST ");
            for (unsigned j = 0; j < len; ++j) printf("%02x", packet[j]);
            putchar('\n');
        }
        sent = NULL;
        assert(ip6_input(p, &eth) == ERR_OK);
        assert(sent == (expected_error ? &eth : NULL));
        // A rejected request must never open the return path.
        if (expected_error) {
            eth.output_ip6 = capture_service;
            inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
            eth.output_ip6 = capture_error;
        }
    }
    eth.output_ip6 = capture;
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_INVALID);
    puts("PASS  authorized UDP returns Time Exceeded and Packet Too Big to wired client");
}

// Destination Unreachable (type 1) from the Thread peer, quoting the wired
// UDP request as the mesh received it. Split across pbufs so the quote is
// never contiguous with the outer header. Only BAD_SUM corrupts the outer checksum.
enum flaw { CLEAN, BAD_SUM, QUOTED_HOST, QUOTED_SERVICE, OFF_PATH, MIN_QUOTE, SHORT_QUOTE, EXPIRED_HOP,
            OTHER_HOST, ZERO_QUOTED_HOP, VARIANT_ONE, VARIANT_TWO, WRONG_LENGTH };
static void inject_unreachable_port(unsigned client, unsigned port, uint8_t code,
                                    enum flaw flaw, struct netif *expected)
{
    ip6_addr_t host, peer, other, target;
    assert(ip6addr_aton(host_text, &host) && ip6addr_aton(peer_text, &peer));
    assert(ip6addr_aton(flaw == OTHER_HOST ? "fd5a:33b4:1701:1::3" : host_text, &target));
    assert(ip6addr_aton(flaw == OFF_PATH ? "fd5a:33b4:1701:2::beef" : peer_text, &other));
    uint8_t packet[104] = { 0x60, [5] = 64, [6] = 58, [7] = 64, [40] = 1, [41] = code,
                            [48] = 0x60, [53] = 16, [54] = SERVICE_UDP, [55] = 63,
                            [88] = (uint8_t)(client >> 8), [89] = (uint8_t)client,
                            [90] = (uint8_t)(port >> 8), [91] = (uint8_t)port, [93] = 16 };
    if (flaw == QUOTED_SERVICE) packet[91]++;
    memcpy(packet + 8, other.addr, 16);
    memcpy(packet + 24, target.addr, 16);
    memcpy(packet + 56, host.addr, 16);
    memcpy(packet + 72, peer.addr, 16);
    memcpy(packet + 96, "lab-udp!", 8);
    if (flaw == VARIANT_ONE) packet[96] ^= 1;
    if (flaw == VARIANT_TWO) packet[96] ^= 2;
    struct pbuf udp = {.payload = packet + 88, .len = 16, .tot_len = 16};
    uint16_t sum = ip6_chksum_pseudo(&udp, SERVICE_UDP, 16, &host, &peer);
    memcpy(packet + 94, &sum, 2);
    if (flaw == WRONG_LENGTH) packet[53] = packet[93] = 17;
    if (flaw == QUOTED_HOST) packet[71] ^= 1; // another wired source in the quote
    unsigned len = flaw == MIN_QUOTE ? 96 : flaw == SHORT_QUOTE ? 95 : sizeof(packet);
    packet[5] = len - 40;
    if (flaw == ZERO_QUOTED_HOP) packet[55] = 0;
    if (flaw == EXPIRED_HOP) packet[7] = 1;
    struct pbuf body = {.payload = packet + 40, .len = len - 40, .tot_len = len - 40};
    sum = ip6_chksum_pseudo(&body, 58, len - 40, &other, &target);
    if (flaw == BAD_SUM) sum ^= 0x0100;
    memcpy(packet + 42, &sum, 2);
    struct pbuf *p = pbuf_alloc(PBUF_LINK, 43, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, len - 43, PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, packet, len) == ERR_OK);
    sent = NULL;
    service_len = 0;
    assert(ip6_input(p, &ot) == ERR_OK);
    assert(sent == expected);
    if (sent) {
        packet[7]--;
        assert(service_len == len && !memcmp(packet, service_wire, len));
    }
}

static void inject_unreachable(unsigned client, uint8_t code, enum flaw flaw, struct netif *expected)
{
    inject_unreachable_port(client, 5683, code, flaw, expected);
}

// Run the forwarded datagram through a peer's real lwIP UDP demux with
// no socket bound. Reinject its ICMPv6 response on the mesh interface.
static void test_closed_udp_peer(void)
{
    struct netif peer = {0};
    ip6_addr_t addr;
    assert(ip6addr_aton(peer_text, &addr));
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    uint8_t request[56];
    assert(service_len == sizeof(request));
    memcpy(request, service_wire, sizeof(request));
    add_peer(&peer, &addr);
    peer.output_ip6 = capture_service;
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(request), PBUF_RAM);
    assert(p && pbuf_take(p, request, sizeof(request)) == ERR_OK);
    sent = NULL;
    assert(ip6_input(p, &peer) == ERR_OK && sent == &peer);
    netif_remove(&peer);
    assert(service_len >= 96 && service_len <= 104 && service_wire[6] == 58);
    assert(service_wire[40] == 1 && service_wire[41] == 4);
    assert(!memcmp(service_wire + 48, request, service_len - 48));
    uint8_t error[104];
    unsigned len = service_len;
    memcpy(error, service_wire, len);
    for (int attempt = 0; attempt < 2; attempt++) {
        p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
        assert(p && pbuf_take(p, error, len) == ERR_OK);
        sent = NULL;
        assert(ip6_input(p, &ot) == ERR_OK);
        assert(sent == (attempt ? NULL : &eth));
        if (!attempt) {
            assert(service_len == len && service_wire[7] == error[7] - 1);
            service_wire[7]++;
            assert(!memcmp(service_wire, error, len));
        }
    }
    lab_service_off();
    puts("PASS  closed UDP peer generates a real lwIP error forwarded exactly once");
}

static void test_expiring_udp_reply(void)
{
    ip6_addr_t router, peer, host;
    assert(ip6addr_aton("fd5a:33b4:1701:2::1", &router));
    assert(ip6addr_aton(peer_text, &peer) && ip6addr_aton(host_text, &host));
    netif_ip6_addr_set(&ot, 1, &router);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 1, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    clock_ms += 29999;
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 1, &ot);
    assert(service_len >= 96 && service_wire[6] == 58);
    assert(service_wire[40] == 3 && service_wire[41] == 0);
    assert(!memcmp(service_wire + 8, router.addr, 16) && !memcmp(service_wire + 24, peer.addr, 16));
    assert(!memcmp(service_wire + 56, peer.addr, 16) && !memcmp(service_wire + 72, host.addr, 16));
    assert(service_wire[54] == SERVICE_UDP && !memcmp(service_wire + 88, "\x16\x33\xc0\x00", 4));
    struct pbuf body = {.payload = service_wire + 40, .len = service_len - 40, .tot_len = service_len - 40};
    assert(ip6_chksum_pseudo(&body, 58, body.len, &router, &peer) == 0);
    clock_ms++;
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 1, NULL);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
    lab_service_off();
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    puts("PASS  only a live UDP reply can trigger Time Exceeded back to the Thread peer");
}

static void test_unreachable(void)
{
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;
    test_closed_udp_peer();
    test_expiring_udp_reply();
    inject_unreachable(49152, 4, CLEAN, NULL); // no grant
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    inject_unreachable(49152, 4, CLEAN, NULL); // no wired request yet
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_unreachable(49152, 4, VARIANT_ONE, NULL); // valid UDP, different payload
    inject_unreachable(49152, 4, WRONG_LENGTH, NULL);
    inject_unreachable(49152, 4, CLEAN, &eth);
    inject_unreachable(49152, 4, CLEAN, NULL); // one request permits one error
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, &eth); // ordinary replies remain open
    // Only the newest two requests survive. Consume them in reverse order.
    for (int i = 2; i >= 0; i--) {
        udp_variant = i;
        inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    }
    inject_unreachable(49152, 4, VARIANT_TWO, NULL); // oldest was evicted
    inject_unreachable(49152, 4, MIN_QUOTE, &eth);
    inject_unreachable(49152, 4, CLEAN, NULL);
    inject_unreachable(49152, 4, VARIANT_ONE, &eth);
    inject_unreachable(49152, 4, CLEAN, NULL); // at most two pending
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_unreachable(49152, 4, ZERO_QUOTED_HOP, NULL);
    eth.mtu = 103;
    inject_unreachable(49152, 4, CLEAN, NULL);
    eth.mtu = 1500;
    inject_unreachable(49152, 4, SHORT_QUOTE, NULL);
    inject_unreachable(49152, 4, EXPIRED_HOP, NULL);
    inject_unreachable(49152, 4, BAD_SUM, NULL);
    inject_unreachable(49153, 4, CLEAN, NULL); // client port without a flow
    inject_unreachable(49152, 4, QUOTED_HOST, NULL);
    inject_unreachable(49152, 4, QUOTED_SERVICE, NULL);
    inject_unreachable(49152, 4, OFF_PATH, NULL); // only the queried peer may answer
    inject_unreachable(49152, 1, CLEAN, NULL); // other codes stay closed
    const char *saved_peer = peer_text;
    peer_text = "fd5a:33b4:1701:2::dead";
    inject_unreachable(49152, 4, CLEAN, NULL); // peer the client never queried
    peer_text = saved_peer;
    const char *saved_host = host_text;
    host_text = "fd5a:33b4:1701:1::3";
    inject_unreachable(49152, 4, CLEAN, NULL); // another wired client
    host_text = saved_host;
    inject_unreachable(49152, 4, OTHER_HOST, NULL); // the client's quote sent to another wired host
    // Invalid errors consumed neither allowance.
    inject_unreachable(49152, 4, CLEAN, &eth);
    inject_unreachable(49152, 4, CLEAN, &eth);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    // Errors never extend the client's window.
    clock_ms += 29999;
    inject_unreachable(49152, 4, CLEAN, &eth);
    clock_ms++;
    inject_unreachable(49152, 4, CLEAN, NULL);
    // A second request refreshes normal replies, not the older error.
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    clock_ms += 29999;
    udp_variant = 1;
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    udp_variant = 0;
    clock_ms++;
    inject_unreachable(49152, 4, CLEAN, NULL);
    inject_unreachable(49152, 4, VARIANT_ONE, &eth);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, &eth);
    // A regrant or withdrawal forgets every flow.
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    inject_unreachable(49152, 4, CLEAN, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_unreachable(49152, 4, CLEAN, &eth);
    lab_service_off();
    inject_unreachable(49152, 4, CLEAN, NULL);
    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    puts("PASS  Thread peer port unreachable reaches only the active wired UDP client");
}

static void test_service_reports(void)
{
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;
    lab_service_arm_reports(lab_generation());
    uint8_t proto;
    uint16_t port;
    assert(lab_service_enabled(&proto, &port) && proto == SERVICE_UDP && port == 5540);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    inject_service(&eth, SERVICE_TCP, 49152, 5540, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, NULL);

    // Use separate clients so consuming the first quote cannot explain the second drop.
    inject_service(&eth, SERVICE_UDP, 49154, 5540, 64, &ot);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    clock_ms += 29999;
    inject_unreachable_port(49154, 5540, 4, CLEAN, &eth);
    clock_ms++;
    inject_unreachable_port(49152, 5540, 4, CLEAN, NULL);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    const char *saved_peer = peer_text;
    peer_text = "fd5a:33b4:1701:2::dead";
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    peer_text = saved_peer;
    inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, NULL);
    clock_ms += 299999 - 30000;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    clock_ms++;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);

    // Regranting the same port without reports must forget the live flow and its quotes.
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5540);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    inject_unreachable_port(49152, 5540, 4, CLEAN, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    clock_ms += 29999;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    clock_ms++;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    lab_service_off();
    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    puts("PASS  explicit UDP 5540 reports expire after five minutes and ICMP quotes after 30 seconds");
}

static void test_auto_matter(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_matter pin = {.session = lab_generation(), .discovery = lab_discovery_epoch(),
                             .client_port = 49152};
    memcpy(pin.host, host->addr, 16);
    memcpy(pin.peer, peer->addr, 16);
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;

    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    pin.session++;
    lab_matter_control(&pin);
    assert(!pin.accepted);
    pin.session = lab_generation();
    netif_ip6_addr_set(&eth, 1, host);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_PREFERRED);
    lab_matter_control(&pin);
    assert(!pin.accepted);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_INVALID);
    netif_ip6_addr_set(&ot, 1, peer);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_matter_control(&pin);
    assert(!pin.accepted);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);

    // A replacement may see only the report path. Give lwIP a Thread
    // source for Time Exceeded without first sending any wired command.
    ip6_addr_t router;
    assert(ip6addr_aton("fd41:22::1", &router));
    netif_ip6_addr_set(&ot, 1, &router);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    pin.client_port = 49153;
    lab_matter_control(&pin);
    assert(pin.accepted);
    clock_ms += 299999;
    inject_service(&ot, SERVICE_UDP, 5540, 49153, 1, &ot);
    assert(service_len >= 96 && service_wire[6] == 58);
    assert(service_wire[40] == 3 && service_wire[41] == 0);
    assert(!memcmp(service_wire + 8, router.addr, 16) && !memcmp(service_wire + 24, peer->addr, 16));
    assert(service_wire[54] == SERVICE_UDP && service_wire[55] == 1);
    assert(!memcmp(service_wire + 56, peer->addr, 16) && !memcmp(service_wire + 72, host->addr, 16));
    assert(!memcmp(service_wire + 88, "\x15\xa4\xc0\x01", 4));
    struct pbuf error = {.payload = service_wire + 40, .len = service_len - 40, .tot_len = service_len - 40};
    assert(ip6_chksum_pseudo(&error, 58, error.len, &router, peer) == 0);
    clock_ms++;
    inject_service(&ot, SERVICE_UDP, 5540, 49153, 1, NULL);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    puts("PASS  peer-first Matter report returns Time Exceeded only before grant expiry");

    // A subscription report can be the first packet seen by a replacement router.
    pin.client_port = 49152;
    lab_matter_control(&pin);
    assert(pin.accepted);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    corrupt_udp_payload = true;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    corrupt_udp_payload = false;
    inject_service(&eth, SERVICE_TCP, 49152, 5540, 64, NULL);
    inject_service(&ot, SERVICE_TCP, 5540, 49152, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49153, 5540, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5541, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5541, 49152, 64, NULL);
    const char *saved_host = host_text, *saved_peer = peer_text;
    host_text = "fd13:11::982";
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    host_text = saved_host;
    const char *second = "fd41:22::caff";
    peer_text = second;
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    peer_text = saved_peer;

    // Neither traffic nor a periodic refresh of identical routes renews the grant.
    clock_ms += 299999;
    lab_auto_routes(pin.session, pin.host, pin.peer);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    clock_ms++;
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);

    // Both selected peers may report first. A third peer in the same /64 stays blocked.
    ip6_addr_t second_addr;
    assert(ip6addr_aton(second, &second_addr));
    memcpy(pin.second, second_addr.addr, 16);
    pin.dual = true;
    lab_matter_control(&pin);
    assert(pin.accepted);
    const char *peers[] = {saved_peer, second, "fd41:22::dead"};
    for (unsigned i = 0; i < 3; i++) {
        peer_text = peers[i];
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, i < 2 ? &eth : NULL);
        inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, i < 2 ? &ot : NULL);
    }

    // A local address can change without any change to the routed /64s.
    // Exercise both a newly valid slot and replacement of a live address.
    const ip6_addr_t *addresses[] = {host, peer, &second_addr};
    ip6_addr_t other;
    assert(ip6addr_aton("fd41:22::4444", &other));
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 2; ++j) {
            struct netif *n = j ? &eth : &ot;
            lab_matter_control(&pin);
            assert(pin.accepted);
            unsigned count = lab_matter_stats(clock_ms).grants;
            netif_ip6_addr_set(n, 1, j ? &other : addresses[i]);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_TENTATIVE);
            assert(lab_matter_stats(clock_ms).peers == 2);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
            if (j) {
                assert(lab_matter_stats(clock_ms).peers == 2);
                netif_ip6_addr_set(n, 1, addresses[i]);
            }
            assert(!lab_matter_stats(clock_ms).peers);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
            struct lab_matter_stats closed = lab_matter_stats(clock_ms);
            assert(closed.grants == count && !closed.peers && !closed.remaining_ms);
        }
    }
    puts("PASS  automatic Matter closes both grants when either interface acquires a selected address");

    lab_matter_control(&pin);
    assert(pin.accepted);
    netif_ip6_addr_set(&eth, 1, &second_addr);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_TENTATIVE);
    assert(lab_matter_stats(clock_ms).peers == 2);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_DEPRECATED);
    assert(!lab_matter_stats(clock_ms).peers);
    lab_matter_control(&pin);
    assert(!pin.accepted);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_INVALID);
    assert(!lab_matter_stats(clock_ms).peers);

    // Replacing a dual grant retires the second peer from address tracking.
    lab_matter_control(&pin);
    assert(pin.accepted);
    pin.dual = false;
    lab_matter_control(&pin);
    assert(pin.accepted);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_PREFERRED);
    assert(lab_matter_stats(clock_ms).peers == 1);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_INVALID);
    pin.dual = true;

    // Remove the router address before probing, so local delivery cannot hide a stale grant.
    netif_ip6_addr_set(&ot, 1, &second_addr);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_matter_control(&pin);
    assert(!pin.accepted);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    for (unsigned i = 0; i < 2; i++) {
        peer_text = peers[i];
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
        inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    }

    lab_matter_control(&pin);
    assert(pin.accepted);
    clock_ms += 299999;
    for (unsigned i = 0; i < 2; i++) {
        peer_text = peers[i];
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
        inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    }
    clock_ms++;
    for (unsigned i = 0; i < 2; i++) {
        peer_text = peers[i];
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
        inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    }

    // Replacing a live dual grant with a single grant discards the second peer immediately.
    lab_matter_control(&pin);
    assert(pin.accepted);
    peer_text = second;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    pin.dual = false;
    lab_matter_control(&pin);
    assert(pin.accepted);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    peer_text = saved_peer;
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, &ot);
    puts("PASS  automatic Matter isolates two selected peers and revokes both on invalid regrant or expiry");

    // Replace the controller address, client port and first peer within
    // their original prefixes. Only the second peer retains its address.
    struct lab_matter moved = pin;
    moved.dual = true;
    moved.client_port = 49153;
    const char *controllers[] = {saved_host, "fd13:11::982"};
    ip6_addr_t endpoint;
    assert(ip6addr_aton(controllers[1], &endpoint));
    memcpy(moved.host, endpoint.addr, 16);
    assert(ip6addr_aton(peers[2], &endpoint));
    memcpy(moved.peer, endpoint.addr, 16);
    unsigned grants = lab_matter_stats(clock_ms).grants;
    lab_matter_control(&moved);
    assert(moved.accepted);
    for (unsigned h = 0; h < 2; ++h) {
        host_text = controllers[h];
        for (unsigned i = 0; i < 3; ++i) {
            peer_text = peers[i];
            for (unsigned port = 49152; port <= 49153; ++port) {
                bool accepted = h == 1 && i != 0 && port == moved.client_port;
                inject_service(&ot, SERVICE_UDP, 5540, port, 64, accepted ? &eth : NULL);
                inject_service(&eth, SERVICE_UDP, port, 5540, 64, accepted ? &ot : NULL);
            }
        }
    }
    struct lab_matter_stats stats = lab_matter_stats(clock_ms);
    assert(stats.grants == grants + 1 && stats.remaining_ms == 300000 && stats.peers == 2);
    host_text = saved_host;
    peer_text = saved_peer;
    puts("PASS  changed Matter endpoints reject all stale and mixed address and port combinations");

    // Restoring the original prefixes cannot resurrect a revoked grant.
    ip6_addr_t replacement;
    assert(ip6addr_aton("fd42:23::cafe", &replacement));
    for (unsigned i = 0; i < 5; i++) {
        lab_matter_control(&pin);
        assert(pin.accepted);
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
        switch (i) {
        case 0: lab_service_off(); break;
        case 1: lab_auto_routes(pin.session, NULL, NULL); break;
        case 2: lab_auto_routes(pin.session, (const uint8_t *)replacement.addr, pin.peer); break;
        case 3: lab_auto_routes(pin.session, pin.host, (const uint8_t *)replacement.addr); break;
        case 4:
            lab_auto_routes(pin.session, NULL, NULL);
            assert(!lab_auto_ready());
            pin.discovery = lab_discovery_epoch(); // request issued during withdrawal
            break;
        }
        lab_auto_routes(pin.session, pin.host, pin.peer);
        if (i != 0) {
            // Neither a pre-change request nor one issued while down may arm on return.
            assert(pin.session == lab_generation() && lab_auto_ready());
            lab_matter_control(&pin);
            assert(!pin.accepted && pin.discovery != lab_discovery_epoch());
            pin.discovery = lab_discovery_epoch();
        }
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
        inject_service(&eth, SERVICE_UDP, 49152, 5540, 64, NULL);
    }
    lab_matter_control(&pin);
    assert(pin.accepted);
    inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, &eth);
    lab_service_off();
    puts("PASS  Matter rejects a request queued during withdrawal and accepts a fresh request");
    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    puts("PASS  automatic Matter permits one checksummed UDP pair until expiry, revocation or route change");
}

static void test_service(void)
{
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;
    struct lab_hold_stats before = lab_hold_stats();

    // Default: no UDP or TCP transit, even while reverse echo is enabled.
    lab_reverse_arm(lab_generation());
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
    lab_reverse_off();

    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    assert(lab_service_enabled(NULL, NULL) && !lab_reverse_enabled());
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
    // Replay a valid datagram under a fresh grant but split its IPv6
    // header. lwIP drops it, so it must not open the return path.
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    struct pbuf *split = pbuf_alloc(PBUF_LINK, 39, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, service_len - 39, PBUF_RAM);
    assert(split && tail);
    pbuf_cat(split, tail);
    assert(pbuf_take(split, service_wire, service_len) == ERR_OK);
    sent = NULL;
    assert(ip6_input(split, &eth) == ERR_OK && !sent);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 63, &eth);
    inject_service(&ot, SERVICE_UDP, 5683, 49153, 63, NULL);
    const char *saved_peer = peer_text;
    peer_text = "fd5a:33b4:1701:2::dead";
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 63, NULL);
    peer_text = saved_peer;
    clock_ms += 29999;
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 63, &eth);
    clock_ms++;
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 63, NULL);
    for (unsigned i = 0; i < 8; i++)
        inject_service(&eth, SERVICE_UDP, 49152 + i, 5683, 64, &ot);
    inject_service(&eth, SERVICE_UDP, 49160, 5683, 64, NULL);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 63, NULL);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, &ot);
    inject_service(&eth, SERVICE_UDP, 49152, 5684, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 49152, 5683, 64, NULL); // Thread client to wired port
    inject_service(&eth, SERVICE_TCP, 49152, 5683, 64, NULL);
    // Echo still works and reverse echo stays off.
    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    inject(&eth, 64, &ot);
    inject_echo(&ot, 64, NULL, 128);
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;

    // During promotion, a source port with the echo request type byte
    // (128) is forwarded at once, never held in the election queue.
    unsigned token = lab_hold_token();
    lab_hold_transit();
    inject_service(&eth, SERVICE_UDP, 0x8000, 5683, 64, &ot);
    struct lab_hold_stats during = lab_hold_stats();
    assert(during.enqueued == before.enqueued && during.full == before.full);
    lab_finish_hold(token + 1, UINT64_MAX);

    // A router-owned Thread address must not serve or answer as a peer.
    ip6_addr_t own;
    assert(ip6addr_aton(peer_text, &own));
    netif_ip6_addr_set(&ot, 1, &own);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, NULL);
    inject_service(&ot, SERVICE_UDP, 5683, 49152, 64, NULL);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);

    lab_service_arm(lab_generation(), SERVICE_TCP, 8080);
    inject_service(&ot, SERVICE_TCP, 8080, 49152, 64, NULL);
    inject_service(&eth, SERVICE_TCP, 49152, 8080, 64, &ot);
    inject_service(&ot, SERVICE_TCP, 8080, 49152, 64, &eth);
    tcp_reply = 0x02;
    inject_service(&ot, SERVICE_TCP, 8080, 49152, 64, NULL);
    tcp_reply = 0x12;
    tcp_offset = 0x40;
    inject_service(&eth, SERVICE_TCP, 49152, 8080, 64, NULL);
    tcp_offset = 0x60;
    inject_service(&eth, SERVICE_TCP, 49152, 8080, 64, NULL);
    tcp_offset = 0x50;
    inject_service(&eth, SERVICE_UDP, 49152, 8080, 64, NULL);

    // Ethernet loss ends the session; a later grant needs the fresh one.
    lab_link_down();
    inject_service(&eth, SERVICE_TCP, 49152, 8080, 64, NULL);
    lab_service_arm(lab_generation(), SERVICE_TCP, 8080);
    inject_service(&eth, SERVICE_TCP, 49152, 8080, 64, &ot);
    lab_service_off();
    inject_service(&ot, SERVICE_TCP, 8080, 49152, 64, NULL);
    lab_service_arm(lab_generation(), SERVICE_UDP, 5683);
    lab_disable();
    assert(!lab_service_enabled(NULL, NULL));
    lab_enable();
    inject_service(&eth, SERVICE_UDP, 49152, 5683, 64, NULL);

    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    puts("PASS  lwIP forwards opt-in UDP and TCP for one wired host and service port only");
}

static void test_nd(void)
{
    struct nd_message *ra = calloc(1, sizeof(*ra) + 16);
    assert(ra && ip6addr_aton("ff02::1", &ra->address));
    ra->length = 16;
    ra->data[0] = 134;
    sent = NULL;
    assert(nd_send(&eth, ra) == ERR_OK && sent == &eth);
    assert(wire[7] == 255 && wire[6] == 58 && wire[40] == 134);
    assert(!memcmp(wire + 8, netif_ip6_addr(&eth, 0)->addr, 16));

    assert(!memcmp(ra->data + 8, (uint8_t[4]){0}, 4));
#if LAB_FAST_NUD
    assert(!memcmp(wire + 48, (uint8_t[]){0, 0, 0x13, 0x88}, 4));
#else
    assert(!memcmp(wire + 48, (uint8_t[4]){0}, 4));
#endif

    // Split inside the checksum field to exercise the real chained input path.
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 43, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, sizeof(wire) - 43, PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, wire, sizeof(wire)) == ERR_OK);
#if LAB_FAST_NUD
    assert(!nd_receive(&eth, p)); // reflected local advertisement
#endif
    struct nd_message *rx = nd_receive(&ot, p);
    assert(rx && rx->length == 16 && !memcmp(rx->data, wire + 40, 16));
    assert(!memcmp(rx->rx_destination, wire + 24, 16));
    free(rx);
    pbuf_put_at(p, 7, 254);
    assert(!nd_receive(&ot, p));
    pbuf_put_at(p, 7, 255);
    pbuf_put_at(p, 55, 1);
    assert(!nd_receive(&ot, p));
    // Leave explicit timers, solicitations and invalid codes untouched.
    for (unsigned i = 0; i < 3; i++) {
        ra->data[0] = i == 1 ? 133 : 134;
        ra->data[1] = i == 2;
        ra->data[11] = i == 0 ? 42 : 0;
        sent = NULL;
        assert(nd_send(&eth, ra) == ERR_OK);
        assert(!memcmp(wire + 48, ra->data + 8, 4));
    }
    ra->data[1] = 0;
    // Generate valid checksums for each invalid destination and option.
    const struct {
        const char *dst;
        uint8_t type, option_len;
        bool accepted;
    } cases[] = {
        {"ff02::2", 134, 0, false},  // RA sent to all routers
        {"fe80::99", 134, 0, false}, // another host
        {"ff02::2", 133, 0, false},  // zero-length option
        {"ff02::2", 133, 2, false},  // option exceeds packet
        {"ff02::2", 133, 1, true},   // valid solicitation
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        assert(ip6addr_aton(cases[i].dst, &ra->address));
        ra->data[0] = cases[i].type;
        ra->data[8] = 1;
        ra->data[9] = cases[i].option_len;
        sent = NULL;
        assert(nd_send(&eth, ra) == ERR_OK);
        assert(pbuf_take(p, wire, sizeof(wire)) == ERR_OK);
        rx = nd_receive(&eth, p);
        assert((rx != NULL) == cases[i].accepted);
        free(rx);
    }
    free(ra);
    pbuf_free(p);
    puts("PASS  ND destinations and option lengths");
    puts("PASS  ND link-local source, hop limit, chained checksum and corruption checks");
}

static unsigned received_type;

static void check_nd(struct pbuf *p)
{
    struct nd_message *msg = nd_receive(&eth, p);
    if (msg) {
        uint8_t destination[16];
        assert(pbuf_copy_partial(p, destination, sizeof(destination), 24) == sizeof(destination));
        assert(!memcmp(msg->rx_destination, destination, sizeof(destination)));
        received_type = msg->data[0];
    }
    free(msg);
}

// lwIP can send both router and neighbor solicitations on receipt of an RA.
static err_t capture_discovery(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    unsigned type = pbuf_get_at(p, 40);
    assert(out == &eth && dst && (type == 133 || type == 135));
    return ERR_OK;
}

static void test_dispatch(void)
{
    eth.output_ip6 = capture_discovery;
    lab_set_nd_receiver(check_nd);
    const struct {
        const char *src;
        uint8_t type, len, hops, expected;
        bool unicast, bad_target;
    } cases[] = {
        {"::", 133, 8, 255, 133, false, false},
        {"::", 133, 16, 255, 0, false, false}, // unspecified source with source link-layer option
        {"fe80::42", 133, 8, 255, 133, false, false},
        {"::", 134, 16, 255, 0, false, false},
        {"fe80::42", 134, 16, 255, 134, false, false},
        {"fe80::42", 134, 16, 254, 0, false, false},
        {"fe80::42", 136, 24, 255, 136, false, false},
        {"fe80::42", 136, 16, 255, 0, false, false},
        {"fe80::42", 134, 16, 255, 134, true, false},
        {"fe80::42", 136, 24, 255, 136, true, false},
        {"fe80::42", 136, 24, 255, 0, true, true},
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        ip6_addr_t src, dst;
        uint8_t type = cases[i].type, len = cases[i].len;
        assert(ip6addr_aton(cases[i].src, &src));
        assert(ip6addr_aton(cases[i].unicast ? "fe80::a" : type == 133 ? "ff02::2" : "ff02::1", &dst));
        uint8_t data[64] = {0x60, [5] = len, [6] = 58, [7] = cases[i].hops, [40] = type};
        memcpy(data + 8, src.addr, 16);
        memcpy(data + 24, dst.addr, 16);
        if (type == 133 && len == 16) data[48] = data[49] = 1;
        if (type == 136) memcpy(data + 48, src.addr, 16);
        if (cases[i].bad_target) data[48] = 0xfd;
        struct pbuf body = { .payload = data + 40, .len = len, .tot_len = len };
        uint16_t sum = ip6_chksum_pseudo(&body, 58, len, &src, &dst);
        memcpy(data + 42, &sum, 2);
        struct pbuf *p = pbuf_alloc(PBUF_LINK, 40 + len, PBUF_RAM);
        assert(p && pbuf_take(p, data, 40 + len) == ERR_OK);
        received_type = 0;
        assert(ip6_input(p, &eth) == ERR_OK);
        assert(received_type == cases[i].expected);
    }
    lab_set_nd_receiver(NULL);
    eth.output_ip6 = capture;
    puts("PASS  lwIP dispatches valid solicitations and advertisements during startup");
}

static unsigned na_flags;

static err_t capture_na(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(out == &eth);
    if (pbuf_get_at(p, 6) == 0) return ERR_OK; // MLD join/leave
    uint8_t packet[72];
    assert(!na_flags && p->tot_len == sizeof(packet));
    assert(pbuf_copy_partial(p, packet, sizeof(packet), 0) == sizeof(packet));
    const ip6_addr_t *src = netif_ip6_addr(out, 0);
    assert(packet[6] == 58 && packet[7] == 255 && packet[40] == 136 && !packet[41]);
    assert(!memcmp(packet + 8, src->addr, 16) && !memcmp(packet + 24, dst->addr, 16));
    assert(!memcmp(packet + 48, src->addr, 16) && packet[64] == 2 && packet[65] == 1);
    assert(!memcmp(packet + 66, out->hwaddr, 6));
    struct pbuf body = {.payload = packet + 40, .len = 32, .tot_len = 32};
    assert(ip6_chksum_pseudo(&body, 58, 32, src, dst) == 0);
    na_flags = packet[44];
    ip6_addr_t expected;
    assert(ip6addr_aton(na_flags & ND6_FLAG_SOLICITED ? "fe80::42" : "ff02::1", &expected));
    assert(!memcmp(expected.addr, dst->addr, 16));
    return ERR_OK;
}

static void test_dad_router_flag(bool routing)
{
    // Exercise the pinned lwIP responder for an already preferred gateway,
    // first with a regular solicitation and then a duplicate-address probe.
    const ip6_addr_t *target = netif_ip6_addr(&eth, 0);
    ip6_addr_t group;
    ip6_addr_set_solicitednode(&group, target->addr[3]);
    ip6_addr_assign_zone(&group, IP6_MULTICAST, &eth);
    eth.output_ip6 = capture_na;
    eth.hwaddr_len = 6;
    memcpy(eth.hwaddr, (uint8_t[]){2, 0, 0, 0, 0, 10}, 6);
    assert(mld6_joingroup_netif(&eth, &group) == ERR_OK);
    unsigned flags[2];
    assert((lab_enabled() && lab_auto_ready()) == routing);
    enum { REGULAR, DAD, NONCE, BAD_SOURCE_OPT, ZERO_LENGTH, TRUNCATED, BAD_HOP, BAD_CHECKSUM, WRONG_GROUP };
    for (int mode = REGULAR; mode <= (routing ? WRONG_GROUP : DAD); ++mode) {
        bool dad = mode != REGULAR;
        ip6_addr_t src;
        assert(ip6addr_aton(dad ? "::" : "fe80::42", &src));
        uint8_t len = mode == DAD ? 24 : 32;
        uint8_t data[72] = {0x60, [5] = len, [6] = 58, [7] = 255, [40] = 135,
                            [64] = 1, 1, 2, 0, 0, 0, 0, 42};
        memcpy(data + 8, src.addr, 16);
        memcpy(data + 24, group.addr, 16);
        memcpy(data + 48, target->addr, 16);
        if (dad && mode != BAD_SOURCE_OPT) data[64] = 14; // DAD nonce
        if (mode == ZERO_LENGTH) data[65] = 0;
        if (mode == TRUNCATED) data[65] = 2;
        if (mode == BAD_HOP) data[7] = 254;
        if (mode == WRONG_GROUP) {
            assert(ip6addr_aton("ff02::1", &group));
            memcpy(data + 24, group.addr, 16);
        }
        struct pbuf body = {.payload = data + 40, .len = len, .tot_len = len};
        uint16_t sum = ip6_chksum_pseudo(&body, 58, len, &src, &group);
        memcpy(data + 42, &sum, 2);
        if (mode == BAD_CHECKSUM) data[42] ^= 1;
        unsigned first = mode == NONCE ? 53 : 40u + len;
        struct pbuf *p = pbuf_alloc(PBUF_LINK, first, PBUF_RAM);
        assert(p);
        if (mode == NONCE) {
            struct pbuf *tail = pbuf_alloc(PBUF_RAW, 40 + len - first, PBUF_RAM);
            assert(tail);
            pbuf_cat(p, tail);
        }
        assert(pbuf_take(p, data, 40 + len) == ERR_OK);
        if (routing && mode == DAD) {
            // The router hook must not intercept lwIP's own collision detection.
            netif_ip6_addr_set_state(&eth, 0, IP6_ADDR_TENTATIVE);
            assert(!lwip_hook_ip6_input(p, &eth));
            netif_ip6_addr_set_state(&eth, 0, IP6_ADDR_PREFERRED);
        }
        na_flags = 0;
        assert(ip6_input(p, &eth) == ERR_OK);
        if (mode <= DAD) flags[mode] = na_flags;
        else if (mode == NONCE) assert(na_flags == (ND6_FLAG_ROUTER | ND6_FLAG_OVERRIDE));
        else assert(!na_flags);
        assert(netif_ip6_addr_state(&eth, 0) == IP6_ADDR_PREFERRED);
    }
    ip6_addr_set_solicitednode(&group, target->addr[3]);
    ip6_addr_assign_zone(&group, IP6_MULTICAST, &eth);
    assert(mld6_leavegroup_netif(&eth, &group) == ERR_OK);
    eth.hwaddr_len = 0;
    memset(eth.hwaddr, 0, sizeof(eth.hwaddr));
    eth.output_ip6 = capture;
#if ESP_LWIP && LWIP_FORCE_ROUTER_FORWARDING
    assert(flags[0] == (ND6_FLAG_ROUTER | ND6_FLAG_SOLICITED | ND6_FLAG_OVERRIDE));
#else
    assert(flags[0] == (ND6_FLAG_SOLICITED | ND6_FLAG_OVERRIDE));
#endif
    assert(flags[1] == (ND6_FLAG_OVERRIDE | (routing ? ND6_FLAG_ROUTER : 0)));
    printf("PASS  NA flags routing=%d solicited=0x%02x dad=0x%02x\n", routing, flags[0], flags[1]);
}

static void test_onlink(void)
{
    struct nd_address address = { .owned = -1 };
    ip6_addr_t existing;
    assert(ip6addr_aton("fd13:11::a", &existing));
    const uint8_t *prefix = (const uint8_t *)existing.addr;
    netif_ip6_addr_set(&eth, 1, &existing);
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_PREFERRED);
    assert(nd_onlink(&eth, &address, prefix) && address.owned == -1);
    assert(!nd_onlink(&eth, &address, NULL));
    assert(ip6_addr_isvalid(netif_ip6_addr_state(&eth, 1)));
    netif_ip6_addr_set_state(&eth, 1, IP6_ADDR_INVALID);

    netif_ip6_addr_set_state(&eth, 0, IP6_ADDR_TENTATIVE);
    assert(!nd_onlink(&eth, &address, prefix) && address.owned == -1);
    netif_ip6_addr_set_state(&eth, 0, IP6_ADDR_PREFERRED);
    assert(!nd_onlink(&eth, &address, prefix) && address.tentative);
    int slot = address.owned;
    assert(slot > 0 && ip6_addr_cmp(netif_ip6_addr(&eth, slot), &existing));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    uint8_t omr[8] = {0xfd, 0x42};
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_DUPLICATED);
    assert(!nd_routes_ready(&eth, &address, prefix, omr, 0) && address.duplicated);
    assert(!address.tentative);
    assert(!nd_onlink(&eth, &address, NULL) && address.owned == -1);
    assert(ip6_addr_isinvalid(netif_ip6_addr_state(&eth, slot)));
    assert(!nd_onlink(&eth, &address, prefix) && !address.duplicated);
    slot = address.owned;
    assert(slot > 0 && ip6_addr_istentative(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    puts("PASS  automatic duplicate removal permits a fresh tentative address");
    assert(nd_routes_ready(&eth, &address, prefix, omr, 0));
    assert(!address.tentative);
    assert(!nd_routes_ready(&eth, &address, prefix, NULL, 0));
    assert(address.owned == slot && netif_ip6_addr_state(&eth, slot) == IP6_ADDR_PREFERRED);
    assert(nd_routes_ready(&eth, &address, prefix, omr, 0));
    puts("PASS  transient OMR loss closes transit without restarting Ethernet DAD");
    // Skip the withdrawal callback entirely during a brief cable bounce.
    assert(!nd_routes_ready(&eth, &address, prefix, omr, 1));
    slot = address.owned;
    assert(slot > 0 && ip6_addr_istentative(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(nd_routes_ready(&eth, &address, prefix, omr, 1));
    // If a different owner replaced the slot while we were away, keep it.
    ip6_addr_t replacement;
    assert(ip6addr_aton("fd13:11::b", &replacement));
    netif_ip6_addr_set(&eth, slot, &replacement);
    assert(!nd_routes_ready(&eth, &address, prefix, omr, 2));
    assert(ip6_addr_isvalid(netif_ip6_addr_state(&eth, slot)));
    assert(ip6_addr_cmp(netif_ip6_addr(&eth, slot), &replacement));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_INVALID);
    assert(!nd_routes_ready(&eth, &address, prefix, omr, 2));
    slot = address.owned;
    assert(slot > 0 && ip6_addr_istentative(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(nd_routes_ready(&eth, &address, prefix, omr, 2));
    puts("PASS  missed withdrawal repeats automatic DAD and preserves a replaced slot");
    netif_set_link_down(&eth);
    assert(!nd_onlink(&eth, &address, prefix) && address.owned == -1);
    assert(ip6_addr_isinvalid(netif_ip6_addr_state(&eth, slot)));
    netif_set_link_up(&eth);
    // Reconnect requires fresh DAD, even when the prefix has not changed.
    assert(!nd_onlink(&eth, &address, prefix));
    slot = address.owned;
    assert(slot > 0 && ip6_addr_cmp(netif_ip6_addr(&eth, slot), &existing));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(nd_onlink(&eth, &address, prefix));
    assert(!nd_onlink(&eth, &address, NULL) && address.owned == -1);
    assert(ip6_addr_isinvalid(netif_ip6_addr_state(&eth, slot)));
    ip6_addr_t fixed = {0};
    memcpy(fixed.addr, ethernet_router, 16);
    nd_static_address(&eth, &address, &fixed);
    slot = address.owned;
    assert(slot > 0 && ip6_addr_cmp(netif_ip6_addr(&eth, slot), &fixed));
    assert(!address.duplicated);
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_DUPLICATED);
    assert(!nd_static_address(&eth, &address, &fixed) && address.duplicated);
    assert(!nd_static_address(&eth, &address, NULL) && !address.duplicated);
    assert(ip6_addr_isinvalid(netif_ip6_addr_state(&eth, slot)));
    assert(!nd_static_address(&eth, &address, &fixed));
    slot = address.owned;
    assert(slot > 0 && ip6_addr_istentative(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(nd_static_address(&eth, &address, &fixed));
    assert(!nd_static_address(&eth, &address, NULL));
    assert(ip6_addr_isinvalid(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set(&eth, slot, &fixed);
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(nd_static_address(&eth, &address, &fixed) && address.owned == -1);
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_DUPLICATED);
    assert(!nd_static_address(&eth, &address, &fixed) && address.duplicated);
    assert(!nd_static_address(&eth, &address, NULL));
    assert(ip6_addr_isduplicated(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_PREFERRED);
    assert(!nd_static_address(&eth, &address, NULL));
    assert(ip6_addr_isvalid(netif_ip6_addr_state(&eth, slot)));
    netif_ip6_addr_set_state(&eth, slot, IP6_ADDR_INVALID);
    puts("PASS  cancellation removes owned manual gateway and preserves borrowed gateway");
    puts("PASS  borrowed address preserved, DAD gates routes, link loss removes owned address");
}

struct fifo_frame {
    struct netif *out;
    uint16_t len;
    uint16_t seq;
    uint8_t ttl;
    uint8_t type;
    uint8_t tail;
    ip6_addr_t dst;
};

static struct fifo_frame fifo_log[8];
static unsigned fifo_count, fifo_advance_ms;
static bool fifo_reconnect;

static void reset_fifo_log(void)
{
    memset(fifo_log, 0, sizeof(fifo_log));
    fifo_count = 0;
}

static err_t capture_fifo(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(fifo_count < sizeof(fifo_log) / sizeof(fifo_log[0]));
    assert(p->tot_len >= 48);
    uint8_t header[48];
    assert(pbuf_copy_partial(p, header, sizeof(header), 0) == sizeof(header));
    assert(!memcmp(dst->addr, header + 24, 16));
    ip6_addr_t src_ip = {0}, dst_ip = {0};
    memcpy(src_ip.addr, header + 8, 16);
    memcpy(dst_ip.addr, header + 24, 16);
    uint16_t payload_len = p->tot_len - 40;
    struct pbuf *body = pbuf_alloc(PBUF_RAW, payload_len, PBUF_RAM);
    assert(body);
    assert(pbuf_copy_partial(p, body->payload, payload_len, 40) == payload_len);
    assert(ip6_chksum_pseudo(body, 58, payload_len, &src_ip, &dst_ip) == 0);
    pbuf_free(body);

    struct fifo_frame *f = &fifo_log[fifo_count++];
    f->out = out;
    f->len = p->tot_len;
    f->ttl = header[7];
    f->type = header[40];
    f->seq = ((uint16_t)header[46] << 8) | header[47];
    f->tail = pbuf_get_at(p, p->tot_len - 1);
    f->dst = *dst;
    clock_ms += fifo_advance_ms;
    if (fifo_reconnect) {
        fifo_reconnect = false;
        assert(out == &ot && f->type == 128);
        lab_link_down();
        lab_auto_routes(lab_generation(), (const uint8_t *)src_ip.addr, (const uint8_t *)dst_ip.addr);
    }
    return ERR_OK;
}

static void inject_seq(struct netif *in, unsigned ttl, uint16_t seq,
                       const char *src_text, const char *dst_text)
{
    ip6_addr_t src, dst;
    assert(ip6addr_aton(src_text, &src) && ip6addr_aton(dst_text, &dst));
    uint8_t packet[56] = { 0x60, 0, 0, 0, 0, 16, 58, ttl,
                            [40] = in == &eth ? 128 : 129, [45] = 5,
                            [46] = (uint8_t)(seq >> 8), [47] = (uint8_t)seq };
    memcpy(packet + 8, src.addr, 16);
    memcpy(packet + 24, dst.addr, 16);
    memcpy(packet + 48, "lab-ping", 8);
    struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(packet), PBUF_RAM);
    assert(p && pbuf_take(p, packet, sizeof(packet)) == ERR_OK);
    assert(pbuf_remove_header(p, 40) == 0);
    uint16_t checksum = ip6_chksum_pseudo(p, 58, 16, &src, &dst);
    memcpy(packet + 42, &checksum, 2);
    assert(pbuf_add_header(p, 40) == 0);
    assert(pbuf_take(p, packet, sizeof(packet)) == ERR_OK);
    assert(ip6_input(p, in) == ERR_OK);
}

static void inject_chained_echo(unsigned len, uint16_t seq, unsigned first, uint16_t id, bool corrupt)
{
    ip6_addr_t src, dst;
    assert(ip6addr_aton(host_text, &src) && ip6addr_aton(peer_text, &dst));
    uint8_t packet[1281] = {0x60, [4] = (uint8_t)((len - 40) >> 8), [5] = (uint8_t)(len - 40),
                            [6] = 58, [7] = 64, [40] = 128,
                            [44] = (uint8_t)(id >> 8), [45] = (uint8_t)id,
                            [46] = (uint8_t)(seq >> 8), [47] = (uint8_t)seq,
                            [1279] = 0xab};
    memcpy(packet + 8, src.addr, 16);
    memcpy(packet + 24, dst.addr, 16);
    struct pbuf body = { .payload = packet + 40, .len = len - 40, .tot_len = len - 40 };
    uint16_t checksum = ip6_chksum_pseudo(&body, 58, len - 40, &src, &dst);
    if (corrupt) checksum ^= 1;
    memcpy(packet + 42, &checksum, 2);
    struct pbuf *p = pbuf_alloc(PBUF_LINK, first, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, len - first, PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, packet, len) == ERR_OK);
    assert(ip6_input(p, &eth) == ERR_OK);
}

static void inject_chained_mtu(unsigned len, uint16_t seq, unsigned first)
{
    inject_chained_echo(len, seq, first, 0, false);
}

static void test_promotion_fifo(void)
{
    ip6_addr_t host_addr, peer_addr, other_omr, other_lan;
    assert(ip6addr_aton(host_text, &host_addr));
    assert(ip6addr_aton(peer_text, &peer_addr));
    assert(ip6addr_aton("fd42:99::cafe", &other_omr));
    assert(ip6addr_aton("fd14:88::981", &other_lan));

    eth.output_ip6 = capture_fifo;
    ot.output_ip6 = capture_fifo;

    // 1. FIFO ordering, exact capacity (4), drop-tail on overflow, stale token,
    //    single hop decrement per packet, valid checksum, idempotent finish.
    reset_fifo_log();
    unsigned before = lab_hold_token();
    lab_hold_transit();
    const uint8_t ttls[6] = {64, 63, 2, 10, 64, 64};
    for (unsigned i = 0; i < 6; i++)
        inject_seq(&eth, ttls[i], (uint16_t)(i + 1), host_text, peer_text);
    assert(fifo_count == 0);
    lab_finish_hold(before, UINT64_MAX);
    lab_finish_hold(before, 0);
    assert(fifo_count == 0);
    unsigned current_token = lab_hold_token();
    lab_finish_hold(current_token, UINT64_MAX);
    assert(fifo_count == 4);
    for (unsigned i = 0; i < 4; i++) {
        assert(fifo_log[i].out == &ot);
        assert(fifo_log[i].seq == i + 1);
        assert(fifo_log[i].ttl == ttls[i] - 1);
        assert(fifo_log[i].type == 128 && fifo_log[i].len == 56);
        assert(ip6_addr_cmp(&fifo_log[i].dst, &peer_addr));
    }
    // Second finish with same token must be a no-op (no duplicates).
    lab_finish_hold(current_token, UINT64_MAX);
    assert(fifo_count == 4);
    struct lab_hold_stats stats = lab_hold_stats();
    assert(stats.enqueued == 4 && stats.reinjected == 4 && stats.full == 2);
    assert(!stats.no_memory && !stats.expired && !stats.cancelled);
    // Subsequent packet forwards immediately once hold is finished.
    inject_seq(&eth, 64, 7, host_text, peer_text);
    assert(fifo_count == 5 && fifo_log[4].seq == 7 && fifo_log[4].ttl == 63);

    // 2. Replies bypass the hold; invalid ttl==1 drops before queuing without consuming slots.
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 1, 10, host_text, peer_text);
    assert(fifo_count == 0);
    inject_seq(&ot, 64, 99, peer_text, host_text);
    assert(fifo_count == 1 && fifo_log[0].out == &eth && fifo_log[0].seq == 99 &&
           fifo_log[0].type == 129 && fifo_log[0].ttl == 63);
    for (uint16_t s = 11; s <= 14; s++)
        inject_seq(&eth, 64, s, host_text, peer_text);
    assert(fifo_count == 1);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 5);
    for (unsigned i = 0; i < 4; i++)
        assert(fifo_log[1 + i].out == &ot && fifo_log[1 + i].seq == 11 + i);

    // 3. Expiry boundary (2999 ms delivers, 3000 ms drops) and uint32_t sys_now() wraparound.
    reset_fifo_log();
    clock_ms = 1000;
    lab_hold_transit();
    inject_seq(&eth, 64, 21, host_text, peer_text);
    clock_ms += 1000;
    inject_seq(&eth, 64, 22, host_text, peer_text);
    clock_ms += 1999; // 2999 ms since first queued packet
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 2 && fifo_log[0].seq == 21 && fifo_log[1].seq == 22);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 23, host_text, peer_text);
    clock_ms += 2999;
    inject_seq(&eth, 64, 24, host_text, peer_text);
    clock_ms += 1; // exactly 3000 ms since first queued packet
    inject_seq(&eth, 64, 25, host_text, peer_text);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 2 && fifo_log[0].seq == 24 && fifo_log[1].seq == 25);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 100, host_text, peer_text);
    lab_hold_transit();
    inject_seq(&eth, 64, 101, host_text, peer_text);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1 && fifo_log[0].seq == 101);

    // 32-bit wraparound across UINT32_MAX: 2500 ms delivers, 3000 ms drops.
    reset_fifo_log();
    clock_ms = UINT32_MAX - 1000u;
    lab_hold_transit();
    inject_seq(&eth, 64, 26, host_text, peer_text);
    clock_ms += 2500u;
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1 && fifo_log[0].seq == 26 && fifo_log[0].ttl == 63);

    reset_fifo_log();
    clock_ms = UINT32_MAX - 500u;
    lab_hold_transit();
    inject_seq(&eth, 64, 27, host_text, peer_text);
    clock_ms += 3000u;
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);

    stats = lab_hold_stats();
    assert(stats.max_wait_ms == 2999 && stats.expired == 2 && stats.cancelled == 1);

    // 4. Cancellation (deliver=false), disable, link loss, and router-owned target.
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 31, host_text, peer_text);
    inject_seq(&eth, 64, 32, host_text, peer_text);
    lab_finish_hold(lab_hold_token(), 0);
    assert(fifo_count == 0);
    inject_seq(&eth, 64, 33, host_text, peer_text);
    assert(fifo_count == 1 && fifo_log[0].seq == 33);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 34, host_text, peer_text);
    lab_disable();
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);
    lab_enable();
    inject_seq(&eth, 64, 35, host_text, peer_text);
    assert(fifo_count == 1 && fifo_log[0].seq == 35);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 36, host_text, peer_text);
    netif_set_link_down(&ot);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);
    netif_set_link_up(&ot);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 37, host_text, peer_text);
    netif_set_link_down(&eth);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);
    netif_set_link_up(&eth);

    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 38, host_text, peer_text);
    netif_ip6_addr_set(&ot, 1, &peer_addr);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);

    // 5. Prefix changes (same generation OMR/LAN replacement and withdrawal) and generation change.
    //    Old-prefix packet queued before OMR swap is dropped on release while a new-prefix packet
    //    queued after the swap in the same hold is delivered.
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 51, host_text, peer_text);
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)other_omr.addr);
    inject_seq(&eth, 64, 52, host_text, "fd42:99::cafe");
    assert(fifo_count == 0);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1 && fifo_log[0].seq == 52 && fifo_log[0].ttl == 63 &&
           ip6_addr_cmp(&fifo_log[0].dst, &other_omr));

    reset_fifo_log();
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    lab_hold_transit();
    inject_seq(&eth, 64, 53, host_text, peer_text);
    lab_auto_routes(lab_generation(), (const uint8_t *)other_lan.addr, (const uint8_t *)peer_addr.addr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);

    reset_fifo_log();
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    lab_hold_transit();
    inject_seq(&eth, 64, 54, host_text, peer_text);
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);

    reset_fifo_log();
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    lab_hold_transit();
    inject_seq(&eth, 64, 55, host_text, peer_text);
    lab_invalidate();
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);

    // The Ethernet task can disconnect after policy lookup but before
    // an empty FIFO records its first request. Reusing the same prefixes
    // after reconnect must never replay that request into the new session.
    reset_fifo_log();
    lab_hold_transit();
    disconnect_on_timestamp = true;
    inject_seq(&eth, 64, 56, host_text, peer_text);
    assert(!disconnect_on_timestamp);
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    inject_seq(&eth, 64, 57, host_text, peer_text);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1 && fifo_log[0].seq == 57);

    // Restoring identical prefixes after a failed route callback cannot
    // revive packets that were buffered before the failure.
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 58, host_text, peer_text);
    inject_seq(&eth, 64, 59, host_text, peer_text);
    unsigned prior_cancelled = lab_hold_stats().cancelled;
    lab_invalidate_if_current(lab_generation());
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(!fifo_count && lab_hold_stats().cancelled == prior_cancelled + 2);

    // 6. lwIP requires the entire IPv6 header in the first pbuf. The
    // election clone must not turn an otherwise rejected chain into a ping.
    reset_fifo_log();
    inject_chained_mtu(1280, 59, 39);
    assert(!fifo_count);
    lab_hold_transit();
    inject_chained_mtu(1280, 59, 39);
    inject_chained_mtu(1281, 60, 43);
    for (uint16_t s = 61; s <= 65; s++) inject_chained_mtu(1280, s, s == 61 ? 40 : 43);
    assert(fifo_count == 0);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 4);
    for (unsigned i = 0; i < 4; i++) {
        assert(fifo_log[i].out == &ot && fifo_log[i].len == 1280 &&
               fifo_log[i].seq == 61 + i && fifo_log[i].ttl == 63 && fifo_log[i].tail == 0xab);
    }

    // 7. Multicast ND reaches receiver immediately while hold is active and does not consume slots.
    reset_fifo_log();
    eth.output_ip6 = capture_discovery;
    lab_set_nd_receiver(check_nd);
    lab_hold_transit();
    {
        ip6_addr_t src, dst;
        assert(ip6addr_aton("fe80::42", &src) && ip6addr_aton("ff02::2", &dst));
        uint8_t rs[48] = {0x60, [5] = 8, [6] = 58, [7] = 255, [40] = 133};
        memcpy(rs + 8, src.addr, 16);
        memcpy(rs + 24, dst.addr, 16);
        struct pbuf body = { .payload = rs + 40, .len = 8, .tot_len = 8 };
        uint16_t sum = ip6_chksum_pseudo(&body, 58, 8, &src, &dst);
        memcpy(rs + 42, &sum, 2);
        struct pbuf *p = pbuf_alloc(PBUF_LINK, sizeof(rs), PBUF_RAM);
        assert(p && pbuf_take(p, rs, sizeof(rs)) == ERR_OK);
        received_type = 0;
        assert(ip6_input(p, &eth) == ERR_OK);
        assert(received_type == 133);
    }
    lab_set_nd_receiver(NULL);
    eth.output_ip6 = capture_fifo;
    for (uint16_t s = 71; s <= 74; s++)
        inject_seq(&eth, 64, s, host_text, peer_text);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 4 && fifo_log[0].seq == 71 && fifo_log[3].seq == 74);

    // 8. Empty hold finish leaves normal forwarding open.
    reset_fifo_log();
    lab_hold_transit();
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 0);
    inject_seq(&eth, 64, 75, host_text, peer_text);
    assert(fifo_count == 1 && fifo_log[0].seq == 75);

    // 9. An entire batch for a superseded OMR must not crowd out
    // requests eligible for the new prefix, even in the same session.
    const uint8_t *lan64 = (const uint8_t *)host_addr.addr;
    const uint8_t *omr = (const uint8_t *)peer_addr.addr;
    const uint8_t *replacement = (const uint8_t *)other_omr.addr;
    reset_fifo_log();
    lab_hold_transit();
    stats = lab_hold_stats();
    for (uint16_t s = 80; s <= 83; s++) inject_seq(&eth, 64, s, host_text, peer_text);
    lab_auto_routes(lab_generation(), lan64, replacement);
    for (uint16_t s = 84; s <= 87; s++) inject_seq(&eth, 64, s, host_text, "fd42:99::cafe");
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    printf("OMR swap delivered=%u full=%u cancelled=%u\n", fifo_count,
           lab_hold_stats().full - stats.full, lab_hold_stats().cancelled - stats.cancelled);
    assert(fifo_count == 4);
    for (unsigned i = 0; i < 4; i++) assert(fifo_log[i].seq == 84 + i && fifo_log[i].ttl == 63);
    assert(lab_hold_stats().cancelled == stats.cancelled + 4 && lab_hold_stats().full == stats.full);

    // Returning to the original pair cannot revive a superseded batch.
    lab_auto_routes(lab_generation(), lan64, omr);
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 88, host_text, peer_text);
    lab_auto_routes(lab_generation(), lan64, replacement);
    lab_auto_routes(lab_generation(), lan64, omr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(!fifo_count);
    lab_hold_transit();
    inject_seq(&eth, 64, 89, host_text, peer_text);
    lab_auto_routes(lab_generation(), (const uint8_t *)other_lan.addr, omr);
    lab_auto_routes(lab_generation(), lan64, omr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(!fifo_count);

    // A temporary absence during election without an intervening
    // replacement must still allow delivery within the original deadline.
    lab_hold_transit();
    inject_seq(&eth, 64, 90, host_text, peer_text);
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_auto_routes(lab_generation(), lan64, omr);
    lab_auto_routes(lab_generation(), lan64, omr);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1 && fifo_log[0].seq == 90);

    // Both requests remain young when the first output crosses the election deadline.
    for (unsigned delay = 0; delay <= 2; ++delay) {
        reset_fifo_log();
        stats = lab_hold_stats();
        lab_hold_transit();
        clock_ms += 3000;
        inject_seq(&eth, 64, 91, host_text, peer_text);
        inject_seq(&eth, 64, 92, host_text, peer_text);
        clock_ms += 1999;
        fifo_advance_ms = delay;
        lab_finish_hold(lab_hold_token(), clock_ms + 1);
        fifo_advance_ms = 0;
        unsigned expected = delay ? 1 : 2;
        assert(fifo_count == expected && fifo_log[0].seq == 91);
        if (!delay) assert(fifo_log[1].seq == 92);
        assert(lab_hold_stats().reinjected == stats.reinjected + expected);
        assert(lab_hold_stats().cancelled == stats.cancelled + 2 - expected);
    }
    puts("PASS  promotion deadline rechecked between queued packets");

    // Reconnect during the first output, before the next packet leaves
    // the same batch. The new session uses the same two prefixes.
    reset_fifo_log();
    stats = lab_hold_stats();
    lab_hold_transit();
    inject_seq(&eth, 64, 93, host_text, peer_text);
    inject_seq(&eth, 64, 94, host_text, peer_text);
    assert(!fifo_count && lab_hold_stats().enqueued == stats.enqueued + 2);
    fifo_reconnect = true;
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(!fifo_reconnect && fifo_count == 1 && fifo_log[0].seq == 93);
    assert(lab_hold_stats().reinjected == stats.reinjected + 1);
    assert(lab_hold_stats().cancelled == stats.cancelled + 1);
    inject_seq(&eth, 64, 95, host_text, peer_text);
    assert(fifo_count == 2 && fifo_log[1].seq == 95 && fifo_log[1].ttl == 63);
    puts("PASS  reconnect during promotion drain cancels the remaining old request");

    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    stats = lab_hold_stats();
    assert(stats.enqueued == stats.reinjected + stats.expired + stats.cancelled);
    assert(stats.full == 3 && stats.expired == 2 && stats.cancelled == 18);
    puts("PASS  promotion FIFO order, capacity, expiry, cancellation, prefix changes and MTU");
}

#ifdef LAB_MLD
#include "mld.h"

#ifdef LAB_BBR
#include "listener_snapshot.h"

static void post_view(unsigned session, uint64_t seq, bool primary)
{
    uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    struct thread_listeners_entry entry = {.group = {0xff, 5, [15] = 0x88}, .ttl_ms = 30000};
    size_t len;
    assert(listener_snapshot_encode(frame, sizeof(frame), seq, clock_ms,
                                    primary ? LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE : 0,
                                    &entry, primary ? 1 : 0, &len) == LISTENER_SNAPSHOT_OK);
    assert(lab_mld_post(session, frame, len));
}

static void test_thread_view(struct lab_mld_snapshot *s)
{
    unsigned first = lab_mld_session();
    assert(first && !s->thread_live);
    post_view(first, 1, true);
    lab_mld_service(NULL);
    lab_mld_control(s);
    assert(s->thread_live && s->thread_groups == 1 && s->listeners == 1 && s->applied == 1);
    post_view(first, 2, true);
    post_view(first, 3, false);
    lab_mld_control(s);
    assert(!s->thread_live && !s->thread_groups && s->listeners == 1 && s->role_lost == 1);
    post_view(first, 4, true);
    lab_mld_control(s);
    clock_ms += LISTENER_SNAPSHOT_DEFAULT_MAX_AGE_MS;
    lab_mld_control(s);
    assert(s->thread_live && s->thread_groups == 1);
    clock_ms++;
    lab_mld_control(s);
    assert(!s->thread_live && s->aged_out == 1 && s->listeners == 1);

    // A rejected update must fence both the previous table and a pending one.
    post_view(first, 5, true);
    lab_mld_control(s);
    post_view(first, 6, true);
    assert(!lab_mld_post(first, NULL, 0));
    lab_mld_control(s);
    assert(!s->thread_live && !s->thread_groups && s->listeners == 1);
    assert(lab_mld_session() && first != lab_mld_session());
    post_view(lab_mld_session(), 7, true);
    lab_mld_control(s);
    assert(s->thread_live && s->thread_groups == 1 && !sent);
    puts("PASS  TCP/IP listener view handles superseded snapshots, role loss, silence and failed delivery");
}
#endif

static void test_mld_ingress(void)
{
    // MLDv1 site-local report with Router Alert split over two pbufs.
    uint8_t report[72] = {0x60, [5] = 32, [7] = 1, [8] = 0xfe, 0x80, [23] = 2,
                          [24] = 0xff, 5, [39] = 0x55, [40] = 58, 0, 5, 2, 0, 0, 1, 0, 131};
    memcpy(report + 56, report + 24, 16);
    uint16_t sum = mld_icmpv6_checksum(report + 8, report + 24, report + 48, 24);
    report[50] = sum >> 8;
    report[51] = sum;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 43, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, sizeof(report) - 43, PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, report, sizeof(report)) == ERR_OK);
    struct lab_mld_snapshot s = {.action = LAB_MLD_START};
    lab_mld_control(&s);
    assert(!s.active && !lwip_hook_ip6_input(p, &eth));
    lab_enable();
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_mld_control(&s);
    assert(!s.active);
    s.action = LAB_MLD_START;
    lab_mld_control(&s);
    assert(s.active && !s.packets);
    assert(!lwip_hook_ip6_input(p, &ot));
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_mld_control(&s);
    assert(s.listeners == 1 && s.packets == 1 && s.joins == 1 && !sent);
    s.action = LAB_MLD_START;
    lab_mld_control(&s);
    assert(s.active && s.listeners == 1 && !s.querier && !s.queries);
#ifdef LAB_BBR
    test_thread_view(&s);
#endif
    pbuf_put_at(p, 50, report[50] ^ 1);
    assert(!lwip_hook_ip6_input(p, &eth));
    assert(pbuf_take(p, report, sizeof(report)) == ERR_OK);
    struct pbuf *large = pbuf_alloc(PBUF_RAW, 1501, PBUF_RAM);
    assert(large && pbuf_take(large, report, sizeof(report)) == ERR_OK);
    assert(!lwip_hook_ip6_input(large, &eth));
    pbuf_free(large);
    lab_mld_control(&s);
    assert(s.rejected == 2 && s.packets == 1);
    uint8_t query[72];
    memcpy(query, report, sizeof(query));
    query[25] = 2;
    query[39] = 1;
    query[48] = 130;
    query[50] = query[51] = 0;
    memset(query + 56, 0, 16);
    sum = mld_icmpv6_checksum(query + 8, query + 24, query + 48, 24);
    query[50] = sum >> 8;
    query[51] = sum;
    assert(pbuf_take(p, query, sizeof(query)) == ERR_OK);
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_mld_control(&s);
    assert(s.querier && s.queries == 1 && s.listeners == 1);
    query[39] = 2;
    query[48] = 132;
    query[50] = query[51] = 0;
    memcpy(query + 56, report + 56, 16);
    sum = mld_icmpv6_checksum(query + 8, query + 24, query + 48, 24);
    query[50] = sum >> 8;
    query[51] = sum;
    assert(pbuf_take(p, query, sizeof(query)) == ERR_OK);
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_mld_control(&s);
    assert(s.leaves == 1 && s.listeners == 1);
    assert(pbuf_take(p, report, sizeof(report)) == ERR_OK);
    clock_ms += MLD_DEFAULT_MALI_MS;
    lab_mld_control(&s);
    assert(s.active && !s.listeners && !s.querier && s.queries == 1);
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_disable();
    lab_enable();
    lab_mld_control(&s);
    assert(!s.active && !s.packets && !s.listeners);
    s.action = LAB_MLD_START;
    lab_mld_control(&s);
    assert(s.active && !s.rejected);
#ifdef LAB_BBR
    unsigned old = lab_mld_session();
    post_view(old, 8, true);
#endif
    s.action = LAB_MLD_STOP;
    lab_mld_control(&s);
    assert(!s.active);
    s.action = LAB_MLD_START;
    lab_mld_control(&s);
#ifdef LAB_BBR
    assert(lab_mld_session() != old && !s.thread_live && !s.thread_groups);
    assert(!lab_mld_post(old, NULL, 0));
    post_view(lab_mld_session(), 9, true);
    lab_mld_control(&s);
    assert(s.thread_live && s.thread_groups == 1);
#endif
    assert(!lwip_hook_ip6_input(p, &eth));
    lab_link_down();
    lab_mld_control(&s);
    assert(!s.active && !s.listeners && !s.packets);
    assert(pbuf_free(p) == 2);
    lab_disable();
    puts("PASS  passive MLD observes only Ethernet, preserves chained pbufs and resets on link loss");
}
#endif

static unsigned peer_outputs;
static err_t peer_reply(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    assert(out == &ot && pbuf_get_at(p, 40) == 129 && pbuf_get_at(p, 45) == 5);
    assert(!memcmp(dst->addr, wire + 8, 16));
    peer_outputs++;
    return pbuf_get_at(p, 47) == 9 ? ERR_IF : ERR_OK;
}

static void peer_request(unsigned seq, int corrupt, unsigned len)
{
    ip6_addr_t host, peer;
    assert(ip6addr_aton(host_text, &host) && ip6addr_aton(peer_text, &peer));
    uint8_t packet[1280] = {0x60, [4] = (len-40) >> 8, [5] = (uint8_t)(len-40),
                            [6] = 58, [7] = 63, [40] = 128, [45] = 5, [47] = seq};
    memcpy(packet + 8, host.addr, 16);
    memcpy(packet + 24, peer.addr, 16);
    memcpy(wire, packet, sizeof(wire));
    struct pbuf body = {.payload = packet + 40, .len = len-40, .tot_len = len-40};
    uint16_t checksum = ip6_chksum_pseudo(&body, 58, len-40, &host, &peer) ^ corrupt;
    memcpy(packet + 42, &checksum, 2);
    struct pbuf *p = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
    assert(p && pbuf_take(p, packet, len) == ERR_OK);
    assert(ip6_input(p, &ot) == ERR_OK);
}

static void test_peer_trace(void)
{
    ip6_addr_t host, peer;
    assert(ip6addr_aton(host_text, &host) && ip6addr_aton(peer_text, &peer));
    struct lab_peer_trace start = {.start = true}, end = {0};
    memcpy(start.host, host.addr, 16);
    memcpy(start.peer, peer.addr, 16);
    lab_peer_control(&start);
    assert(!start.ok);
    netif_ip6_addr_set(&ot, 1, &peer);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    ot.output_ip6 = peer_reply;
    lab_peer_control(&start);
    assert(start.ok);
    lab_peer_control(&start);
    assert(!start.ok);
    peer_request(0, 0, 56);
    peer_request(8, 1, 56);
    peer_request(9, 0, 56);
    peer_request(63, 0, 56);
    lab_peer_control(&end);
    assert(end.ok && !end.conflict && end.identifier == 5 && end.payload == 8);
    assert(end.received == (UINT64_C(1) << 63 | 769) && end.failed == 512);
    assert(end.accepted == (UINT64_C(1) << 63 | 1) && peer_outputs == 3);
    assert(ot.output_ip6 == peer_reply);
    lab_peer_control(&end);
    assert(!end.ok);
    for (unsigned i = 0; i < 3; i++) {
        lab_peer_control(&start);
        assert(start.ok);
        peer_request(9, 0, 1280);
        if (i) peer_request(i == 1 ? 9 : 64, 0, 1280);
        lab_peer_control(&end);
        assert(end.ok && end.conflict == (i != 0) && end.payload == 1232 && end.failed == 512);
    }
    lab_peer_control(&start);
    assert(start.ok);
    lab_invalidate();
    lab_peer_control(&end);
    assert(end.ok && end.conflict && ot.output_ip6 == peer_reply);
    ot.output_ip6 = capture;
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    netif_ip6_addr_set_parts(&ot, 1, 0, 0, 0, 0);
    puts("PASS  peer echo trace distinguishes input, checksum rejection and local output results");
}

// The departing gateway sees a reply from Thread even after it stopped
// forwarding. Split the ICMP header across pbufs, as on a real MTU frame.
enum drop_fault { DROP_CLEAN, DROP_CORRUPT, DROP_TRUNCATED, DROP_BAD_LENGTH };
static void chained_reply(struct netif *in, const uint8_t src[16], const uint8_t dst[16],
                          unsigned id, unsigned seq, unsigned payload, enum drop_fault fault)
{
    ip6_addr_t peer = {0}, host = {0};
    memcpy(peer.addr, src, 16);
    memcpy(host.addr, dst, 16);
    unsigned len = payload + 8;
    uint8_t packet[1280] = {0x60, [4] = len >> 8, (uint8_t)len, 58, 63,
                            [40] = 129, [44] = id >> 8, (uint8_t)id, seq >> 8, (uint8_t)seq};
    assert(len <= sizeof(packet) - 40);
    memcpy(packet + 8, peer.addr, 16);
    memcpy(packet + 24, host.addr, 16);
    packet[39 + len] = 0xab;
    struct pbuf body = {.payload = packet + 40, .len = len, .tot_len = len};
    uint16_t sum = ip6_chksum_pseudo(&body, 58, len, &peer, &host) ^ (fault == DROP_CORRUPT);
    memcpy(packet + 42, &sum, 2);
    if (fault == DROP_BAD_LENGTH) ++packet[5];
    struct pbuf *p = pbuf_alloc(PBUF_LINK, 43, PBUF_RAM);
    struct pbuf *tail = pbuf_alloc(PBUF_RAW, len - 3 - (fault == DROP_TRUNCATED), PBUF_RAM);
    assert(p && tail);
    pbuf_cat(p, tail);
    assert(pbuf_take(p, packet, p->tot_len) == ERR_OK);
    sent = NULL;
    assert(ip6_input(p, in) == ERR_OK);
}

static void drop_reply(struct netif *in, const struct lab_drop_trace *t, unsigned id,
                       unsigned seq, unsigned payload, enum drop_fault fault)
{
    chained_reply(in, t->peer, t->host, id, seq, payload, fault);
    assert(!sent);
}

static void arm_drop(struct lab_drop_trace *t)
{
    lab_auto_routes(lab_generation(), t->host, t->peer);
    lab_enable();
    lab_drop_control(t);
    assert(t->ok);
}

static void test_drop_trace(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_drop_trace start = {.start = true}, end = {0};
    memcpy(start.host, host->addr, 16);
    memcpy(start.peer, peer->addr, 16);
    lab_drop_control(&start);
    assert(!start.ok);
    lab_enable();
    lab_drop_control(&start); // no installed automatic routes
    assert(!start.ok);
    lab_auto_routes(lab_generation(), start.host, start.peer);
    netif_ip6_addr_set(&ot, 1, peer);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_drop_control(&start);
    assert(!start.ok);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    for (unsigned large = 0; large < 2; ++large) {
        unsigned payload = large ? 1232 : 8;
        arm_drop(&start);
        lab_drop_control(&start);
        assert(!start.ok);
        inject(&ot, 63, &eth); // forwarded before stop, never part of the drop stream
        clock_ms += 51;
        lab_stop_forwarding();
        lab_invalidate();
        assert(!lab_enabled());
        inject_echo(&ot, 63, NULL, 128);
        drop_reply(&eth, &start, 2, 17, payload, DROP_CLEAN);
        struct lab_drop_trace other = start;
        other.peer[15] ^= 1;
        drop_reply(&ot, &other, 2, 18, payload, DROP_CLEAN);
        other = start;
        other.host[15] ^= 1;
        drop_reply(&ot, &other, 2, 19, payload, DROP_CLEAN);
        clock_ms += large ? 0 : 13;
        drop_reply(&ot, &start, 0x1234, 63, payload, DROP_CLEAN);
        clock_ms += 42;
        drop_reply(&ot, &start, 0x1234, 0, payload, DROP_CLEAN);
        lab_drop_control(&end);
        assert(end.ok && !end.conflict && end.identifier == 0x1234 && end.payload == payload);
        assert(end.rejected == (UINT64_C(1) << 63 | 1));
        assert(end.first_seq == 63 && end.first_us == (large ? 0 : 13000));
        lab_drop_control(&end);
        assert(!end.ok);
    }
    for (unsigned i = 0; i < 9; ++i) {
        arm_drop(&start);
        lab_stop_forwarding();
        lab_invalidate();
        drop_reply(&ot, &start, 5, 3, 8, DROP_CLEAN);
        switch (i) {
        case 0: drop_reply(&ot, &start, 5, 3, 8, DROP_CLEAN); break; // duplicate
        case 1: drop_reply(&ot, &start, 6, 4, 8, DROP_CLEAN); break; // mixed ID
        case 2: drop_reply(&ot, &start, 5, 4, 1232, DROP_CLEAN); break; // mixed size
        case 3: drop_reply(&ot, &start, 5, 64, 8, DROP_CLEAN); break;
        case 4: drop_reply(&ot, &start, 5, 4, 8, DROP_CORRUPT); break;
        case 5: drop_reply(&ot, &start, 5, 4, 8, DROP_TRUNCATED); break;
        case 6: drop_reply(&ot, &start, 5, 4, 8, DROP_BAD_LENGTH); break;
        case 7: inject(&ot, 1, NULL); break;
        case 8:
            clock_ms += UINT32_MAX / 1000 + 1; // elapsed microseconds cannot fit
            inject(&ot, 63, NULL);
            break;
        }
        lab_drop_control(&end);
        assert(end.ok && end.conflict && end.rejected == 8);
    }
    for (unsigned i = 0; i < 6; ++i) {
        arm_drop(&start);
        switch (i) {
        case 0: break; // retrieval while still forwarding
        case 1: lab_disable(); lab_invalidate(); break; // ordinary shutdown
        case 2: lab_stop_forwarding(); break; // missing generation transition
        case 3: lab_stop_forwarding(); lab_invalidate(); lab_link_down(); break;
        case 4: lab_stop_forwarding(); lab_invalidate(); lab_enable(); break;
        case 5: lab_stop_forwarding(); lab_invalidate(); lab_stop_forwarding(); break;
        }
        lab_drop_control(&end);
        assert(end.ok && end.conflict && !end.rejected);
    }
    arm_drop(&start);
    lab_stop_forwarding();
    lab_invalidate();
    lab_drop_control(&end);
    assert(end.ok && !end.conflict && !end.rejected);
    puts("PASS  gateway drop trace binds checked Thread replies to a single intentional forwarding stop");
}

static struct pbuf *deferred_reply;

static err_t return_output(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t header[48];
    assert(out == &eth && !sent && pbuf_copy_partial(p, header, sizeof(header), 0) == sizeof(header));
    assert(!memcmp(dst->addr, header + 24, 16) && header[7] == 62 && header[40] == 129);
    sent = out;
    if (p == deferred_reply) return ERR_IF;
    if (header[44] == 0xab && header[45] == 0xcd && !header[46] && !header[47]) {
        assert(!deferred_reply);
        deferred_reply = pbuf_clone(PBUF_LINK, PBUF_RAM, p);
        assert(deferred_reply);
    }
    return header[47] == 9 ? ERR_IF : ERR_OK;
}

static void test_return_trace(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_return_trace start = {.start = true}, end = {0};
    memcpy(start.host, host->addr, 16);
    memcpy(start.peer, peer->addr, 16);
    eth.output_ip6 = return_output;
    lab_auto_routes(lab_generation(), start.host, start.peer);
    lab_return_control(&start);
    assert(!start.ok);
    lab_enable();
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_return_control(&start);
    assert(!start.ok);
    lab_auto_routes(lab_generation(), start.host, start.peer);
    netif_ip6_addr_set(&ot, 1, peer);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_return_control(&start);
    assert(!start.ok && eth.output_ip6 == return_output);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);

    for (unsigned large = 0; large < 2; ++large) {
        unsigned payload = large ? 1232 : 8;
        lab_return_control(&start);
        assert(start.ok && eth.output_ip6 != return_output);
        lab_return_control(&start);
        assert(!start.ok);
        // Unrelated replies still pass through the wrapped Ethernet output.
        sent = NULL;
        inject_seq(&ot, 63, 0, "fd41:22::caff", host_text);
        assert(sent == &eth);
        sent = NULL;
        inject_seq(&ot, 63, 0, peer_text, "fd13:11::982");
        assert(sent == &eth);
        chained_reply(&ot, start.peer, start.host, 0xabcd, 0, payload, DROP_CLEAN);
        assert(sent == &eth && deferred_reply);
        // Model nd6_send_q after neighbor resolution, outside ip6_forward.
        // The retry fails, but the original local handoff succeeded once.
        sent = NULL;
        assert(eth.output_ip6(&eth, deferred_reply, host) == ERR_IF && sent == &eth);
        pbuf_free(deferred_reply);
        deferred_reply = NULL;
        chained_reply(&ot, start.peer, start.host, 0xabcd, 9, payload, DROP_CLEAN);
        assert(sent == &eth);
        lab_auto_routes(lab_generation(), NULL, NULL);
        chained_reply(&ot, start.peer, start.host, 0xabcd, 32, payload, DROP_CLEAN);
        assert(!sent);
        lab_auto_routes(lab_generation(), start.host, start.peer);
        clock_ms += 90000;
        chained_reply(&ot, start.peer, start.host, 0xabcd, 63, payload, DROP_CLEAN);
        assert(sent == &eth);
        lab_return_control(&end);
        assert(end.ok && !end.conflict && end.elapsed_us == 90000000);
        assert(end.identifier == 0xabcd && end.payload == payload);
        assert(end.accepted == ((UINT64_C(1) << 63) | 1) && end.failed == (1u << 9));
        assert(end.admitted == (end.accepted | end.failed));
        assert(end.seen == (end.admitted | (UINT64_C(1) << 32)));
        assert(eth.output_ip6 == return_output);
        lab_return_control(&end);
        assert(!end.ok);
    }

    // Withdrawal alone is observable, even if the pair never returns.
    lab_return_control(&start);
    assert(start.ok);
    lab_auto_routes(lab_generation(), NULL, NULL);
    chained_reply(&ot, start.peer, start.host, 5, 1, 8, DROP_CLEAN);
    lab_return_control(&end);
    assert(end.ok && !end.conflict && end.seen == 2 && !end.admitted && !end.accepted && !end.failed);
    lab_auto_routes(lab_generation(), start.host, start.peer);
    lab_return_control(&start);
    assert(start.ok);
    lab_return_control(&end);
    assert(end.ok && !end.conflict && !end.seen && !end.admitted && !end.accepted && !end.failed);

    static const struct { unsigned id, seq, payload; enum drop_fault fault; } bad[] = {
        {5, 1, 8, DROP_CLEAN}, {6, 2, 8, DROP_CLEAN}, {5, 2, 1232, DROP_CLEAN},
        {5, 64, 8, DROP_CLEAN}, {5, 2, 8, DROP_CORRUPT},
        {5, 2, 8, DROP_TRUNCATED}, {5, 2, 8, DROP_BAD_LENGTH},
    };
    for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
        lab_return_control(&start);
        assert(start.ok);
        chained_reply(&ot, start.peer, start.host, 5, 1, 8, DROP_CLEAN);
        chained_reply(&ot, start.peer, start.host, bad[i].id, bad[i].seq, bad[i].payload, bad[i].fault);
        // Tracing must not add a checksum filter to ordinary forwarding.
        assert(sent == (bad[i].fault == DROP_TRUNCATED || bad[i].fault == DROP_BAD_LENGTH ? NULL : &eth));
        lab_return_control(&end);
        assert(end.ok && end.conflict && eth.output_ip6 == return_output);
    }

    netif_ip6_addr_set(&eth, 1, host);
    for (unsigned fault = 0; fault < 7; ++fault) {
        lab_return_control(&start);
        assert(start.ok);
        switch (fault) {
        case 0: clock_ms += 90001; break;
        case 1: lab_disable(); lab_enable(); break;
        case 2: lab_invalidate(); break;
        case 3: lab_link_down(); break;
        case 4: {
            uint8_t replacement[16];
            memcpy(replacement, start.peer, 16);
            replacement[7] ^= 1;
            lab_auto_routes(lab_generation(), start.host, replacement);
            break;
        }
        case 5: case 6: {
            struct netif *n = fault == 5 ? &ot : &eth;
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
            break;
        }
        }
        lab_auto_routes(lab_generation(), start.host, start.peer);
        lab_return_control(&end);
        assert(end.ok && end.conflict && eth.output_ip6 == return_output);
    }
    lab_disable();
    eth.output_ip6 = capture;
    puts("PASS  active gateway reply trace separates Thread ingress, admission and Ethernet output results");
}

static struct lab_admit_trace admission_pair(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_admit_trace pair = {.start = true};
    memcpy(pair.host, host->addr, 16);
    memcpy(pair.peer[0], peer->addr, 16);
    memcpy(pair.peer[1], peer->addr, 16);
    pair.peer[1][15] ^= 1;
    return pair;
}

static void test_admit_trace(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_admit_trace start = admission_pair(host, peer), end = {0};
    const char *second = "fd41:22::caff";
    ip6_addr_t other;
    assert(ip6addr_aton(second, &other) && !memcmp(other.addr, start.peer[1], 16));
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_enable();
    lab_admit_control(&start);
    assert(!start.ok);
    lab_auto_routes(lab_generation(), start.host, start.peer[0]);
    struct lab_admit_trace bad = start;
    memcpy(bad.peer[1], bad.peer[0], 16);
    lab_admit_control(&bad);
    assert(!bad.ok);
    memcpy(bad.peer[1], bad.host, 16);
    lab_admit_control(&bad);
    assert(!bad.ok);
    netif_ip6_addr_set(&ot, 1, &other);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_admit_control(&start);
    assert(!start.ok);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);

    eth.output_ip6 = ot.output_ip6 = capture_fifo;
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 0, host_text, second);
    lab_admit_control(&start);
    assert(!start.ok && !fifo_count);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 1);
    reset_fifo_log();
    lab_admit_control(&start);
    assert(start.ok);
    lab_admit_control(&start);
    assert(!start.ok);
    // A rejected request, reverse path, and unrelated endpoints never pin either stream.
    inject_seq(&eth, 1, 1, host_text, peer_text);
    assert(!fifo_count);
    inject_seq(&ot, 64, 1, peer_text, host_text);
    inject_seq(&eth, 64, 1, "fd13:11::982", peer_text);
    inject_seq(&eth, 64, 1, host_text, "fd41:22::cafd");
    assert(fifo_count == 3 && fifo_log[0].out == &eth);
    reset_fifo_log();
    lab_hold_transit();
    inject_seq(&eth, 64, 2, host_text, second);
    lab_finish_hold(lab_hold_token(), 0);
    assert(!fifo_count);
    // Same sequence on different peers, independent identifiers and payload sizes.
    lab_hold_transit();
    inject_chained_echo(1280, 0, 43, 0xabcd, false);
    inject_seq(&eth, 64, 0, host_text, second);
    assert(!fifo_count);
    lab_finish_hold(lab_hold_token(), UINT64_MAX);
    assert(fifo_count == 2 && fifo_log[0].len == 1280 && fifo_log[1].len == 56);
    lab_auto_routes(lab_generation(), start.host, start.peer[0]);
    clock_ms += 90000;
    inject_chained_echo(1280, 63, 43, 0xabcd, false);
    inject_seq(&eth, 64, 32, host_text, second);
    assert(fifo_count == 4 && fifo_log[2].seq == 63 && fifo_log[3].seq == 32);
    lab_admit_control(&end);
    assert(end.ok && !end.conflict && end.elapsed_us == 90000000);
    assert(end.admitted[0] == (UINT64_C(1) | (UINT64_C(1) << 63)));
    assert(end.admitted[1] == (UINT64_C(1) | (UINT64_C(1) << 32)));
    assert(end.identifier[0] == 0xabcd && end.identifier[1] == 5);
    assert(end.payload[0] == 1232 && end.payload[1] == 8);
    lab_admit_control(&end);
    assert(!end.ok);

    eth.output_ip6 = ot.output_ip6 = capture;
    for (unsigned fault = 0; fault < 6; ++fault) {
        lab_admit_control(&start);
        assert(start.ok);
        if (fault != 4) inject(&eth, 64, &ot); // identifier 5, sequence 1, payload 8
        unsigned len = fault == 3 ? 1280 : fault == 4 ? 57 : 56;
        unsigned seq = fault == 0 ? 1 : fault == 1 ? 64 : 2;
        sent = NULL;
        if (len == 1280) ot.output_ip6 = capture_mtu;
        if (len == 57) {
            ot.output_ip6 = capture_fifo;
            reset_fifo_log();
        }
        inject_chained_echo(len, seq, 43, fault == 2 ? 6 : 5, fault == 5);
        // Observation must not change the normal forwarding decision.
        if (len == 57) assert(fifo_count == 1 && fifo_log[0].len == len);
        else assert(sent == &ot);
        ot.output_ip6 = capture;
        lab_admit_control(&end);
        assert(end.ok && end.conflict);
    }

    for (unsigned fault = 0; fault < 7; ++fault) {
        lab_admit_control(&start);
        assert(start.ok);
        switch (fault) {
        case 0: clock_ms += 90001; break;
        case 1: lab_disable(); lab_enable(); break;
        case 2: lab_invalidate(); break;
        case 3: lab_auto_routes(lab_generation(), NULL, NULL); break;
        case 4: {
            uint8_t replacement[16];
            memcpy(replacement, start.peer[0], 16);
            replacement[7] ^= 1;
            lab_auto_routes(lab_generation(), start.host, replacement);
            break;
        }
        case 5:
            netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
            netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
            break;
        case 6:
            lab_hold_transit();
            inject(&eth, 64, NULL);
            break;
        }
        lab_auto_routes(lab_generation(), start.host, start.peer[0]);
        lab_admit_control(&end);
        assert(end.ok && end.conflict && !end.admitted[0] && !end.admitted[1]);
        if (fault == 6) lab_finish_hold(lab_hold_token(), 0);
    }
    lab_disable();
    puts("PASS  two-peer admission trace counts only forwarded echoes across election holds");
}

static void test_report_trace(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_report_trace start = {.start = true}, end = {0};
    memcpy(start.host, host->addr, 16);
    memcpy(start.peer, peer->addr, 16);
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_enable();
    lab_report_control(&start);
    assert(!start.ok);
    lab_auto_routes(lab_generation(), start.host, start.peer);
    eth.output_ip6 = capture_service;
    ot.output_ip6 = capture_service;

    struct lab_matter pin = {.session = lab_generation(), .discovery = lab_discovery_epoch(),
                             .client_port = 49153};
    memcpy(pin.host, start.host, 16);
    memcpy(pin.peer, start.peer, 16);
    for (unsigned allowed = 0; allowed <= 1; ++allowed) {
        if (allowed) {
            lab_matter_control(&pin);
            assert(pin.accepted);
        }
        struct netif *expected = allowed ? &eth : NULL;
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, expected);
        lab_report_control(&start);
        assert(start.ok);
        lab_report_control(&start);
        assert(!start.ok);
        // An authorized reverse-direction command is not a report.
        inject_service(&eth, SERVICE_UDP, 49153, 5540, 64, allowed ? &ot : NULL);
        inject_service(&ot, SERVICE_TCP, 5540, 49153, 64, NULL);
        inject_service(&ot, SERVICE_UDP, 5541, 49153, 64, NULL);
        inject_service(&ot, SERVICE_UDP, 5540, 49152, 64, NULL);
        const char *saved_host = host_text, *saved_peer = peer_text;
        host_text = "fd13:11::982";
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, NULL);
        host_text = saved_host;
        peer_text = "fd41:22::caff";
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, NULL);
        peer_text = saved_peer;
        clock_ms += 13;
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, expected);
        clock_ms += 29986;
        lab_auto_routes(lab_generation(), start.host, start.peer);
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, expected);
        lab_report_control(&end);
        assert(end.ok && !end.conflict && end.seen == 2 && end.admitted == 2 * allowed);
        assert(end.first_us == 13000 && end.elapsed_us == 29999000);
        lab_report_control(&end);
        assert(!end.ok);
        inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, expected);
    }
    lab_service_off();

    lab_report_control(&start);
    assert(start.ok);
    clock_ms += 30000;
    lab_report_control(&end);
    assert(end.ok && !end.conflict && !end.seen && !end.admitted && end.elapsed_us == 30000000);

    for (unsigned fault = 0; fault < 7; ++fault) {
        lab_report_control(&start);
        assert(start.ok);
        switch (fault) {
        case 0:
            corrupt_udp_payload = true;
            inject_service(&ot, SERVICE_UDP, 5540, 49153, 64, NULL);
            corrupt_udp_payload = false;
            break;
        case 1: clock_ms += 30001; break;
        case 2: lab_disable(); lab_enable(); break;
        case 3: lab_invalidate(); break;
        case 4: {
            uint8_t other[16];
            memcpy(other, start.peer, sizeof(other));
            other[7] ^= 1;
            lab_auto_routes(lab_generation(), start.host, other);
            break;
        }
        case 5: inject_service(&ot, SERVICE_UDP, 5540, 49153, 1, NULL); break;
        case 6: lab_auto_routes(lab_generation(), NULL, NULL); break;
        }
        // Restoring the original routes must not hide the transition.
        lab_auto_routes(lab_generation(), start.host, start.peer);
        lab_report_control(&end);
        assert(end.ok && end.conflict && !end.seen && !end.admitted);
    }
    lab_disable();
    eth.output_ip6 = capture;
    ot.output_ip6 = capture;
    puts("PASS  report trace distinguishes Thread ingress from policy admission without changing transit");
}

static void test_pair_local_addresses(const ip6_addr_t *host, const ip6_addr_t *peer)
{
    struct lab_pair pair = {.session = lab_generation(), .discovery = lab_discovery_epoch()};
    memcpy(pair.host, host->addr, 16);
    memcpy(pair.peer, peer->addr, 16);
    const ip6_addr_t *endpoints[] = {host, peer};
    struct netif *interfaces[] = {&eth, &ot};
    ip6_addr_t other;
    assert(ip6addr_aton("fd13:11::982", &other));
    for (unsigned i = 0; i < 2; ++i) {
        struct netif *n = interfaces[i];
        lab_pair_control(&pair);
        assert(pair.accepted);
        netif_ip6_addr_set(n, 1, &other);
        netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
        netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
        assert(lab_pair_enabled());
        for (unsigned j = 0; j < 2; ++j) {
            for (unsigned replace = 0; replace < 2; ++replace) {
                lab_pair_control(&pair);
                assert(pair.accepted && lab_pair_enabled());
                netif_ip6_addr_set(n, 1, replace ? &other : endpoints[j]);
                netif_ip6_addr_set_state(n, 1, IP6_ADDR_TENTATIVE);
                assert(lab_pair_enabled());
                netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
                if (replace) {
                    assert(lab_pair_enabled()); // unrelated valid address
                    netif_ip6_addr_set(n, 1, endpoints[j]);
                }
                // No packet or grant check while the conflict is visible.
                netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
                assert(!lab_pair_enabled() && lab_auto_ready());
                inject_echo(&ot, 64, NULL, 128);
                inject_echo(&eth, 64, NULL, 129);
            }
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_PREFERRED);
            lab_pair_control(&pair);
            assert(!pair.accepted && !lab_pair_enabled());
            netif_ip6_addr_set_state(n, 1, IP6_ADDR_INVALID);
        }
    }
    puts("PASS  reverse echo rejects transient and existing local endpoints on either interface");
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
    test_peer_trace();
#ifdef LAB_MLD
    test_mld_ingress();
#endif
    ip6_addr_t peer_addr, host_addr;
    assert(ip6addr_aton(peer_text, &peer_addr));
    assert(ip6addr_aton(host_text, &host_addr));
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));

    // Let lwIP process multicast during startup, even before address slot 0 is set.
    struct netif starting = {0};
    uint8_t multicast[40] = {0x60, [24] = 0xff, [25] = 2, [39] = 1};
    struct pbuf *early = pbuf_alloc(PBUF_RAW, sizeof(multicast), PBUF_RAM);
    assert(early && pbuf_take(early, multicast, sizeof(multicast)) == ERR_OK);
    assert(!lwip_hook_ip6_input(early, &starting));
    pbuf_free(early);
    inject(&eth, 64, NULL);
    lab_enable();
    inject(&eth, 64, &ot);
    inject(&ot, 63, &eth);
    struct lab_report_trace manual = {.start = true};
    memcpy(manual.host, host_addr.addr, 16);
    memcpy(manual.peer, peer_addr.addr, 16);
    lab_report_control(&manual);
    assert(!manual.ok);
    struct lab_admit_trace manual_pair = admission_pair(&host_addr, &peer_addr);
    lab_admit_control(&manual_pair);
    assert(!manual_pair.ok);
    struct lab_return_trace manual_return = {.start = true};
    memcpy(manual_return.host, host_addr.addr, 16);
    memcpy(manual_return.peer, peer_addr.addr, 16);
    lab_return_control(&manual_return);
    assert(!manual_return.ok);
    inject(&eth, 1, NULL);
    lab_manual_conflict(1);
    assert(lab_enabled() && !lwip_hook_ip6_route(NULL, &peer_addr));
    assert(!lwip_hook_ip6_route(NULL, &host_addr));
    inject(&eth, 64, NULL);
    inject(&ot, 63, NULL);
    lab_manual_conflict(0);
    puts("PASS  manual address conflict blocks both echo directions before OT withdrawal");
    assert(lwip_hook_ip6_route(NULL, &peer_addr) == &ot);
    assert(lwip_hook_ip6_route(NULL, &host_addr) == &eth);
#ifdef LAB_USB_RECOVERY
    radio_ready = false;
    assert(!lab_enabled() && !lwip_hook_ip6_route(NULL, &host_addr));
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    inject(&eth, 64, NULL);
    inject(&ot, 64, NULL);
    radio_ready = true;
    inject(&eth, 64, &ot);
    inject(&ot, 63, &eth);
    puts("PASS  USB quarantine blocks both transit directions while netifs are up");
#endif
    netif_set_down(&ot);
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    inject(&eth, 64, NULL);
    netif_set_up(&ot);
    netif_set_link_down(&ot);
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    inject(&eth, 64, NULL);
    inject(&ot, 64, NULL);
    netif_set_link_up(&ot);
    netif_set_link_down(&eth);
    assert(!lwip_hook_ip6_route(NULL, &host_addr));
    inject(&eth, 64, NULL);
    inject(&ot, 64, NULL);
    netif_set_link_up(&eth);

    // A router-owned Thread address must never masquerade as a peer.
    ip6_addr_t own;
    assert(ip6addr_aton(peer_text, &own));
    netif_ip6_addr_set(&ot, 1, &own);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    inject(&eth, 64, NULL);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    inject(&eth, 64, &ot);
    round_trip(false);
    inject_echo(&ot, 64, NULL, 128);
    inject_echo(&eth, 64, NULL, 129);
    lab_reverse_arm(lab_generation());
    round_trip(true);
    inject_echo(&ot, 1, NULL, 128);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    inject_echo(&ot, 64, NULL, 128); // spoofed router source
    inject_echo(&eth, 64, NULL, 129); // router-owned target
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    lab_reverse_off();
    inject_echo(&eth, 64, NULL, 129);
    test_service_errors();
    test_unreachable();
    test_service_reports();
    test_service();
    lab_reverse_arm(lab_generation());
    lab_disable();
    assert(!lab_reverse_enabled());
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    inject(&eth, 64, NULL);
    test_nd();
    test_dispatch();
    test_dad_router_flag(false);
    test_onlink();
    lab_begin_auto();
    lab_auto_routes(lab_generation(), NULL, NULL);
    lab_enable();
    inject(&eth, 64, NULL);
    host_text = "fd13:11::981";
    peer_text = "fd41:22::cafe";
    assert(ip6addr_aton(host_text, &host_addr));
    assert(ip6addr_aton(peer_text, &peer_addr));
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    test_dad_router_flag(true);
    round_trip(false);
    test_mtu();
    // Pair-only operation must install its own address watcher before any Matter grant.
    test_pair_local_addresses(&host_addr, &peer_addr);
    test_auto_matter(&host_addr, &peer_addr);
    lab_stats(); // baseline for the offline election counter parser
    struct lab_pair pair = { .session = lab_generation(), .discovery = lab_discovery_epoch() };
    memcpy(pair.host, host_addr.addr, 16);
    memcpy(pair.peer, peer_addr.addr, 16);
    inject_echo(&ot, 64, NULL, 128);
    lab_pair_control(&pair);
    assert(pair.accepted && lab_pair_enabled() && !lab_reverse_enabled());
    round_trip(true);
    const char *host_saved = host_text, *peer_saved = peer_text;
    host_text = "fd13:11::982";
    inject_echo(&ot, 64, NULL, 128);
    inject_echo(&eth, 64, NULL, 129);
    round_trip(false);
    host_text = host_saved;
    peer_text = "fd41:22::caff";
    inject_echo(&ot, 64, NULL, 128);
    inject_echo(&eth, 64, NULL, 129);
    peer_text = peer_saved;
    lab_reverse_off();
    inject_echo(&ot, 64, NULL, 128);
    netif_ip6_addr_set(&ot, 1, &peer_addr);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_PREFERRED);
    lab_pair_control(&pair);
    assert(!pair.accepted);
    netif_ip6_addr_set_state(&ot, 1, IP6_ADDR_INVALID);
    lab_pair_control(&pair);
    assert(pair.accepted);
    lab_auto_routes(pair.session, pair.host, pair.peer);
    assert(pair.discovery == lab_discovery_epoch() && lab_pair_enabled());
    lab_pair_control(&pair);
    assert(pair.accepted);
    ip6_addr_t replacement;
    assert(ip6addr_aton("fd42:23::cafe", &replacement));
    for (unsigned i = 0; i < 4; i++) {
        // Delay the callback across a withdrawal or a temporary change of either /64.
        switch (i) {
        case 0: lab_auto_routes(pair.session, NULL, NULL); break;
        case 1: lab_auto_routes(pair.session, (const uint8_t *)replacement.addr, pair.peer); break;
        case 2: lab_auto_routes(pair.session, pair.host, (const uint8_t *)replacement.addr); break;
        case 3:
            lab_auto_routes(pair.session, NULL, NULL);
            assert(!lab_auto_ready());
            pair.discovery = lab_discovery_epoch(); // request issued during withdrawal
            break;
        }
        lab_auto_routes(pair.session, pair.host, pair.peer);
        assert(pair.session == lab_generation() && lab_auto_ready());
        assert(!lab_pair_enabled());
        lab_pair_control(&pair);
        assert(!pair.accepted && !lab_pair_enabled() && pair.discovery != lab_discovery_epoch());
        inject_echo(&ot, 64, NULL, 128);
        inject_echo(&eth, 64, NULL, 129);
        pair.discovery = lab_discovery_epoch();
        lab_pair_control(&pair);
        assert(pair.accepted && lab_pair_enabled());
        round_trip(true);
    }
    puts("PASS  queued reverse echo grant survives unchanged routes only");
    pair.host[0] ^= 1;
    lab_pair_control(&pair);
    assert(!pair.accepted && !lab_pair_enabled());
    pair.host[0] ^= 1;
    puts("PASS  automatic reverse echo pins both endpoints and clears on withdrawal or bad regrant");
    test_promotion_fifo();
    unsigned stale = lab_generation();
    pair.session = stale;
    pair.discovery = lab_discovery_epoch();
    lab_pair_control(&pair);
    assert(pair.accepted);
    netif_set_link_down(&eth);
    lab_invalidate();
    assert(!lab_pair_enabled());
    inject(&ot, 64, NULL);
    netif_set_link_up(&eth);
    // A delayed worker snapshot must not restore pre-disconnect routes.
    lab_auto_routes(stale, (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    // Carrier alone must not reactivate the previous forwarding policy.
    inject(&eth, 64, NULL);
    inject(&ot, 64, NULL);
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    round_trip(false);
    pair.discovery = lab_discovery_epoch();
    lab_pair_control(&pair);
    assert(!pair.accepted); // grant from the old generation
    pair.session = lab_generation();
    lab_pair_control(&pair);
    assert(pair.accepted);
    lab_auto_routes(lab_generation(), (const uint8_t *)host_addr.addr, (const uint8_t *)replacement.addr);
    assert(!lab_pair_enabled());
    lab_auto_routes(stale, (const uint8_t *)host_addr.addr, (const uint8_t *)peer_addr.addr);
    assert(!lwip_hook_ip6_route(NULL, &peer_addr));
    assert(lwip_hook_ip6_route(NULL, &replacement) == &ot);
    puts("PASS  Ethernet reconnect waits for fresh policy before resuming transit");
    lab_auto_routes(lab_generation(), NULL, NULL);
    inject(&eth, 64, NULL);
    lab_disable();
    lab_stats();
    test_drop_trace(&host_addr, &peer_addr);
    test_report_trace(&host_addr, &peer_addr);
    test_admit_trace(&host_addr, &peer_addr);
    test_return_trace(&host_addr, &peer_addr);
    puts("PASS  both links gate transit and router-owned targets are rejected");
    puts("PASS  lwIP forwards request and reply, decrements hop limit once, gates link loss");
}
