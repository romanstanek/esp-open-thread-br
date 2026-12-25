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
#include "lwip/ethip6.h"
#include "lwip/init.h"
#include "lwip/inet_chksum.h"
#include "lwip/ip6.h"
#include "lwip/mld6.h"
#include "lwip/netif.h"
#include "lwip/nd6.h"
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
static unsigned epoch = 7, discovery = 3;
static bool srp_owned = true;
unsigned lab_link_epoch(void) { return epoch; }
unsigned lab_discovery_epoch(void) { return discovery; }
bool lab_srp_owned(otInstance *i) { return srp_owned; }
static uint32_t clock_ms, advance_after_read;
static bool poll_before_commit, expire_during_poll;
uint32_t sys_now(void)
{
    if (poll_before_commit && udp_pcbs && udp_pcbs->recv) {
        // Simulate the OT worker running during the final setup time check.
        poll_before_commit = false;
        advance_after_read = expire_during_poll;
        lab_mdns_lwip_poll(ot);
    }
    uint32_t value = clock_ms;
    clock_ms += advance_after_read;
    advance_after_read = 0;
    return value;
}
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
static bool disconnect_on_append;
otError otMessageAppend(otMessage *m, const void *buf, uint16_t len)
{
    assert(m->len + (size_t)len <= sizeof(m->data));
    memcpy(m->data + m->len, buf, len);
    m->len += len;
    if (disconnect_on_append) {
        disconnect_on_append = false;
        epoch++;
    }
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
static unsigned received, removed_all, added, last_rx_removed_all;
static bool last_unicast;
static otPlatMdnsAddressInfo last_from;
static uint16_t last_len;
static uint8_t last_added[16];
static uint8_t added_addrs[LAB_MDNS_MAX_ADDRESSES][16];
static bool has_added_addr(const uint8_t a[16])
{
    for (unsigned i = 0; i < added; i++)
        if (!memcmp(added_addrs[i], a, 16)) return true;
    return false;
}
void otPlatMdnsHandleReceive(otInstance *i, otMessage *m, bool unicast, const otPlatMdnsAddressInfo *from)
{
    assert(m->len >= LAB_MDNS_MIN_MESSAGE && m->data[0] == 0xa5 && m->data[m->len - 1] == 0x5a);
    received++;
    last_rx_removed_all = removed_all;
    last_unicast = unicast;
    last_from = *from;
    last_len = m->len;
    otMessageFree(m);
}
static bool disconnect_on_remove, renumber_on_add;
void otPlatMdnsHandleHostAddressRemoveAll(otInstance *i, uint32_t ifindex)
{
    removed_all++;
    added = 0;
    if (disconnect_on_remove) {
        disconnect_on_remove = false;
        epoch++;
    }
}
void otPlatMdnsHandleHostAddressEvent(otInstance *i, const otIp6Address *a, bool add, uint32_t ifindex)
{
    assert(add && added < LAB_MDNS_MAX_ADDRESSES);
    for (unsigned j = 0; j < added; j++) assert(memcmp(added_addrs[j], a->mFields.m8, 16) != 0);
    memcpy(added_addrs[added], a->mFields.m8, 16);
    memcpy(last_added, a->mFields.m8, 16);
    added++;
    if (renumber_on_add) {
        renumber_on_add = false;
        discovery++;
    }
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
static bool delay_join, replace_ll_on_join, close_on_join, fail_udp;
static const uint8_t replacement_ll[16] = {0xfe, 0x80, [15] = 0x42};
static void set_address(struct netif *n, int slot, const uint8_t a[16], u8_t state);
static struct netif *out_netif;
static uint8_t out_hop, out_src[16], out_dst[16], out_first, out_last;
static uint16_t out_sport, out_dport, out_len;
static err_t capture(struct netif *n, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t b[1500];
    assert(p->tot_len <= sizeof(b) && pbuf_copy_partial(p, b, p->tot_len, 0) == p->tot_len);
    if (delay_join && n == &lan && !memcmp(b + 24, group, 16)) {
        // The MLD report is sent from inside setup after the UDP bind.
        assert(b[6] != 17 && udp_pcbs && udp_pcbs->local_port == LAB_MDNS_PORT);
        delay_join = false;
        clock_ms++;
    }
    if (replace_ll_on_join && n == &lan && !memcmp(b + 24, group, 16)) {
        assert(b[6] != 17 && udp_pcbs && udp_pcbs->local_port == LAB_MDNS_PORT);
        replace_ll_on_join = false;
        set_address(&lan, 0, replacement_ll, IP6_ADDR_PREFERRED);
    }
    if (close_on_join && n == &lan && !memcmp(b + 24, group, 16)) {
        // Simulate a concurrent OT stop after bind, before setup has
        // published a socket. The mailbox cannot accept a close callback.
        close_on_join = false;
        assert(b[6] != 17 && !mailbox_full);
        mailbox_full = true;
        lab_srp_mdns_stop(ot);
        mailbox_full = false;
        assert(!enabled && udp_pcbs && udp_pcbs->local_port == LAB_MDNS_PORT);
        assert(!lab_mdns_lwip_released());
    }
    if (b[6] != 17) return ERR_OK; // MLD reports and other ICMPv6
    if (fail_udp) {
        fail_udp = false;
        return ERR_IF;
    }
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

static ip6_addr_t mdns_group(void)
{
    ip6_addr_t g;
    memset(&g, 0, sizeof(g));
    memcpy(g.addr, group, 16);
    ip6_addr_assign_zone(&g, IP6_MULTICAST, &lan);
    return g;
}
static bool member(void)
{
    ip6_addr_t g = mdns_group();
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
    // A burst from outside the binding's link-local source scope must
    // leave all 16 slots available to legitimate peers before one poll.
    before = lab_mdns_lwip_stats();
    binding_dropped = lab_srp_mdns_stats().rx_dropped;
    for (int i = 0; i < 16; i++)
        inject(&lan, global_peer, i % 2 ? group : lan_ll, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);

    // A burst is bounded by the ring. The rest is dropped, not blocked on.
    for (int i = 0; i < 20; i++) inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64);
    after = lab_mdns_lwip_stats();
    assert(after.rx == before.rx + 16 && after.rx_dropped == before.rx_dropped + 16 + 4);
    lab_mdns_lwip_poll(ot);
    assert(received == 22 && lab_srp_mdns_stats().rx_dropped == binding_dropped);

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
    // Query before a poll or TCP/IP callback sees the Ethernet loss.
    printf("link-fenced ");
    lab_mdns_lwip_status();
    assert(!lab_srp_mdns_start(ot));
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
    assert(lab_mdns_lwip_released());
    lab_srp_mdns_status(ot);

    // Explicit restart on the new epoch reports addresses again.
    start();
    removed = removed_all;
    settle();
    assert(socket_open() && member() && removed_all == removed + 1 && added == 2);
    printf("link-rearmed ");
    lab_mdns_lwip_status();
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

static void test_first_rx(void)
{
    // Do not settle first. Even when no inspection can be posted, the
    // first packet must see the new socket's own interface addresses.
    for (unsigned restart = 0; restart < 2; ++restart) {
        const uint8_t *local = restart ? replacement_ll : lan_ll;
        unsigned rem = removed_all, got = received;
        set_address(&lan, 0, local, IP6_ADDR_PREFERRED);
        start();
        assert(socket_open() && member() && !mailbox_count);
        mailbox_full = true;
        inject(&lan, peer, restart ? local : group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        lab_mdns_lwip_poll(ot);
        assert(received == got + 1 && last_rx_removed_all == rem + 1);
        assert(has_added_addr(local) && !has_added_addr(restart ? lan_ll : replacement_ll));
        mailbox_full = false;
        settle();
        assert(removed_all == rem + 1 && received == got + 1);
        epoch++;
        settle();
        assert(!enabled && !socket_open() && !member() && !live);
    }
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    puts("PASS  lwIP mDNS publishes interface addresses before first RX on open and recovery");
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
    assert(lab_mdns_lwip_released()); // Only this backend's ownership is reported.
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
    assert(!lab_mdns_lwip_released());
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
    assert(!lab_mdns_lwip_released());
    lab_mdns_lwip_status();
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    mailbox_full = false;
    lab_mdns_lwip_poll(ot);
    assert(mailbox_count && !lab_mdns_lwip_released());
    settle();
    assert(!socket_open() && !member() && !mailbox_count && !live);
    assert(lab_mdns_lwip_released());
    assert(lab_mdns_lwip_stats().stops == before.stops);
    lab_mdns_lwip_status();
    puts("PASS  lwIP mDNS backend survives a full TCP/IP mailbox and failed opens");
}

static void test_socket_release(void)
{
    // Stop before the queued open has even run. Its callback must finish
    // before the backend can attest that no socket work remains.
    assert(lab_srp_mdns_start(ot) && mailbox_count == 1 && !socket_open());
    lab_srp_mdns_stop(ot);
    assert(!enabled && !socket_open() && !lab_mdns_lwip_released());
    settle();
    assert(!socket_open() && !member() && lab_mdns_lwip_released());

    close_on_join = true;
    start();
    assert(!close_on_join && !enabled && !socket_open() && !member());
    settle();
    assert(!mailbox_count && lab_mdns_lwip_released());
    // An independent bind confirms actual release after the aborted setup.
    struct udp_pcb *other_owner = udp_new_ip_type(IPADDR_TYPE_V6);
    assert(other_owner && udp_bind(other_owner, IP6_ADDR_ANY, LAB_MDNS_PORT) == ERR_OK);
    assert(lab_mdns_lwip_released());
    udp_remove(other_owner);
    puts("PASS  lwIP mDNS confirms backend port release after queued and interrupted socket work");
}

static void test_pinned_open(void)
{
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    uint8_t observed[16];
    memcpy(observed, lan_ll, sizeof(observed));
    assert(lab_mdns_lwip_bind_auto(&lan, idx(), observed));
    assert(lab_srp_mdns_start(ot) && enabled && !socket_open());
    // The address changes after the worker's last snapshot. A repeated
    // bind cannot replace the identity of the already queued open.
    memcpy(observed, replacement_ll, sizeof(observed));
    set_address(&lan, 0, observed, IP6_ADDR_PREFERRED);
    assert(lab_mdns_lwip_bind_auto(&lan, idx(), observed));
    run_tcpip();
    assert(!socket_open() && !member());
    assert(lab_mdns_lwip_stats().opened == before.opened);
    assert(lab_mdns_lwip_stats().open_failed == before.open_failed + 1);
    settle();
    assert(!enabled && lab_mdns_lwip_released() && lab_mdns_lwip_stats().stops == before.stops + 1);
    // Only a fresh request may open on the replacement address.
    assert(lab_mdns_lwip_bind_auto(&lan, idx(), observed) && lab_srp_mdns_start(ot));
    settle();
    assert(socket_open() && member() && lab_mdns_lwip_stats().opened == before.opened + 1);
    lab_srp_mdns_stop(ot);
    settle();
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    assert(lab_mdns_lwip_bind(&lan, idx()));
    puts("PASS  automatic mDNS refuses link-local replacement before queued socket setup");
}

static void test_open_deadline(void)
{
    // The first request starts the clock, even when no callback fits.
    // A repeated "on" just before expiry must not buy another interval.
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    clock_ms = UINT32_MAX - 1500;
    mailbox_full = true;
    assert(lab_srp_mdns_start(ot));
    for (int i = 0; i < 29; ++i) {
        clock_ms += 100;
        lab_mdns_lwip_poll(ot);
    }
    clock_ms += 99;
    assert(lab_srp_mdns_start(ot));
    lab_mdns_lwip_poll(ot);
    assert(enabled && !mailbox_count && !socket_open() && !member());
    assert(lab_mdns_lwip_stats().stops == before.stops);
    clock_ms++;
    assert(!lab_srp_mdns_start(ot)); // expired before the worker has polled
    lab_mdns_lwip_poll(ot);
    assert(!enabled && lab_srp_mdns_idle(ot) && lab_mdns_lwip_stats().stops == before.stops + 1);
    settle();
    mailbox_full = false;
    settle();
    assert(!socket_open() && !member() && !mailbox_count);
    assert(lab_mdns_lwip_stats().opened == before.opened && lab_mdns_lwip_stats().open_failed == before.open_failed);
    assert(lab_mdns_lwip_stats().stops == before.stops + 1);

    // The mailbox recovers at 2999 ms across wrap. The first OT poll
    // after setup may run later than the deadline for opening the socket.
    before = lab_mdns_lwip_stats();
    clock_ms = UINT32_MAX - 500;
    mailbox_full = true;
    assert(lab_srp_mdns_start(ot));
    clock_ms += 2999;
    mailbox_full = false;
    lab_mdns_lwip_poll(ot);
    run_tcpip();
    assert(socket_open() && member() && lab_mdns_lwip_stats().opened == before.opened + 1);
    clock_ms += 100;
    settle();
    assert(enabled && lab_srp_mdns_active(ot) && lab_mdns_lwip_stats().stops == before.stops);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!socket_open() && !member());

    // A queued reconcile can run before OT notices the deadline. It
    // must not open a socket or transmit a waiting publication.
    before = lab_mdns_lwip_stats();
    unsigned sent = udp_out;
    assert(lab_srp_mdns_start(ot) && mailbox_count == 1);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(mailbox_count == 2);
    clock_ms += 3000;
    run_tcpip();
    assert(enabled && !socket_open() && !member() && udp_out == sent);
    assert(lab_mdns_lwip_stats().opened == before.opened && lab_mdns_lwip_stats().stops == before.stops);
    lab_mdns_lwip_poll(ot);
    assert(!enabled && lab_mdns_lwip_stats().stops == before.stops + 1);
    // Explicit restart before the deferred close runs gets a fresh deadline.
    assert(lab_srp_mdns_start(ot));
    clock_ms += 2999;
    settle();
    assert(enabled && socket_open() && member() && udp_out == sent);
    assert(lab_mdns_lwip_stats().opened == before.opened + 1 && lab_mdns_lwip_stats().stops == before.stops + 1);
    assert(lab_mdns_lwip_stats().open_failed == before.open_failed);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    // Reconcile starts within budget, but joining the group crosses
    // the deadline. Neither the PCB nor its MLD membership may survive.
    before = lab_mdns_lwip_stats();
    assert(lab_srp_mdns_start(ot));
    clock_ms += 2999;
    delay_join = true;
    run_tcpip();
    assert(!delay_join && enabled && !socket_open() && !member());
    assert(lab_mdns_lwip_stats().opened == before.opened && lab_mdns_lwip_stats().stops == before.stops);
    lab_mdns_lwip_poll(ot);
    assert(!enabled && lab_mdns_lwip_stats().stops == before.stops + 1);
    settle();
    assert(!socket_open() && !member() && lab_mdns_lwip_stats().open_failed == before.open_failed);
    puts("PASS  lwIP mDNS bounds async socket open across clock wrap and rejects late callbacks");
}

static void test_setup_commit(void)
{
    for (unsigned late = 0; late < 2; ++late) {
        unsigned rem = removed_all, got = received;
        struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
        assert(lab_srp_mdns_start(ot));
        clock_ms += 2999;
        poll_before_commit = true;
        expire_during_poll = late;
        run_tcpip();
        assert(!poll_before_commit && removed_all == rem && received == got);
        assert(lab_mdns_lwip_stats().stale == before.stale);
        clock_ms++;
        if (late) {
            assert(!socket_open() && !member() && lab_mdns_lwip_stats().opened == before.opened);
        } else {
            assert(socket_open() && member() && lab_mdns_lwip_stats().opened == before.opened + 1);
            inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
            lab_mdns_lwip_poll(ot);
            assert(received == got + 1 && last_rx_removed_all == rem + 1 && has_added_addr(lan_ll));
            lab_srp_mdns_stop(ot);
        }
        settle();
        assert(!socket_open() && !member() && !enabled && lab_mdns_lwip_released());
    }
}

static otMessage *probe(void)
{
    otMessage *m = dns(100);
    m->data[5] = 1; // query with one question
    m->data[9] = 1; // NSCOUNT: one proposed record
    return m;
}

static void test_missed_probe(void)
{
    enum { OPENING, FULL, DELAYED, EXPIRES_DURING_SEND, OVERSIZE, OUTPUT_ERROR };
    for (int scenario = OPENING; scenario <= OUTPUT_ERROR; scenario++) {
        unsigned sent = udp_out;
        if (scenario != OPENING) {
            start();
            settle();
            assert(enabled && socket_open() && member());
            mailbox_full = scenario == FULL;
        } else {
            assert(lab_srp_mdns_start(ot) && mailbox_count == 1 && !socket_open());
        }
        otMessage *query = probe();
        if (scenario == DELAYED) clock_ms = UINT32_MAX - 100;
        if (scenario == OVERSIZE) query->len = LAB_MDNS_MAX_MESSAGE + 1;
        otPlatMdnsSendMulticast(ot, query, idx());
        mailbox_full = false;
        // A delayed open can still meet the socket deadline but miss the
        // probing interval. Do not let a later announcement escape first.
        if (scenario == DELAYED) clock_ms += 250;
        else if (scenario == EXPIRES_DURING_SEND) {
            clock_ms += 249;
            advance_after_read = 1;
            run_tcpip();
            assert(!advance_after_read);
        }
        else if (scenario == OUTPUT_ERROR) fail_udp = true;
        else {
            clock_ms += 1500;
            run_tcpip();
        }
        otMessage *announcement = dns(128);
        announcement->data[2] = 0x84;
        announcement->data[7] = 1;
        otPlatMdnsSendMulticast(ot, announcement, idx());
        run_tcpip();
        assert(!fail_udp && udp_out == sent);
        settle();
        assert(!enabled && !socket_open() && !member() && !live);
        start();
        settle();
        otPlatMdnsSendMulticast(ot, probe(), idx());
        settle();
        assert(enabled && socket_open() && member() && udp_out == sent + 1);
        lab_srp_mdns_stop(ot);
        settle();
        assert(!enabled && !socket_open() && !member() && !live);
    }
    puts("PASS  lwIP mDNS fences announcements after a missed probe and permits fresh probes after rearm");
}

// Simulate an Ethernet input already waiting behind a queued close. It
// has not reached the UDP receive callback and has no session tag yet.
static void queued_input(void *arg)
{
    inject(&lan, peer, arg, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
}

static void test_queued_input(void)
{
    enum { SAME_LINK, LINK_CHANGE, ROUTE_CHANGE, FULL, BURST, SCENARIOS };
    for (unsigned i = 0; i < 2 * SCENARIOS; i++) {
        unsigned scenario = i % SCENARIOS;
        const uint8_t *dst = i < SCENARIOS ? group : lan_ll;
        start();
        settle();
        unsigned got = received;
        lab_srp_mdns_stop(ot);
        assert(mailbox_count == 1);
        if (scenario == BURST) {
            // One close and one open are outstanding. Further starts must
            // leave room for other users of the shared TCP/IP mailbox.
            for (int n = 0; n < 16; n++) {
                assert(lab_srp_mdns_start(ot));
                lab_srp_mdns_stop(ot);
                assert(mailbox_count == 2);
            }
        }
        assert(tcpip_try_callback(queued_input, (void *)dst) == ERR_OK);
        if (scenario == LINK_CHANGE) epoch++;
        if (scenario == ROUTE_CHANGE) discovery++;
        mailbox_full = scenario == FULL;
        assert(lab_srp_mdns_start(ot));
        mailbox_full = false;
        run_tcpip();
        if (scenario == FULL || scenario == BURST) {
            assert(!socket_open() && !member() && !lab_mdns_lwip_released());
        } else {
            assert(socket_open() && member());
        }
        settle();
        assert(enabled && socket_open() && member() && received == got);
        inject(&lan, peer, dst, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        settle();
        assert(received == got + 1);
        // Link changes during copy, after the poll's first epoch check.
        unsigned drops = lab_srp_mdns_stats().rx_dropped;
        disconnect_on_append = true;
        inject(&lan, peer, dst, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        settle();
        assert(!disconnect_on_append && received == got + 1 && lab_srp_mdns_stats().rx_dropped == drops + 1);
        assert(!enabled && !socket_open() && !member() && !live);
    }
    puts("PASS  lwIP mDNS rejects pre-open mailbox frames and disconnects during RX copy");
}

static void test_discovery_loss(void)
{
    const unsigned link = epoch, sent = udp_out, got = received;
    // Change routes after the OT side requests a socket but before lwIP opens it.
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    assert(lab_srp_mdns_start(ot));
    discovery++;
    run_tcpip();
    assert(!socket_open() && !member() && lab_mdns_lwip_stats().open_failed == before.open_failed + 1);
    settle();
    assert(!enabled);

    start();
    settle();
    assert(socket_open() && member() && added);
    before = lab_mdns_lwip_stats();
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(lab_mdns_lwip_stats().rx == before.rx + 1 && mailbox_count);
    discovery++;
    printf("route-fenced ");
    lab_mdns_lwip_status();
    assert(lab_srp_mdns_active(ot) && !lab_srp_mdns_start(ot));
    // Neither worker has processed the route change. New sends must fail,
    // and even the queued datagram must not reach an otherwise healthy link.
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
    run_tcpip();
    assert(udp_out == sent && lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 2);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    settle();
    assert(!enabled && !socket_open() && !member() && !added && received == got);
    assert(lab_mdns_lwip_released());
    assert(lab_mdns_lwip_stats().stale == before.stale + 1);

    // Poll first on another withdrawal. No TCP/IP callback has marked this
    // session failed, so OT must independently reject the queued reply.
    start();
    settle();
    printf("route-rearmed ");
    lab_mdns_lwip_status();
    before = lab_mdns_lwip_stats();
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    discovery++;
    lab_mdns_lwip_poll(ot);
    assert(!enabled && received == got && lab_mdns_lwip_stats().stale == before.stale + 1);
    settle();
    assert(!socket_open() && !member() && !live);

    start();
    settle();
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    run_tcpip();
    netif_poll(&lan);
    lab_mdns_lwip_poll(ot);
    assert(enabled && udp_out == sent + 1 && received == got + 1 && epoch == link);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    puts("PASS  lwIP mDNS fences queued traffic on route changes with Ethernet still up");
}

static void unrelated_rx(void *arg, struct udp_pcb *pcb, struct pbuf *p, const ip_addr_t *addr, u16_t port)
{
    assert(p && p->tot_len == 1 && pbuf_get_at(p, 0) == 42 && port == 4242);
    (*(unsigned *)arg)++;
    pbuf_free(p);
}

static void test_delayed_loopback(void)
{
    // Cache-flush AAAA answer for old.local., TTL 120 s.
    static const uint8_t old[] = {
        0, 0, 0x84, 0, 0, 0, 0, 1, 0, 0, 0, 0,
        3, 'o', 'l', 'd', 5, 'l', 'o', 'c', 'a', 'l', 0,
        0, 28, 0x80, 1, 0, 0, 0, 120, 0, 16,
        0xfd, 0xa1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 2,
    };
    for (unsigned cable = 0; cable < 2; cable++) {
        start();
        settle();
        const unsigned got = received, sent = udp_out;
        otPlatMdnsSendMulticast(ot, new_message(old, sizeof(old)), idx());
        run_tcpip();
        // The pinned netif_loop_output retains the pbuf if scheduling
        // netif_poll fails. Withhold the polled copy across socket close.
        assert(udp_out == sent + 1 && out_len == sizeof(old) && lan.loop_first && received == got);
        discovery++;
        if (cable) {
            epoch++;
            netif_set_link_down(&lan);
        }
        settle();
        assert(!enabled && !socket_open() && !member());
        if (cable) netif_set_link_up(&lan);
        // A shared loopback queue may also contain unrelated traffic.
        unsigned unrelated = 0;
        struct udp_pcb *local = udp_new_ip_type(IPADDR_TYPE_V6);
        assert(local && udp_bind(local, IP6_ADDR_ANY, 4242) == ERR_OK);
        udp_recv(local, unrelated_rx, &unrelated);
        struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, 1, PBUF_RAM);
        assert(p && pbuf_take(p, (uint8_t[]){42}, 1) == ERR_OK);
        assert(udp_sendto_if(local, p, netif_ip_addr6(&lan, 0), 4242, &lan) == ERR_OK);
        pbuf_free(p);
        start();
        settle();
        assert(enabled && socket_open() && member());
        otPlatMdnsSendMulticast(ot, dns(112), idx());
        run_tcpip();
        netif_poll(&lan);
        lab_mdns_lwip_poll(ot);
        assert(udp_out == sent + 2 && received == got + 1 && last_len == 112);
        assert(unrelated == 1);
        udp_remove(local);
        lab_srp_mdns_stop(ot);
        settle();
        assert(!enabled && !socket_open() && !live);
    }
    puts("PASS  delayed multicast loopback cannot cross mDNS renumbering or cable recovery");
}

static void test_follow_health(void)
{
    assert(!lab_mdns_lwip_can_follow(&lan));
    assert(lab_srp_mdns_start(ot));
    assert(!lab_mdns_lwip_can_follow(&lan)); // requested but no PCB
    run_tcpip();
    assert(!lab_mdns_lwip_can_follow(NULL) && !lab_mdns_lwip_can_follow(&other));
    assert(lab_mdns_lwip_can_follow(&lan));
    lab_srp_mdns_stop(ot);
    assert(socket_open() && !lab_mdns_lwip_can_follow(&lan));
    assert(lab_srp_mdns_start(ot));
    assert(!lab_mdns_lwip_can_follow(&lan)); // previous PCB still bound
    run_tcpip();
    assert(lab_mdns_lwip_can_follow(&lan));
    discovery++;
    assert(!lab_mdns_lwip_can_follow(&lan));
    settle();
    assert(!enabled && !socket_open());

    start();
    assert(lab_mdns_lwip_can_follow(&lan));
    epoch++;
    assert(!lab_mdns_lwip_can_follow(&lan));
    settle();
    assert(!enabled && !socket_open());

    start();
    assert(lab_mdns_lwip_can_follow(&lan));
    netif_set_link_down(&lan);
    assert(!lab_mdns_lwip_can_follow(&lan));
    netif_set_link_up(&lan);
    assert(!lab_mdns_lwip_can_follow(&lan)); // observation latched
    settle();
    assert(!enabled && !socket_open());

    start();
    assert(lab_mdns_lwip_can_follow(&lan));
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_TENTATIVE);
    assert(!lab_mdns_lwip_can_follow(&lan));
    netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_PREFERRED);
    settle();
    assert(!enabled && !socket_open());

    start();
    ip6_addr_t g = mdns_group();
    assert(lab_mdns_lwip_can_follow(&lan));
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    assert(!lab_mdns_lwip_can_follow(&lan));
    assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
    assert(!lab_mdns_lwip_can_follow(&lan));
    settle();
    assert(!enabled && !socket_open() && member()); // independent replacement
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    start();
    assert(lab_mdns_lwip_can_follow(&lan));
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    puts("PASS  mDNS follow requires a confirmed healthy socket on the same interface");
}

static void test_membership_loss(void)
{
    const unsigned link = epoch, routes = discovery, sent = udp_out, got = received;
    ip6_addr_t g = mdns_group();
    start();
    settle();
    assert(enabled && socket_open() && member());
    // Lose only the local membership. Even an idle socket must notice.
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    settle();
    assert(!enabled && !socket_open() && !member() && !added);

    // Unicast can still reach the PCB while multicast reception is lost.
    start();
    settle();
    unsigned dropped = lab_mdns_lwip_stats().rx_dropped;
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    inject(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100);
    assert(lab_mdns_lwip_stats().rx_dropped == dropped + 1);
    settle();
    assert(!enabled && !socket_open() && !member() && received == got);

    start();
    settle();
    assert(enabled && socket_open() && member());
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    run_tcpip(); // pending send sees the missing membership
    assert(udp_out == sent);
    // A different user joins before teardown. Keep its reference intact
    // and reject the old queued reply even though membership is back.
    assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
    settle();
    assert(!enabled && !socket_open() && member() && received == got);
    assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
    settle();
    assert(!enabled && !socket_open() && !member());

    start();
    settle();
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
    lab_mdns_lwip_poll(ot);
    assert(enabled && member() && received == got + 1 && epoch == link && discovery == routes);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!socket_open() && !member() && !live);
    puts("PASS  lwIP mDNS stops on lost MLD membership and preserves a replacement join");
}

static void test_fenced_membership(void)
{
    ip6_addr_t g = mdns_group();
    unsigned got = received, sent = udp_out;
    for (unsigned failure = 0; failure < 2; ++failure) {
        for (unsigned tx = 0; tx < 2; ++tx) {
            start();
            settle();
            assert(enabled && socket_open() && member());
            if (tx) otPlatMdnsSendMulticast(ot, dns(100), idx());
            if (failure) {
                // Latch failure while the original membership still exists.
                set_address(&lan, 0, replacement_ll, IP6_ADDR_PREFERRED);
                inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
                set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
                assert(!lab_mdns_lwip_can_follow(&lan));
            } else {
                mailbox_full = true;
                lab_srp_mdns_stop(ot);
                mailbox_full = false;
            }
            assert(socket_open() && member());
            assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
            struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
            if (tx) {
                run_tcpip();
                assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
            } else {
                inject(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100);
                assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
            }
            assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
            settle();
            assert(!enabled && !socket_open() && received == got && udp_out == sent);
            assert(member());
            assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
        }
    }
    puts("PASS  Fenced RX and TX preserve replacement mDNS memberships");
}

static void test_removed_interface(void)
{
    struct netif *old = calloc(1, sizeof(*old));
    assert(old && netif_add_noaddr(old, NULL, setup, ip6_input) == old);
    netif_set_up(old);
    netif_set_link_up(old);
    set_address(old, 0, lan_ll, IP6_ADDR_PREFERRED);
    unsigned index = netif_get_index(old);
    assert(lab_mdns_lwip_bind(old, index) && lab_srp_mdns_start(ot));
    settle();
    assert(enabled && socket_open());

    // Delay close until the old storage is gone and another interface
    // owns both the old index and an independent membership.
    lab_srp_mdns_stop(ot);
    assert(mailbox_count && socket_open());
    netif_remove(old);
    free(old);
    struct netif replacement = {0};
    assert(netif_add_noaddr(&replacement, NULL, setup, ip6_input) == &replacement);
    replacement.num = index - 1;
    assert(netif_get_by_index(index) == &replacement);
    netif_set_up(&replacement);
    netif_set_link_up(&replacement);
    set_address(&replacement, 0, lan_ll, IP6_ADDR_PREFERRED);
    ip6_addr_t g = mdns_group();
    ip6_addr_assign_zone(&g, IP6_MULTICAST, &replacement);
    assert(mld6_joingroup_netif(&replacement, &g) == ERR_OK);
    settle();
    assert(!enabled && !socket_open() && !live);
    assert(mld6_leavegroup_netif(&replacement, &g) == ERR_OK);
    netif_remove(&replacement);
    assert(lab_mdns_lwip_bind(NULL, 0));
    puts("PASS  lwIP mDNS ignores a removed interface and a replacement at its old index");
}

static void test_worker_sample(void)
{
    ip6_addr_t g = mdns_group();
    const unsigned link = epoch, routes = discovery;
    for (int lose_group = 0; lose_group < 2; ++lose_group) {
        start();
        settle();
        const unsigned got = received;
        struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
        inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        inject(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 100);
        assert(lab_mdns_lwip_stats().rx == before.rx + 2);
        if (lose_group)
            assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
        else
            set_address(&lan, 0, replacement_ll, IP6_ADDR_PREFERRED);
        // The routing worker sees the outage without intervening RX or TX.
        // The address or another user's membership returns before OT polls.
        lab_mdns_lwip_check_socket();
        if (lose_group)
            assert(mld6_joingroup_netif(&lan, &g) == ERR_OK);
        else
            set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
        lab_mdns_lwip_poll(ot);
        assert(received == got && lab_mdns_lwip_stats().stale == before.stale + 2);
        settle();
        assert(!enabled && !socket_open() && !live && member() == !!lose_group);
        if (lose_group) assert(mld6_leavegroup_netif(&lan, &g) == ERR_OK && !member());
        start();
        settle();
        inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        settle();
        assert(received == got + 1 && epoch == link && discovery == routes);
        lab_srp_mdns_stop(ot);
        settle();
        assert(!enabled && !member() && !socket_open() && !live);
    }
    puts("PASS  worker samples fence queued mDNS on transient address or membership loss");
}

static void test_link_local_replacement(void)
{
    unsigned link = epoch, routes = discovery, index = idx(), sent = udp_out, got = received;
    // A preferred address can replace another between polls without a
    // tentative sample. Either RX or TX observing it must retire the session.
    for (int tx = 0; tx < 2; tx++) {
        start();
        settle();
        assert(enabled && socket_open() && member());
        struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
        inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
        assert(lab_mdns_lwip_stats().rx == before.rx + 1);
        if (tx) otPlatMdnsSendMulticast(ot, dns(100), idx());
        set_address(&lan, 0, replacement_ll, IP6_ADDR_PREFERRED);
        if (tx) {
            run_tcpip();
            assert(udp_out == sent && lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
        } else {
            inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 100);
            assert(lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
        }
        set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
        settle();
        assert(!enabled && !socket_open() && !member() && !live);
        assert(received == got && lab_mdns_lwip_stats().stops == before.stops + 1);
    }

    // The address switches inside the MLD join, before opening completes.
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    replace_ll_on_join = true;
    start();
    assert(!replace_ll_on_join && !socket_open() && !member());
    assert(lab_mdns_lwip_stats().opened == before.opened);
    settle();
    assert(!enabled && !live && epoch == link && discovery == routes && idx() == index);
    start();
    settle();
    assert(enabled && socket_open() && member() && has_added_addr(replacement_ll));
    lab_srp_mdns_stop(ot);
    settle();
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    puts("PASS  lwIP mDNS detects link-local replacement during RX, queued TX and multicast join");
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
    assert(!lab_srp_mdns_start(ot)); // failed PCB still owned until poll
    settle();
    assert(!enabled && !socket_open() && !member() && !live && epoch == initial_epoch);
    puts("PASS  lwIP mDNS stops on silent link and address loss");
}

static void clear_extra_addresses(struct netif *n)
{
    static const uint8_t zero[16];
    for (int i = 1; i < LWIP_IPV6_NUM_ADDRESSES; i++) set_address(n, i, zero, IP6_ADDR_INVALID);
}

static void make_global(uint8_t out[16], uint8_t net, uint8_t prefix_id)
{
    static const uint8_t base[16] = {0x20, 0x01, 0x0d, 0xb8};
    memcpy(out, base, 16);
    out[6] = net;
    out[7] = prefix_id;
    out[15] = 1; // shared IID (SLAAC renumbering across prefixes)
}

static void test_source_stability(void)
{
    clear_extra_addresses(&lan);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    start();
    settle();
    unsigned sent = udp_out, got = received;
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    otPlatMdnsSendMulticast(ot, dns(100), idx());
    otPlatMdnsSendUnicast(ot, dns(120), &to);
    set_address(&lan, 0, lan_ll, IP6_ADDR_DEPRECATED);
    set_address(&lan, 2, replacement_ll, IP6_ADDR_PREFERRED);
    run_tcpip();
    assert(udp_out == sent + 2 && out_len == 120 && !memcmp(out_dst, peer, 16));
    assert(!memcmp(out_src, lan_ll, 16));
    netif_poll(&lan);
    settle();
    assert(received == got + 1 && !last_unicast && !memcmp(last_from.mAddress.mFields.m8, lan_ll, 16));
    assert(enabled && member() && lab_mdns_lwip_stats().opened == before.opened);
    lab_srp_mdns_stop(ot);
    settle();
    clear_extra_addresses(&lan);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    puts("PASS  queued mDNS keeps the socket source when another link-local becomes preferred");
}

static void test_address_changes(void)
{
    // Preferred addresses in high lwIP slots must not be truncated by older
    // deprecated addresses in lower slots when LWIP_IPV6_NUM_ADDRESSES > 8.
    clear_extra_addresses(&lan);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    uint8_t dep[9][16], pref[9][16];
    for (int i = 0; i < 9; i++) {
        make_global(dep[i], 0x10, (uint8_t)(i + 1));
        make_global(pref[i], 0x20, (uint8_t)(i + 1));
    }
    for (int i = 0; i < 7; i++) set_address(&lan, i + 1, dep[i], IP6_ADDR_DEPRECATED);
    set_address(&lan, 8, pref[0], IP6_ADDR_PREFERRED);
    set_address(&lan, 9, pref[1], IP6_ADDR_PREFERRED);

    unsigned rem = removed_all;
    start();
    settle();
    assert(removed_all == rem + 1 && added == LAB_MDNS_MAX_ADDRESSES);
    assert(has_added_addr(lan_ll) && has_added_addr(pref[0]) && has_added_addr(pref[1]));
    for (int i = 0; i < 5; i++) assert(has_added_addr(dep[i]));
    assert(!has_added_addr(dep[5]) && !has_added_addr(dep[6]));

    // Churn solely in truncated overflow slots must not cause duplicate refreshes.
    set_address(&lan, 10, dep[7], IP6_ADDR_DEPRECATED);
    set_address(&lan, 11, dep[8], IP6_ADDR_DEPRECATED);
    settle();
    set_address(&lan, 10, dep[7], IP6_ADDR_INVALID);
    set_address(&lan, 11, dep[8], IP6_ADDR_INVALID);
    settle();
    assert(removed_all == rem + 1);

    // Expiring a selected deprecated address promotes the next valid deprecated one.
    set_address(&lan, 1, dep[0], IP6_ADDR_INVALID);
    settle();
    assert(removed_all == rem + 2 && added == LAB_MDNS_MAX_ADDRESSES);
    assert(!has_added_addr(dep[0]) && has_added_addr(dep[5]) && has_added_addr(pref[0]) && has_added_addr(pref[1]));

    // Preferred link-local is never evicted even with 8 preferred globals.
    clear_extra_addresses(&lan);
    for (int i = 0; i < 8; i++) set_address(&lan, i + 1, pref[i], IP6_ADDR_PREFERRED);
    rem = removed_all;
    settle();
    assert(removed_all == rem + 1 && added == LAB_MDNS_MAX_ADDRESSES);
    assert(has_added_addr(lan_ll));
    for (int i = 0; i < 7; i++) assert(has_added_addr(pref[i]));
    assert(!has_added_addr(pref[7]));

    // Slot reordering, duplicate slots, non-reportable valid slots, and
    // preferred->deprecated flips within the selected set cause no duplicate refresh.
    clear_extra_addresses(&lan);
    set_address(&lan, 1, pref[0], IP6_ADDR_PREFERRED);
    set_address(&lan, 2, pref[1], IP6_ADDR_PREFERRED);
    rem = removed_all;
    settle();
    assert(removed_all == rem + 1 && added == 3);
    assert(has_added_addr(lan_ll) && has_added_addr(pref[0]) && has_added_addr(pref[1]));

    // Swap slots and move pref[0] to slot 5.
    static const uint8_t unspec[16] = {0};
    static const uint8_t loopback[16] = {[15] = 1};
    static const uint8_t v4mapped[16] = {[10] = 0xff, 0xff, 192, 0, 2, 1};
    set_address(&lan, 1, pref[1], IP6_ADDR_PREFERRED);
    set_address(&lan, 2, unspec, IP6_ADDR_INVALID);
    set_address(&lan, 5, pref[0], IP6_ADDR_PREFERRED);
    settle();
    assert(removed_all == rem + 1);

    // Add duplicate slots and non-reportable valid addresses.
    set_address(&lan, 6, pref[0], IP6_ADDR_DEPRECATED);
    set_address(&lan, 7, unspec, IP6_ADDR_PREFERRED);
    set_address(&lan, 8, loopback, IP6_ADDR_PREFERRED);
    set_address(&lan, 9, v4mapped, IP6_ADDR_PREFERRED);
    set_address(&lan, 10, all_nodes, IP6_ADDR_PREFERRED);
    settle();
    assert(removed_all == rem + 1);

    // Remove duplicates/non-reportable slots and deprecate pref[0] while still valid.
    for (int i = 6; i <= 10; i++) set_address(&lan, i, unspec, IP6_ADDR_INVALID);
    netif_ip6_addr_set_state(&lan, 5, IP6_ADDR_DEPRECATED);
    settle();
    assert(removed_all == rem + 1);

    // Invalidating deprecated pref[0] withdraws it in one refresh.
    netif_ip6_addr_set_state(&lan, 5, IP6_ADDR_INVALID);
    settle();
    assert(removed_all == rem + 2 && added == 2 && has_added_addr(lan_ll) && has_added_addr(pref[1]));

    // Non-reportable and duplicate slots must not crowd out distinct reportable addresses.
    clear_extra_addresses(&lan);
    set_address(&lan, 1, unspec, IP6_ADDR_PREFERRED);
    set_address(&lan, 2, loopback, IP6_ADDR_PREFERRED);
    set_address(&lan, 3, v4mapped, IP6_ADDR_PREFERRED);
    set_address(&lan, 4, all_nodes, IP6_ADDR_PREFERRED);
    set_address(&lan, 5, lan_ll, IP6_ADDR_PREFERRED);
    for (int i = 0; i < 6; i++) set_address(&lan, 6 + i, pref[i], IP6_ADDR_PREFERRED);
    rem = removed_all;
    settle();
    assert(removed_all == rem + 1 && added == 7 && has_added_addr(lan_ll));
    for (int i = 0; i < 6; i++) assert(has_added_addr(pref[i]));

    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !live);
    puts("PASS  lwIP mDNS prioritizes preferred addresses without truncation or duplicate refreshes");
}

static void test_stale_address_callbacks(void)
{
    clear_extra_addresses(&lan);
    set_address(&lan, 1, lan_global, IP6_ADDR_PREFERRED);
    for (unsigned first_add = 0; first_add <= 1; first_add++) {
        start();
        settle();
        assert(added == 2);
        disconnect_on_remove = !first_add;
        renumber_on_add = first_add;
        const uint8_t pair[][16] = {{0xfe, 0x80, [15] = 1}, {0xfd, [15] = 2}};
        lab_srp_mdns_addresses(ot, idx(), pair, 2);
        assert(!disconnect_on_remove && !renumber_on_add && added == first_add);
        settle();
        assert(!added && !enabled && !socket_open() && !live);
    }
    clear_extra_addresses(&lan);
}

static void test_address_recovery(void)
{
    uint8_t g1[16], g2[16], g3[16], g4[16], g5[16], g6[16], g7[16];
    make_global(g1, 0x30, 1);
    make_global(g2, 0x30, 2);
    make_global(g3, 0x30, 3);
    make_global(g4, 0x30, 4);
    make_global(g5, 0x30, 5);
    make_global(g6, 0x30, 6);
    make_global(g7, 0x30, 7);

    // Full 16-entry datagram ring must neither drop datagrams nor leave
    // OpenThread on a stale address snapshot during IPv6 renumbering.
    clear_extra_addresses(&lan);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    set_address(&lan, 1, g1, IP6_ADDR_PREFERRED);
    start();
    settle();
    assert(added == 2 && has_added_addr(lan_ll) && has_added_addr(g1));

    set_address(&lan, 1, g2, IP6_ADDR_PREFERRED);
    for (int i = 0; i < 10; i++) lab_mdns_lwip_poll(ot); // queues inspect in mailbox
    assert(mailbox_count == 1);
    struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
    unsigned rx_before = received, rem = removed_all;
    for (int i = 0; i < 16; i++) inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64);
    assert(lab_mdns_lwip_stats().rx == before.rx + 16 &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped);
    run_tcpip(); // inspect runs while the datagram ring is completely full
    lab_mdns_lwip_poll(ot);
    assert(received == rx_before + 16 && removed_all == rem + 1 && last_rx_removed_all == rem + 1);
    assert(added == 2 && has_added_addr(lan_ll) && has_added_addr(g2) && !has_added_addr(g1));

    // Pending address snapshot created right before link loss is discarded
    // as stale and never delivered across link recovery.
    set_address(&lan, 1, g3, IP6_ADDR_PREFERRED);
    for (int i = 0; i < 10; i++) lab_mdns_lwip_poll(ot);
    assert(mailbox_count == 1);
    run_tcpip(); // snapshot with g3 is now pending for the next poll
    epoch++;
    set_address(&lan, 1, g4, IP6_ADDR_PREFERRED);
    before = lab_mdns_lwip_stats();
    rem = removed_all;
    lab_mdns_lwip_poll(ot);
    assert(!enabled && removed_all == rem + 1 && added == 0);
    assert(lab_mdns_lwip_stats().stale == before.stale + 1);
    run_tcpip();
    assert(!socket_open() && !member());

    // Link recovery delivers only the new g4 snapshot, never g3.
    rem = removed_all;
    start();
    settle();
    assert(removed_all == rem + 1 && added == 2 && has_added_addr(lan_ll) && has_added_addr(g4));
    assert(!has_added_addr(g3));

    // External stop + restart before poll consumes a pending snapshot discards
    // the old session's snapshot and reports only the restarted session's addresses.
    set_address(&lan, 1, g5, IP6_ADDR_PREFERRED);
    for (int i = 0; i < 10; i++) lab_mdns_lwip_poll(ot);
    assert(mailbox_count == 1);
    run_tcpip(); // session N snapshot (g5) pending
    lab_srp_mdns_stop(ot);
    set_address(&lan, 1, g6, IP6_ADDR_PREFERRED);
    assert(lab_srp_mdns_start(ot)); // session N+1 requested before poll runs
    before = lab_mdns_lwip_stats();
    rem = removed_all;
    lab_mdns_lwip_poll(ot);
    assert(lab_mdns_lwip_stats().stale == before.stale + 1 && removed_all == rem);
    assert(!has_added_addr(g5));
    settle();
    assert(removed_all == rem + 1 && added == 2 && has_added_addr(lan_ll) && has_added_addr(g6));

    // Full TCP/IP mailbox when periodic inspect fires retries on the very next
    // poll once mailbox space returns, instead of waiting another full interval.
    set_address(&lan, 1, g7, IP6_ADDR_PREFERRED);
    rem = removed_all;
    mailbox_full = true;
    for (int i = 0; i < 10; i++) lab_mdns_lwip_poll(ot); // hits INSPECT_TICKS while mailbox is full
    assert(!mailbox_count);
    mailbox_full = false;
    lab_mdns_lwip_poll(ot); // immediate retry on next poll
    assert(mailbox_count == 1);
    run_tcpip();
    lab_mdns_lwip_poll(ot);
    assert(removed_all == rem + 1 && added == 2 && has_added_addr(lan_ll) && has_added_addr(g7));

    // Silent link loss with a pending address snapshot discards the snapshot
    // and delivers only the post-recovery address after an explicit restart.
    set_address(&lan, 1, g3, IP6_ADDR_PREFERRED);
    for (int i = 0; i < 10; i++) lab_mdns_lwip_poll(ot);
    assert(mailbox_count == 1);
    run_tcpip(); // pending snapshot with g3
    netif_set_link_down(&lan);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64); // fences session silently
    netif_set_link_up(&lan);
    set_address(&lan, 1, g4, IP6_ADDR_PREFERRED);
    before = lab_mdns_lwip_stats();
    rem = removed_all;
    lab_mdns_lwip_poll(ot);
    assert(!enabled && removed_all == rem + 1 && added == 0 &&
           lab_mdns_lwip_stats().stale == before.stale + 1);
    run_tcpip();
    rem = removed_all;
    start();
    settle();
    assert(removed_all == rem + 1 && added == 2 && has_added_addr(lan_ll) && has_added_addr(g4));
    assert(!has_added_addr(g3));

    // Deferred close across a full mailbox still invalidates the old PCB memo
    // so an explicit restart reports the interface addresses again.
    mailbox_full = true;
    lab_srp_mdns_stop(ot);
    assert(!enabled && socket_open());
    mailbox_full = false;
    rem = removed_all;
    assert(lab_srp_mdns_start(ot));
    settle();
    assert(enabled && socket_open() && removed_all == rem + 1 && added == 2 &&
           has_added_addr(lan_ll) && has_added_addr(g4));

    // Netif removal/renumbering while listening fences the old socket, stops
    // mDNS, and recovers cleanly once rebound to the new interface index.
    uint32_t old_index = idx();
    netif_remove(&lan);
    assert(netif_add_noaddr(&lan, NULL, setup, ip6_input) == &lan);
    netif_set_up(&lan);
    netif_set_link_up(&lan);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    set_address(&lan, 1, g1, IP6_ADDR_PREFERRED);
    assert(idx() != old_index);
    // Same pointer, new interface. Its first join belongs to a different user.
    ip6_addr_t replacement_group = mdns_group();
    assert(mld6_joingroup_netif(&lan, &replacement_group) == ERR_OK);
    settle();
    assert(!enabled && !socket_open() && member() && added == 0);
    assert(mld6_leavegroup_netif(&lan, &replacement_group) == ERR_OK && !member());
    rem = removed_all;
    start();
    settle();
    assert(enabled && socket_open() && member());
    assert(removed_all == rem + 1 && added == 2 && has_added_addr(lan_ll) && has_added_addr(g1));

    // External stop + restart on the same link epoch before the poll or the
    // TCP/IP thread runs: a datagram queued by session N never reaches
    // session N+1, and the old PCB refuses input while it awaits replacement.
    before = lab_mdns_lwip_stats();
    rx_before = received;
    uint32_t binding_rx = lab_srp_mdns_stats().rx, binding_dropped = lab_srp_mdns_stats().rx_dropped;
    unsigned same_epoch = epoch;
    // The old probe must neither escape nor abort the replacement session.
    otPlatMdnsSendMulticast(ot, probe(), idx());
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64); // queued by session N
    assert(lab_mdns_lwip_stats().rx == before.rx + 1);
    lab_srp_mdns_stop(ot);
    assert(lab_srp_mdns_start(ot) && enabled && socket_open()); // session N+1 requested, old PCB still bound
    inject(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 64);
    assert(lab_mdns_lwip_stats().rx == before.rx + 1 &&
           lab_mdns_lwip_stats().rx_dropped == before.rx_dropped + 1);
    lab_mdns_lwip_poll(ot);
    assert(enabled && received == rx_before && lab_mdns_lwip_stats().stale == before.stale + 1);
    assert(lab_srp_mdns_stats().rx == binding_rx && lab_srp_mdns_stats().rx_dropped == binding_dropped);
    run_tcpip(); // session N+1 socket replaces the old one
    assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
    assert(socket_open() && member() && lab_mdns_lwip_stats().opened == before.opened + 1);
    inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64);
    lab_mdns_lwip_poll(ot);
    assert(received == rx_before + 1 && lab_mdns_lwip_stats().stale == before.stale + 1);
    assert(enabled && epoch == same_epoch && lab_mdns_lwip_stats().stops == before.stops);

    // A full old RX ring must not block the first reply after a rapid
    // restart. Also queue a publication before close and one after it.
    before = lab_mdns_lwip_stats();
    rx_before = received;
    unsigned sent_before = udp_out;
    for (int i = 0; i < 16; ++i) inject(&lan, peer, group, LAB_MDNS_PORT, LAB_MDNS_PORT, 64);
    assert(lab_mdns_lwip_stats().rx == before.rx + 16);
    otPlatMdnsSendMulticast(ot, dns(80), idx());
    lab_srp_mdns_stop(ot);
    assert(lab_srp_mdns_start(ot));
    otPlatMdnsSendMulticast(ot, dns(96), idx());
    run_tcpip();
    assert(udp_out == sent_before + 1 && out_len == 96);
    assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
    inject(&lan, peer, lan_ll, 4000, LAB_MDNS_PORT, 72);
    assert(lab_mdns_lwip_stats().rx == before.rx + 17);
    lab_mdns_lwip_poll(ot);
    assert(received == rx_before + 1 && last_unicast && last_from.mPort == 4000 && last_len == 72);
    assert(lab_mdns_lwip_stats().stale == before.stale + 16 && enabled && epoch == same_epoch);
    netif_poll_all();
    lab_mdns_lwip_poll(ot);
    puts("PASS  lwIP mDNS isolates queued replies across same-link session replacement");

    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    puts("PASS  lwIP mDNS avoids stale address snapshots across bursts, mailbox pressure and link recovery");
}

// Capture below ethip6_output so an unresolved destination exercises lwIP's
// real ND6 queue, including its replay after the UDP PCB has been removed.
static uint8_t browser_mac[6] = {2, 0, 0, 0, 0, 0x99};
static unsigned solicitations, replies, reply_size, wire_probes;
static err_t ethernet_capture(struct netif *n, struct pbuf *p)
{
    uint8_t frame[1500];
    assert(n == &lan && p->tot_len >= 54 && p->tot_len <= sizeof(frame));
    assert(pbuf_copy_partial(p, frame, p->tot_len, 0) == p->tot_len);
    assert(frame[12] == 0x86 && frame[13] == 0xdd);
    const uint8_t *ip = frame + 14;
    if (ip[6] == 58 && p->tot_len >= 78 && ip[40] == 135 && !memcmp(ip + 48, peer, 16))
        solicitations++;
    if (ip[6] == 17) {
        assert(!memcmp(ip + 8, lan_ll, 16));
        if (!memcmp(ip + 24, group, 16)) {
            assert(p->tot_len == 62 + 100 && ip[7] == 255 && lab_mdns_probe(ip + 48));
            assert((ip[40] << 8 | ip[41]) == LAB_MDNS_PORT && (ip[42] << 8 | ip[43]) == LAB_MDNS_PORT);
            wire_probes++;
            return ERR_OK;
        }
        assert(!memcmp(frame, browser_mac, 6) && !memcmp(ip + 24, peer, 16) && ip[7] == 255);
        assert(p->tot_len >= 62 && (ip[40] << 8 | ip[41]) == LAB_MDNS_PORT &&
               (ip[42] << 8 | ip[43]) == 4000);
        reply_size = p->tot_len - 62;
        replies++;
    }
    return ERR_OK;
}

static void advertise_browser(void)
{
    // Solicited NA with override and a target link-layer address option.
    uint8_t packet[72] = {0x60, [5] = 32, [6] = 58, [7] = 255,
                          [40] = 136, [44] = 0x60, [64] = 2, [65] = 1};
    memcpy(packet + 8, peer, 16);
    memcpy(packet + 24, lan_ll, 16);
    memcpy(packet + 48, peer, 16);
    memcpy(packet + 66, browser_mac, 6);
    ip6_addr_t src = {0}, dst = {0};
    memcpy(src.addr, peer, 16);
    memcpy(dst.addr, lan_ll, 16);
    struct pbuf body = {.payload = packet + 40, .len = 32, .tot_len = 32};
    uint16_t sum = ip6_chksum_pseudo(&body, 58, 32, &src, &dst);
    memcpy(packet + 42, &sum, 2);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, sizeof(packet), PBUF_RAM);
    assert(p && pbuf_take(p, packet, sizeof(packet)) == ERR_OK);
    assert(ip6_input(p, &lan) == ERR_OK);
}

static err_t wrapped_ethernet(struct netif *n, struct pbuf *p, const ip6_addr_t *dst)
{
    return ethip6_output(n, p, dst);
}

static void test_late_neighbor(netif_output_ip6_fn output)
{
    unsigned ns = solicitations, sent = replies;
    nd6_cleanup_netif(&lan);
    lan.flags |= NETIF_FLAG_ETHERNET;
    lan.hwaddr_len = 6;
    memcpy(lan.hwaddr, (uint8_t[]){2, 0, 0, 0, 0, 1}, 6);
    lan.output_ip6 = output;
    lan.linkoutput = ethernet_capture;
    start();
    settle();
    assert(enabled && socket_open() && member());
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    run_tcpip();
    assert(solicitations == ns + 1 && replies == sent);

    discovery++;
    settle();
    assert(!enabled && !socket_open() && !member());
    advertise_browser();
    assert(replies == sent);

    // The late NA must have resolved the peer. A fresh reply needs no NS.
    start();
    settle();
    otPlatMdnsSendUnicast(ot, dns(120), &to);
    run_tcpip();
    assert(solicitations == ns + 1 && replies == sent + 1 && reply_size == 120);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    puts("PASS  lwIP mDNS suppresses stale unicast after late neighbor resolution");
}

static void test_pending_neighbor(void)
{
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    for (unsigned expired = 0; expired <= 2; ++expired) {
        nd6_cleanup_netif(&lan);
        start();
        settle();
        unsigned sent = replies, ns = solicitations;
        struct lab_mdns_lwip_stats before = lab_mdns_lwip_stats();
        clock_ms = UINT32_MAX - 500;
        for (unsigned i = 0; i < 8; ++i)
            otPlatMdnsSendUnicast(ot, dns(100 + i), &to);
        run_tcpip();
        otPlatMdnsSendUnicast(ot, dns(108), &to);
        lab_mdns_lwip_poll(ot);
        run_tcpip();
        assert(solicitations == ns + 1 && replies == sent);
        assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 1);
        advertise_browser();
        mailbox_full = true;
        lab_mdns_lwip_poll(ot);
        mailbox_full = false;
        run_tcpip();
        assert(replies == sent);
        clock_ms += expired == 1 ? 2000 : 1999;
        lab_mdns_lwip_poll(ot);
        if (expired == 2) advance_after_read = 1;
        run_tcpip();
        assert(!advance_after_read);
        settle();
        unsigned delivered = expired ? 0 : 8;
        assert(replies == sent + delivered && (expired || reply_size == 107));
        assert(lab_mdns_lwip_stats().tx == before.tx + delivered);
        assert(lab_mdns_lwip_stats().tx_dropped == before.tx_dropped + 9 - delivered);
        lab_srp_mdns_stop(ot);
        settle();
        assert(!enabled && !socket_open() && !live);
    }
    puts("PASS  lwIP mDNS bounds unresolved replies and expires them across clock wrap");
}

static void test_probe_during_resolution(void)
{
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    for (unsigned count = 7; count <= 8; count++) {
        nd6_cleanup_netif(&lan);
        start();
        settle();
        unsigned ns = solicitations, sent = replies, probes = wire_probes;
        unsigned dropped = lab_mdns_lwip_stats().tx_dropped;
        for (unsigned i = 0; i < count; i++) otPlatMdnsSendUnicast(ot, dns(100 + i), &to);
        run_tcpip();
        assert(solicitations == ns + 1 && replies == sent && !mailbox_count);
        // Queue a retry ahead of any close. An NA now makes every deferred
        // reply deliverable, unless a missed probe has fenced the session.
        lab_mdns_lwip_poll(ot);
        assert(mailbox_count && lab_mdns_lwip_stats().tx_dropped == dropped);
        otPlatMdnsSendMulticast(ot, probe(), idx());
        assert(lab_mdns_lwip_stats().tx_dropped == dropped + (count == 8));
        advertise_browser();
        settle();
        if (count == 7) {
            assert(enabled && socket_open() && member() && replies == sent + 7);
            assert(wire_probes == probes + 1 && lab_mdns_lwip_stats().tx_dropped == dropped);
        } else {
            assert(!enabled && !socket_open() && !member() && lab_mdns_lwip_released());
            assert(replies == sent && wire_probes == probes && lab_mdns_lwip_stats().tx_dropped == dropped + 9);
            // All eight slots must be available again, including the one
            // needed by a fresh conflict probe.
            start();
            settle();
            otPlatMdnsSendMulticast(ot, probe(), idx());
            for (unsigned i = 0; i < 7; i++) otPlatMdnsSendUnicast(ot, dns(120 + i), &to);
            settle();
            assert(enabled && socket_open() && member() && wire_probes == probes + 1);
            assert(replies == sent + 7 && reply_size == 126 && lab_mdns_lwip_stats().tx_dropped == dropped + 9);
        }
        lab_srp_mdns_stop(ot);
        settle();
        assert(!enabled && !socket_open() && !member() && !live);
    }
    puts("PASS  lwIP mDNS fences a probe blocked by unresolved replies and restores all eight slots");
}

static void test_neighbor_reply_order(void)
{
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    nd6_cleanup_netif(&lan);
    start();
    settle();
    unsigned sent = replies, ns = solicitations;
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    run_tcpip();
    assert(solicitations == ns + 1 && replies == sent);

    // A newer answer arrives after the NA but before the next retry poll.
    // The two lengths distinguish old and new answers on Ethernet.
    advertise_browser();
    // Change preference while the older answer is waiting for its retry.
    // Both Ethernet frames must still use the session's original source.
    set_address(&lan, 0, lan_ll, IP6_ADDR_DEPRECATED);
    set_address(&lan, 2, replacement_ll, IP6_ADDR_PREFERRED);
    otPlatMdnsSendUnicast(ot, dns(120), &to);
    run_tcpip();
    lab_mdns_lwip_poll(ot);
    run_tcpip();
    assert(replies == sent + 2 && solicitations == ns + 1);
    assert(reply_size == 120);
    set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
    clear_extra_addresses(&lan);

    // Queue the retry behind the new send. Only the original reply reaches
    // the deadline while both callbacks are waiting in the mailbox.
    nd6_cleanup_netif(&lan);
    unsigned dropped = lab_mdns_lwip_stats().tx_dropped;
    otPlatMdnsSendUnicast(ot, dns(101), &to);
    run_tcpip();
    assert(solicitations == ns + 2 && replies == sent + 2);
    clock_ms += 1999;
    advertise_browser();
    otPlatMdnsSendUnicast(ot, dns(121), &to);
    lab_mdns_lwip_poll(ot);
    clock_ms++;
    run_tcpip();
    assert(replies == sent + 3 && reply_size == 121);
    assert(lab_mdns_lwip_stats().tx_dropped == dropped + 1);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !live);
    puts("PASS  lwIP mDNS preserves unicast reply order across neighbor resolution");
}

static void test_neighbor_outage(void)
{
    enum { RECONNECT, CARRIER_DOWN, REPLACED, TENTATIVE };
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    for (unsigned scenario = RECONNECT; scenario <= TENTATIVE; ++scenario) {
        for (unsigned blocked = 0; blocked < 2; ++blocked) {
            nd6_cleanup_netif(&lan);
            start();
            settle();
            unsigned ns = solicitations, sent = replies;
            unsigned dropped = lab_mdns_lwip_stats().tx_dropped;
            for (unsigned i = 0; i < 8; ++i) otPlatMdnsSendUnicast(ot, dns(100 + i), &to);
            run_tcpip();
            assert(solicitations == ns + 1 && replies == sent);

            // The retry is either queued before the outage or posted during it.
            mailbox_full = blocked;
            lab_mdns_lwip_poll(ot);
            mailbox_full = false;
            switch (scenario) {
            case RECONNECT:
                epoch++;
                netif_set_down(&lan);
                netif_set_link_down(&lan);
                netif_set_up(&lan);
                netif_set_link_up(&lan);
                break;
            case CARRIER_DOWN:
                netif_set_link_down(&lan);
                break;
            case REPLACED:
                set_address(&lan, 0, replacement_ll, IP6_ADDR_PREFERRED);
                break;
            case TENTATIVE:
                netif_ip6_addr_set_state(&lan, 0, IP6_ADDR_TENTATIVE);
                break;
            }
            if (blocked) lab_mdns_lwip_poll(ot);
            run_tcpip();

            // Restore the original address and resolve before the next OT poll.
            netif_set_link_up(&lan);
            set_address(&lan, 0, lan_ll, IP6_ADDR_PREFERRED);
            advertise_browser();
            settle();
            assert(replies == sent && !enabled && !socket_open() && !member() && !live);
            assert(lab_mdns_lwip_stats().tx_dropped == dropped + 8);

            start();
            settle();
            otPlatMdnsSendUnicast(ot, dns(123), &to);
            run_tcpip();
            if (scenario == RECONNECT) {
                // Administrative down flushed ND6, so a fresh NS is required.
                assert(solicitations == ns + 2 && replies == sent);
                advertise_browser();
                settle();
            }
            assert(replies == sent + 1 && reply_size == 123);
            lab_srp_mdns_stop(ot);
            settle();
        }
    }
    puts("PASS  lwIP mDNS drops unresolved replies across Ethernet and link-local outages");
}

static void test_warm_neighbor_reconnect(void)
{
    otPlatMdnsAddressInfo to = {.mPort = 4000, .mInfraIfIndex = idx()};
    memcpy(to.mAddress.mFields.m8, peer, 16);
    nd6_cleanup_netif(&lan);
    start();
    settle();
    unsigned ns = solicitations, sent = replies;
    otPlatMdnsSendUnicast(ot, dns(100), &to);
    run_tcpip();
    assert(solicitations == ns + 1 && replies == sent);
    advertise_browser();
    settle();
    assert(replies == sent + 1 && reply_size == 100);
    // A second reply uses the resolved neighbor without another solicitation.
    otPlatMdnsSendUnicast(ot, dns(110), &to);
    run_tcpip();
    assert(solicitations == ns + 1 && replies == sent + 2 && reply_size == 110);

    // Mirror ESP-IDF's administrative down and carrier loss. Do not flush
    // ND6 by hand here. A late old NA has no outstanding lookup to answer.
    epoch++;
    netif_set_down(&lan);
    netif_set_link_down(&lan);
    netif_set_up(&lan);
    netif_set_link_up(&lan);
    advertise_browser();
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    browser_mac[5] = 0xaa;
    start();
    settle();
    assert(solicitations == ns + 1 && replies == sent + 2);
    otPlatMdnsSendUnicast(ot, dns(120), &to);
    run_tcpip();
    assert(solicitations == ns + 2 && replies == sent + 2);
    advertise_browser();
    settle();
    // ethernet_capture checks the destination MAC of every UDP frame.
    assert(solicitations == ns + 2 && replies == sent + 3 && reply_size == 120);
    lab_srp_mdns_stop(ot);
    settle();
    assert(!enabled && !socket_open() && !member() && !live);
    browser_mac[5] = 0x99;
    puts("PASS  lwIP mDNS resolves a replacement MAC after reconnect with a warm neighbor cache");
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
    test_first_rx();
    test_failures();
    test_socket_release();
    test_pinned_open();
    test_open_deadline();
    test_setup_commit();
    test_missed_probe();
    test_queued_input();
    test_discovery_loss();
    test_delayed_loopback();
    test_follow_health();
    test_membership_loss();
    test_fenced_membership();
    test_removed_interface();
    test_silent_loss();
    test_worker_sample();
    test_link_local_replacement();
    test_source_stability();
    test_address_changes();
    test_stale_address_callbacks();
    test_address_recovery();
    test_late_neighbor(ethip6_output);
    test_late_neighbor(wrapped_ethernet);
    test_pending_neighbor();
    test_probe_during_resolution();
    test_neighbor_reply_order();
    test_neighbor_outage();
    test_warm_neighbor_reconnect();
    return 0;
}
