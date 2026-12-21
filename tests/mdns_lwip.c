// Drive the lwIP mDNS backend and the real lab mDNS binding over the pinned
// lwIP core. OpenThread mDNS, the SRP ownership check, the link epoch and
// the TCP/IP mailbox are fakes, so every thread hop runs by hand.
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openthread/ip6.h>
#include <openthread/mdns.h>
#include <openthread/message.h>
#include <openthread/platform/mdns_socket.h>
#include "lwip/init.h"
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/mld6.h"
#include "lwip/netif.h"
#include "lwip/tcpip.h"
#include "lwip/udp.h"
#include "mdns_lwip.h"
#include "policy.h"
#include "srp.h"
#include "srp_mdns.h"

static otInstance *ot = (otInstance *)&ot;

// Fake TCP/IP mailbox.
static struct { tcpip_callback_fn fn; void *ctx; } mailbox[64];
static unsigned mailbox_count;
static bool mailbox_full;
err_t tcpip_try_callback(tcpip_callback_fn fn, void *ctx)
{
    if (mailbox_full || mailbox_count == 64) return ERR_MEM;
    mailbox[mailbox_count].fn = fn;
    mailbox[mailbox_count++].ctx = ctx;
    return ERR_OK;
}
static void run_tcpip(void)
{
    for (unsigned i = 0; i < mailbox_count; i++) mailbox[i].fn(mailbox[i].ctx);
    mailbox_count = 0;
}

// Fake policy and SRP adapter.
static unsigned epoch = 7;
static bool srp_owned = true;
unsigned lab_link_epoch(void) { return epoch; }
bool lab_srp_owned(otInstance *i) { return srp_owned; }
u32_t lwip_port_rand(void) { return 4; }

// Fake message pool.
struct otMessage { uint16_t len; uint8_t data[2048]; };
static int live;
static otMessage *new_message(const void *data, uint16_t len)
{
    otMessage *m = calloc(1, sizeof(*m));
    assert(m && len <= sizeof(m->data));
    if (len) memcpy(m->data, data, len);
    m->len = len;
    live++;
    return m;
}
otMessage *otIp6NewMessage(otInstance *i, const otMessageSettings *s) { return new_message(NULL, 0); }
otError otMessageAppend(otMessage *m, const void *buf, uint16_t len)
{
    assert(m->len + (size_t)len <= sizeof(m->data));
    memcpy(m->data + m->len, buf, len);
    m->len += len;
    return OT_ERROR_NONE;
}
uint16_t otMessageGetLength(const otMessage *m) { return m->len; }
uint16_t otMessageRead(const otMessage *m, uint16_t offset, void *buf, uint16_t len)
{
    assert(offset == 0 && len <= m->len);
    memcpy(buf, m->data, len);
    return len;
}
void otMessageFree(otMessage *m) { live--; free(m); }

// Fake upstream mDNS core.
static bool enabled, automatic;
bool otMdnsIsEnabled(otInstance *i) { return enabled; }
bool otMdnsGetAutoEnableMode(otInstance *i) { return automatic; }
otError otMdnsSetEnabled(otInstance *i, bool on, uint32_t ifindex)
{
    if (on == enabled) return OT_ERROR_NONE;
    enabled = on;
    return otPlatMdnsSetListeningEnabled(i, on, ifindex);
}
static unsigned received, removed_all, added;
static bool last_unicast;
static otPlatMdnsAddressInfo last_from;
static uint16_t last_len;
static uint8_t last_added[16];
void otPlatMdnsHandleReceive(otInstance *i, otMessage *m, bool unicast, const otPlatMdnsAddressInfo *from)
{
    assert(m->len >= LAB_MDNS_MIN_MESSAGE && m->data[0] == 0xa5 && m->data[m->len - 1] == 0x5a);
    received++;
    last_unicast = unicast;
    last_from = *from;
    last_len = m->len;
    otMessageFree(m);
}
void otPlatMdnsHandleHostAddressRemoveAll(otInstance *i, uint32_t ifindex)
{
    removed_all++;
    added = 0;
}
void otPlatMdnsHandleHostAddressEvent(otInstance *i, const otIp6Address *a, bool add, uint32_t ifindex)
{
    assert(add);
    memcpy(last_added, a->mFields.m8, 16);
    added++;
}

// Two lwIP interfaces. Only `lan` may carry mDNS.
static struct netif lan, other;
static const uint8_t lan_ll[16] = {0xfe, 0x80, [15] = 1};
static const uint8_t lan_global[16] = {0x20, 0x01, 0x0d, 0xb8, [15] = 1};
static const uint8_t other_ll[16] = {0xfe, 0x80, [15] = 9};
static const uint8_t peer[16] = {0xfe, 0x80, [15] = 0x99};
static const uint8_t global_peer[16] = {0x20, 0x01, 0x0d, 0xb8, [15] = 0x99};
static const uint8_t group[16] = {0xff, 0x02, [15] = 0xfb};
static const uint8_t all_nodes[16] = {0xff, 0x02, [15] = 1};

static unsigned udp_out;
static struct netif *out_netif;
static uint8_t out_hop, out_src[16], out_dst[16], out_first, out_last;
static uint16_t out_sport, out_dport, out_len;
static err_t capture(struct netif *n, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t b[1500];
    assert(p->tot_len <= sizeof(b) && pbuf_copy_partial(p, b, p->tot_len, 0) == p->tot_len);
    if (b[6] != 17) return ERR_OK; // MLD reports and other ICMPv6
    udp_out++;
    out_netif = n;
    out_hop = b[7];
    memcpy(out_src, b + 8, 16);
    memcpy(out_dst, b + 24, 16);
    out_sport = (uint16_t)(b[40] << 8 | b[41]);
    out_dport = (uint16_t)(b[42] << 8 | b[43]);
    out_len = (uint16_t)(p->tot_len - 48);
    out_first = b[48];
    out_last = b[p->tot_len - 1];
    return ERR_OK;
}
static err_t setup(struct netif *n)
{
    n->name[0] = 'e';
    n->name[1] = 'n';
    n->mtu = n->mtu6 = 1500;
    n->flags |= NETIF_FLAG_MLD6;
    n->output_ip6 = capture;
    return ERR_OK;
}
static void set_address(struct netif *n, int slot, const uint8_t a[16], u8_t state)
{
    ip6_addr_t ip;
    memset(&ip, 0, sizeof(ip));
    memcpy(ip.addr, a, 16);
    ip6_addr_assign_zone(&ip, IP6_UNICAST, n);
    netif_ip6_addr_set(n, slot, &ip);
    netif_ip6_addr_set_state(n, slot, state);
}

static void inject_hop(struct netif *in, const uint8_t src[16], const uint8_t dst[16], uint16_t sport,
                       uint16_t dport, uint16_t len, uint8_t hop)
{
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)(48 + len), PBUF_RAM);
    assert(p && p->len == p->tot_len);
    uint8_t *b = p->payload;
    memset(b, 0, p->len);
    b[0] = 0x60;
    b[4] = (uint8_t)((8 + len) >> 8);
    b[5] = (uint8_t)(8 + len);
    b[6] = 17;
    b[7] = hop;
    memcpy(b + 8, src, 16);
    memcpy(b + 24, dst, 16);
    b[40] = (uint8_t)(sport >> 8);
    b[41] = (uint8_t)sport;
    b[42] = (uint8_t)(dport >> 8);
    b[43] = (uint8_t)dport;
    b[44] = b[4];
    b[45] = b[5];
    if (len) {
        b[48] = 0xa5;
        b[48 + len - 1] = 0x5a;
    }
    ip6_addr_t s, d;
    memset(&s, 0, sizeof(s));
    memset(&d, 0, sizeof(d));
    memcpy(s.addr, src, 16);
    memcpy(d.addr, dst, 16);
    assert(!pbuf_remove_header(p, 40));
    u16_t sum = ip6_chksum_pseudo(p, IP6_NEXTH_UDP, p->tot_len, &s, &d);
    assert(!pbuf_add_header(p, 40));
    memcpy(b + 46, &sum, 2);
    ip6_input(p, in);
}

static void inject(struct netif *in, const uint8_t src[16], const uint8_t dst[16], uint16_t sport,
                   uint16_t dport, uint16_t len)
{
    inject_hop(in, src, dst, sport, dport, len, 255);
}

static uint8_t payload[2048];
static otMessage *dns(uint16_t len)
{
    memset(payload, 0, sizeof(payload));
    payload[0] = 0xa5;
    payload[len - 1] = 0x5a;
    return new_message(payload, len);
}

static bool member(void)
{
    ip6_addr_t g;
    memset(&g, 0, sizeof(g));
    memcpy(g.addr, group, 16);
    ip6_addr_assign_zone(&g, IP6_MULTICAST, &lan);
    return mld6_lookfor_group(&lan, &g) != NULL;
}
static bool socket_open(void) { return udp_pcbs != NULL; }
static void settle(void)
{
    // Enough polls for a pending socket change and one address refresh.
    for (int i = 0; i < 12; i++) {
        lab_mdns_lwip_poll(ot);
        run_tcpip();
    }
    lab_mdns_lwip_poll(ot);
}
static unsigned idx(void) { return netif_get_index(&lan); }
static void start(void)
{
    assert(lab_mdns_lwip_bind(&lan, idx()));
    assert(lab_srp_mdns_start(ot));
    run_tcpip();
}

static void test_closed(void)
{
    // Polling an unbound backend posts nothing and opens nothing.
    lab_mdns_lwip_poll(ot);
    lab_mdns_lwip_poll(NULL);
    assert(!mailbox_count && !socket_open() && !member());
    assert(!lab_srp_mdns_start(ot) && !enabled);
    assert(lab_mdns_lwip_bind(NULL, 0));
    assert(!lab_mdns_lwip_bind(&lan, 256));
    assert(lab_mdns_lwip_bind(&lan, 0)); // index 0 disarms
    assert(!lab_srp_mdns_start(ot));
    // Binding alone opens nothing either.
    assert(lab_mdns_lwip_bind(&lan, idx()));
    settle();
    assert(!mailbox_count && !socket_open() && !member() && !udp_out && !enabled);
    struct lab_mdns_lwip_stats s = lab_mdns_lwip_stats();
    assert(!s.opened && !s.open_failed && !s.tx && !s.rx && !s.stops);
    lab_mdns_lwip_status();
    puts("PASS  lwIP mDNS backend stays closed until bound and started");
}

static void test_traffic(void)
{
    assert(lab_srp_mdns_start(ot) && enabled);
    // The socket appears on the TCP/IP thread, not under the OT lock.
    assert(!socket_open() && mailbox_count == 1);
    run_tcpip();
    assert(socket_open() && member());
    assert(udp_pcbs->local_port == LAB_MDNS_PORT && udp_pcbs->netif_idx == idx() && !udp_pcbs->next);
    assert(lab_mdns_lwip_bind(&lan, idx())); // repeated start
    assert(!lab_mdns_lwip_bind(&other, netif_get_index(&other)) && !lab_mdns_lwip_bind(NULL, 0));

    // Addresses reach OpenThread once, then only when they change.
    assert(!removed_all);
    settle();
    assert(removed_all == 1 && added == 1 && !memcmp(last_added, lan_ll, 16));
    settle();
    assert(removed_all == 1);
    set_address(&lan, 1, lan_global, IP6_ADDR_PREFERRED);
    set_address(&lan, 2, other_ll, IP6_ADDR_TENTATIVE); // not valid yet
    settle();
    assert(removed_all == 2 && added == 2 && !memcmp(last_added, lan_global, 16));

    // Multicast: hop limit 255 from port 5353 and a copy back to OpenThread.
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    otPlatMdnsSendMulticast(ot, dns(300), idx());
    assert(!udp_out); // queued, never sent under the OT lock
    run_tcpip();
    assert(udp_out == 1 && out_netif == &lan && out_hop == 255 && out_len == 300);
    assert(!memcmp(out_dst, group, 16) && !memcmp(out_src, lan_ll, 16));
    assert(out_sport == LAB_MDNS_PORT && out_dport == LAB_MDNS_PORT && out_first == 0xa5 && out_last == 0x5a);
    netif_poll(&lan);
    assert(!received); // the TCP/IP thread only queues
    assert(lab_mdns_lwip_stats().rx == before.rx + 1 &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped);
    lab_mdns_lwip_poll(ot);
    assert(received == 1 && !last_unicast && last_len == 300 && last_from.mPort == LAB_MDNS_PORT);
    assert(last_from.mInfraIfIndex == idx() && !memcmp(last_from.mAddress.mFields.m8, lan_ll, 16));

    // Unicast reply keeps hop limit 255 and is not looped back.
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    otPlatMdnsSendUnicast(ot, dns(LAB_MDNS_MAX_MESSAGE), &to);
    run_tcpip();
    netif_poll(&lan);
    lab_mdns_lwip_poll(ot);
    assert(udp_out == 2 && out_hop == 255 && out_dport == 4000 && out_sport == LAB_MDNS_PORT);
    assert(out_len == LAB_MDNS_MAX_MESSAGE && !memcmp(out_dst, peer, 16) && received == 1);

    // Self-unicast loopback preserves hop limit 255 and passes the receive rule.
    before = lab_mdns_lwip_stats();
    otPlatMdnsAddressInfo self = {.mPort = LAB_MDNS_PORT, .mInfraIfIndex = idx()};
    memcpy(self.mAddress.mFields.m8, lan_ll, 16);
    otPlatMdnsSendUnicast(ot, dns(120), &self);
    run_tcpip();
    netif_poll(&lan);
    lab_mdns_lwip_poll(ot);
    assert(udp_out == 2 && lab_mdns_lwip_stats().tx == before.tx + 1);
    assert(lab_mdns_lwip_stats().rx == before.rx + 1 &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped);
    assert(received == 2 && last_unicast && last_len == 120 && last_from.mPort == LAB_MDNS_PORT);
    assert(!memcmp(last_from.mAddress.mFields.m8, lan_ll, 16));

    // Receive: group and unicast from a link-local peer with hop limit 255.
    before = lab_mdns_lwip_stats();
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 255);
    lab_mdns_lwip_poll(ot);
    assert(received == 3 && !last_unicast && last_from.mPort == LAB_MDNS_PORT && last_len == 100);
    assert(!memcmp(last_from.mAddress.mFields.m8, peer, 16));
    inject_hop(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, LAB_MDNS_MAX_MESSAGE, 255);
    lab_mdns_lwip_poll(ot);
    assert(received == 4 && last_unicast && last_from.mPort == 4000 && last_len == LAB_MDNS_MAX_MESSAGE);
    assert(!memcmp(last_from.mAddress.mFields.m8, peer, 16));
    assert(lab_mdns_lwip_stats().rx == before.rx + 2 &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped);

    // Refused on the TCP/IP thread: hop limit != 255 (multicast and unicast),
    // another group, bad sizes. All dropped before the ring or binding.
    before = lab_mdns_lwip_stats();
    uint32_t binding_dropped = lab_srp_mdns_stats().rx_dropped;
    for (unsigned hop = 0; hop < 255; hop++) {
        inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, hop);
        inject_hop(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100, hop);
        assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 2 * (hop + 1));
    }
    before = lab_mdns_lwip_stats();
    inject(&lan, peer, all_nodes, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, LAB_MDNS_MIN_MESSAGE - 1);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, LAB_MDNS_MAX_MESSAGE + 1);
    struct lab_mdns_lwip_stats after = lab_mdns_lwip_stats();
    assert(after.rx == before.rx && after.rx_dropped == before.rx_dropped + 3);
    lab_mdns_lwip_poll(ot);
    assert(received == 4 && lab_srp_mdns_stats().rx_dropped == binding_dropped);
    // Hop-limit drops must not fence the session: valid 255 still passes.
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 255);
    inject_hop(&lan, peer, lan_ll, 4001, LAB_MDNS_PORT, 100, 255);
    lab_mdns_lwip_poll(ot);
    assert(received == 6 && last_unicast && last_from.mPort == 4001);
    after = lab_mdns_lwip_stats();
    assert(after.rx == before.rx + 2 && after.rx_dropped == before.rx_dropped + 3);
    puts("PASS  lwIP mDNS accepts only hop limit 255 for unicast and multicast");
    // Never seen by the socket: other interface, other port.
    inject(&other, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    inject(&lan, peer, group, LAB_MDNS_PORT, 5354, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == after.rx_dropped && lab_mdns_lwip_stats().rx == after.rx);
    // Refused by the binding under the OT lock: off-link source.
    binding_dropped = lab_srp_mdns_stats().rx_dropped;
    inject(&lan, global_peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    lab_mdns_lwip_poll(ot);
    assert(received == 6 && lab_srp_mdns_stats().rx_dropped == binding_dropped + 1);

    // A burst is bounded by the ring. The rest is dropped, not blocked on.
    before = lab_mdns_lwip_stats();
    for (int i = 0; i < 20; i++) inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64);
    after = lab_mdns_lwip_stats();
    assert(after.rx == before.rx + 16 && after.rx_dropped == before.rx_dropped + 4);
    lab_mdns_lwip_poll(ot);
    assert(received == 22);

    // So is a burst of transmissions waiting for the TCP/IP thread.
    uint32_t tx_dropped = lab_srp_mdns_stats().tx_dropped;
    for (int i = 0; i < 9; i++) otPlatMdnsSendMulticast(ot, dns(64), idx());
    assert(lab_srp_mdns_stats().tx_dropped == tx_dropped + 1);
    run_tcpip();
    assert(udp_out == 10);
    for (int i = 0; i < 2; i++) { // drain the looped copies
        netif_poll_all();
        lab_mdns_lwip_poll(ot);
    }
    assert(received == 30 && !live);
    puts("PASS  lwIP mDNS backend sends hop limit 255 and hears its own multicast");
}

static void test_loss(void)
{
    // Link loss with frames queued in both directions.
    unsigned sent = udp_out, got = received, removed = removed_all;
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    epoch++;
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    // New input is refused before the poll has noticed anything.
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    // So is output, by the backend itself.
    uint32_t binding_tx = lab_srp_mdns_stats().tx_dropped;
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(lab_srp_mdns_stats().tx_dropped == binding_tx + 1);
    run_tcpip(); // the datagram queued before the loss
    assert(udp_out == sent && lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 2);
    lab_mdns_lwip_poll(ot);
    struct lab_mdns_lwip_stats after = lab_mdns_lwip_stats();
    assert(!enabled && received == got && after.stale == before.stale + 2 && after.stops == before.stops + 1);
    assert(removed_all == removed + 1 && !added); // addresses withdrawn before the stop
    assert(socket_open()); // until the TCP/IP thread runs
    run_tcpip();
    assert(!socket_open() && !member());
    // No restart without an explicit start, even on the same epoch.
    settle();
    assert(!enabled && !socket_open() && !mailbox_count && lab_mdns_lwip_stats().stops == after.stops);
    lab_srp_mdns_status(ot);

    // Explicit restart on the new epoch reports addresses again.
    start();
    removed = removed_all;
    settle();
    assert(socket_open() && member() && removed_all == removed + 1 && added == 2);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    run_tcpip();
    netif_poll(&lan);
    lab_mdns_lwip_poll(ot);
    assert(udp_out == sent + 1 && received == got + 1);

    // Lab SRP ownership lost behind the binding's back.
    srp_owned = false;
    lab_mdns_lwip_poll(ot);
    run_tcpip();
    assert(!enabled && !socket_open() && !member());
    assert(!lab_srp_mdns_start(ot)); // the binding refuses without SRP
    srp_owned = true;

    // TX can close the backend before the worker sees ownership loss.
    // Returning SRP ownership must not leave the stale core active, and
    // frames arriving during deferred teardown (valid 255 or 254) are dropped.
    start();
    settle();
    unsigned got_before_fence = received;
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 255); // queued before fence
    srp_owned = false;
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(enabled && socket_open()); // disabling the core inside TX is unsafe; PCB awaits TCP/IP thread
    assert(!lab_mdns_lwip_bind(NULL, 0)); // fenced session still awaits finish_stop
    before = lab_mdns_lwip_stats();
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 255);
    inject_hop(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100, 254);
    assert(lab_mdns_lwip_stats().rx == before.rx &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 2);
    srp_owned = true;
    lab_mdns_lwip_poll(ot);
    assert(!enabled && received == got_before_fence &&
           lab_mdns_lwip_stats().stale == before.stale + 1);
    run_tcpip();
    assert(!socket_open() && !member());

    // Status check fencing SRP loss also blocks subsequent 255 input and
    // finishes teardown on the next poll even if SRP returns first.
    start();
    settle();
    inject_hop(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100, 255); // queued before fence
    srp_owned = false;
    lab_srp_mdns_status(ot);
    assert(enabled && socket_open());
    before = lab_mdns_lwip_stats();
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 255);
    assert(lab_mdns_lwip_stats().rx == before.rx &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    srp_owned = true;
    lab_mdns_lwip_poll(ot);
    assert(!enabled && received == got_before_fence &&
           lab_mdns_lwip_stats().stale == before.stale + 1);
    run_tcpip();
    assert(!socket_open() && !member());

    // mDNS taken over while listening: the binding refuses to stop what it
    // no longer owns. The backend closes its own side regardless.
    start();
    settle();
    automatic = true;
    srp_owned = false;
    lab_mdns_lwip_poll(ot);
    assert(enabled); // not ours to disable
    run_tcpip();
    assert(!socket_open() && !member());
    before = lab_mdns_lwip_stats();
    binding_tx = lab_srp_mdns_stats().tx_dropped;
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    settle();
    assert(lab_srp_mdns_stats().tx_dropped == binding_tx + 1 && udp_out == sent + 1 && received == got + 1);
    assert(lab_mdns_lwip_stats().stops == before.stops && !mailbox_count);
    // Whoever enabled it disables it. Then the lab can start again.
    automatic = false;
    srp_owned = true;
    assert(otMdnsSetEnabled(ot, false, idx()) == OT_ERROR_NONE);
    run_tcpip();
    assert(!socket_open() && !live);
    puts("PASS  lwIP mDNS backend refuses stale frames and stops on link or SRP loss");
}

static void test_failures(void)
{
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    // Link down at start: the open fails on the TCP/IP thread and the
    // next poll stops mDNS.
    netif_set_link_down(&lan);
    assert(lab_srp_mdns_start(ot) && enabled);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    run_tcpip();
    assert(!socket_open() && !member());
    lab_mdns_lwip_poll(ot);
    run_tcpip();
    struct lab_mdns_lwip_stats after = lab_mdns_lwip_stats();
    assert(!enabled && after.open_failed == before.open_failed + 1 && after.stops == before.stops + 1);
    assert(after.tx == before.tx && after.opened == before.opened);
    netif_set_link_up(&lan);

    // Tentative link-local address, port already taken, stale interface index.
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_TENTATIVE);
    assert(lab_srp_mdns_start(ot));
    settle();
    assert(!enabled && !socket_open());
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_PREFERRED);
    struct udp_pcb *squatter = udp_new_ip_type(IPADDR_TYPE_V6);
    assert(squatter && udp_bind(squatter, IP6_ADDR_ANY, LAB_MDNS_PORT) == ERR_OK);
    assert(lab_srp_mdns_start(ot));
    settle();
    assert(!enabled && udp_pcbs == squatter && !squatter->next && !member());
    udp_remove(squatter);
    assert(lab_mdns_lwip_bind(NULL, 0) && lab_mdns_lwip_bind(&lan, idx() + 1u));
    assert(otMdnsSetEnabled(ot, true, idx() + 1u) == OT_ERROR_FAILED); // not a lab start
    enabled = false;
    assert(lab_srp_mdns_start(ot));
    settle();
    assert(!enabled && !socket_open());
    assert(lab_mdns_lwip_stats().open_failed == before.open_failed + 4);
    assert(lab_mdns_lwip_bind(NULL, 0) && lab_mdns_lwip_bind(&lan, idx()));

    // Full mailbox on open: nothing waits, the poll retries.
    mailbox_full = true;
    assert(lab_srp_mdns_start(ot));
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    lab_mdns_lwip_poll(ot);
    assert(!mailbox_count && !socket_open() && enabled);
    mailbox_full = false;
    lab_mdns_lwip_poll(ot);
    assert(mailbox_count == 1);
    settle();
    assert(socket_open() && member() && enabled && added == 2);

    // Full mailbox on close: the socket outlives the stop for a moment but
    // accepts nothing, and the poll removes it.
    before = lab_mdns_lwip_stats();
    mailbox_full = true;
    lab_srp_mdns_stop(ot);
    assert(!enabled && socket_open());
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    mailbox_full = false;
    settle();
    assert(!socket_open() && !member() && !mailbox_count && !live);
    assert(lab_mdns_lwip_stats().stops == before.stops);
    lab_mdns_lwip_status();
    puts("PASS  lwIP mDNS backend survives a full TCP/IP mailbox and failed opens");
}

static void test_silent_loss(void)
{
    // Missed driver event: lwIP reports carrier loss without an epoch change.
    unsigned initial_epoch = epoch;
    start();
    settle();
    assert(enabled && socket_open() && member());
    netif_set_link_down(&lan);
    settle();
    assert(!enabled && !socket_open() && !member() && epoch == initial_epoch);
    netif_set_link_up(&lan);
    settle();
    assert(!enabled && !socket_open());

    // A brief loss observed by a queued send must fence the entire session,
    // even if the address recovers before the OT worker runs again.
    start();
    settle();
    unsigned sent = udp_out, got = received;
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_TENTATIVE);
    run_tcpip();
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_PREFERRED);
    settle();
    assert(!enabled && !socket_open() && !member() && udp_out == sent && received == got);
    // A brief loss observed by a hop-limit-254 packet on RX still fences the
    // session because socket_usable() runs before the hop-limit check.
    start();
    settle();
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    netif_set_link_down(&lan);
    inject_hop(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100, 254);
    assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    netif_set_link_up(&lan);
    settle();
    assert(!enabled && !socket_open() && !member() && !live && epoch == initial_epoch);
    puts("PASS  lwIP mDNS stops on silent link and address loss");
}

int main(void)
{
    lwip_init();
    assert(netif_add_noaddr(&lan, NULL, setup, ip6_input) == &lan);
    assert(netif_add_noaddr(&other, NULL, setup, ip6_input) == &other);
    netif_set_up(&lan);
    netif_set_link_up(&lan);
    netif_set_up(&other);
    netif_set_link_up(&other);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    set_address(&other, 0, other_ll, IP6_ADDR_PREFERRED);
    test_closed();
    test_traffic();
    test_loss();
    test_failures();
    test_silent_loss();
    return 0;
}
