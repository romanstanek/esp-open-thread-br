#include "mdns_lwip.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/ip.h"
#include "lwip/ip6_addr.h"
#include "lwip/mld6.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/prot/ip6.h"
#include "lwip/tcpip.h"
#include "lwip/udp.h"
#include "policy.h"
#include "srp.h"
#include "srp_mdns.h"

#if !LWIP_IPV6 || !LWIP_UDP || !LWIP_IPV6_MLD
#error "mdns_lwip.c needs lwIP IPv6, UDP and MLD"
#endif
#if !LWIP_MULTICAST_TX_OPTIONS
#error "mdns_lwip.c needs LWIP_MULTICAST_TX_OPTIONS for hop limit 255 and multicast loopback"
#endif
#if !ENABLE_LOOPBACK
#error "mdns_lwip.c needs CONFIG_LWIP_NETIF_LOOPBACK: OpenThread must see its own multicast"
#endif

enum {
    RING = 16,          // events waiting for the poll; power of two
    TX_PENDING = 8,     // datagrams waiting for the TCP/IP thread
    INSPECT_TICKS = 10, // address refresh, in polls
    HOP_LIMIT = 255,    // required on TX and RX under the opt-in lab profile
};

enum kind { DATAGRAM, ADDRESSES };
struct event {
    enum kind kind;
    unsigned session, epoch;
    uint16_t port, len; // len: bytes for a datagram, entries for addresses
    bool unicast;
    uint8_t src[16];
    uint8_t data[];
};

struct tx {
    unsigned session, epoch;
    uint16_t port, len;
    uint8_t dst[16];
    uint8_t data[];
};

static const uint8_t group_bytes[16] = {0xff, 0x02, [15] = 0xfb};

// OT lock.
static struct netif *bound_lan;
static uint32_t bound_index;
static unsigned open_session; // 0 while closed or fenced
static unsigned open_epoch;
static unsigned last_session;
static unsigned addresses_session; // session whose address list reached OpenThread
static unsigned inspect_ticks;

// Requested socket, written under the OT lock and read by the TCP/IP thread.
// A torn read only produces a session that differs from `want`, which the
// next poll reconciles.
static _Atomic(struct netif *) want_lan;
static atomic_uint want_index, want_epoch;
static atomic_uint want;    // requested session, 0 = closed
static atomic_uint applied; // last session the TCP/IP thread processed
static atomic_uint failed;  // session whose socket failed to open or lost its link
static atomic_bool sync_pending, inspect_pending;
static atomic_uint tx_pending;

// TCP/IP thread only.
static struct udp_pcb *pcb;
static struct netif *pcb_lan;
static unsigned pcb_session, pcb_epoch;
static bool joined;
static bool memo_valid;
static uint16_t memo_count;
static uint8_t memo[LWIP_IPV6_NUM_ADDRESSES][16];

// Single producer (TCP/IP thread), single consumer (poll under the OT lock).
static struct event *ring[RING];
static atomic_uint ring_head, ring_tail;

static atomic_uint n_opened, n_open_failed, n_tx, n_tx_dropped, n_rx, n_rx_dropped, n_stale, n_stops;

static bool push(struct event *e)
{
    unsigned tail = atomic_load(&ring_tail);
    if (tail - atomic_load(&ring_head) >= RING) return false;
    ring[tail % RING] = e;
    atomic_store(&ring_tail, tail + 1);
    return true;
}

static struct event *pop(void)
{
    unsigned head = atomic_load(&ring_head);
    if (head == atomic_load(&ring_tail)) return NULL;
    struct event *e = ring[head % RING];
    atomic_store(&ring_head, head + 1);
    return e;
}

static void group(ip6_addr_t *g, struct netif *lan)
{
    memset(g, 0, sizeof(*g));
    memcpy(g->addr, group_bytes, 16);
    ip6_addr_assign_zone(g, IP6_MULTICAST, lan);
}

static bool usable(struct netif *lan)
{
    return netif_is_up(lan) && netif_is_link_up(lan) &&
           ip6_addr_isvalid(netif_ip6_addr_state(lan, 0)) && ip6_addr_islinklocal(netif_ip6_addr(lan, 0));
}

// ---- TCP/IP thread ----

// Fence an observed outage until the OT worker closes this session.
// A missing driver event must not allow queued packets across a reconnect.
static bool socket_usable(void)
{
    if (!pcb || pcb_session != atomic_load(&want) || pcb_session == atomic_load(&failed)) return false;
    if (pcb_epoch == lab_link_epoch() && usable(pcb_lan)) return true;
    atomic_store(&failed, pcb_session);
    return false;
}

static void receive(void *arg, struct udp_pcb *from_pcb, struct pbuf *p, const ip_addr_t *addr, u16_t port)
{
    (void)arg;
    if (!p) return;
    struct event *e = NULL;
    const struct ip6_hdr *hdr = ip6_current_header();
    const ip6_addr_t *dst = hdr ? ip6_current_dest_addr() : NULL;
    bool multicast = dst && ip6_addr_ismulticast(dst);
    // Only this socket's session and link, only the mDNS group or unicast,
    // and only hop limit 255 (conservative opt-in lab-profile receive policy).
    // The binding checks the source scope again under the OT lock.
    if (from_pcb == pcb && socket_usable() &&
        ip_current_input_netif() == pcb_lan && hdr && IP6H_HOPLIM(hdr) == HOP_LIMIT &&
        addr && IP_IS_V6(addr) && port &&
        (!multicast || !memcmp(dst->addr, group_bytes, 16)) &&
        p->tot_len >= LAB_MDNS_MIN_MESSAGE && p->tot_len <= LAB_MDNS_MAX_MESSAGE)
        e = malloc(sizeof(*e) + p->tot_len);
    if (e) {
        e->kind = DATAGRAM;
        e->session = pcb_session;
        e->epoch = pcb_epoch;
        e->port = port;
        e->len = p->tot_len;
        e->unicast = !multicast;
        memcpy(e->src, ip_2_ip6(addr)->addr, 16);
        if (pbuf_copy_partial(p, e->data, p->tot_len, 0) != p->tot_len || !push(e)) {
            free(e);
            e = NULL;
        }
    }
    atomic_fetch_add(e ? &n_rx : &n_rx_dropped, 1);
    pbuf_free(p);
}

static void teardown(void)
{
    if (pcb) udp_remove(pcb);
    pcb = NULL;
    if (joined) {
        ip6_addr_t g;
        group(&g, pcb_lan);
        mld6_leavegroup_netif(pcb_lan, &g);
    }
    joined = false;
    pcb_lan = NULL;
    memo_valid = false;
}

static bool setup(void)
{
    struct netif *lan = atomic_load(&want_lan);
    unsigned index = atomic_load(&want_index);
    pcb_epoch = atomic_load(&want_epoch);
    // Refuse a netif that was removed or renumbered, a link that is not
    // ready and a request made before the last link loss.
    if (!lan || !index || netif_get_by_index((u8_t)index) != lan || !usable(lan) || pcb_epoch != lab_link_epoch())
        return false;
    pcb_lan = lan;
    pcb = udp_new_ip_type(IPADDR_TYPE_V6);
    // No SO_REUSEADDR: fail rather than share 5353 with another responder.
    if (!pcb || udp_bind(pcb, IP6_ADDR_ANY, LAB_MDNS_PORT) != ERR_OK) return false;
    udp_bind_netif(pcb, lan);
    udp_set_multicast_netif_index(pcb, netif_get_index(lan));
    udp_set_multicast_ttl(pcb, HOP_LIMIT);
    pcb->ttl = HOP_LIMIT;
    udp_set_flags(pcb, UDP_FLAGS_MULTICAST_LOOP);
    ip6_addr_t g;
    group(&g, lan);
    joined = mld6_joingroup_netif(lan, &g) == ERR_OK;
    if (!joined) return false;
    udp_recv(pcb, receive, NULL);
    return true;
}

static void reconcile(void *arg)
{
    (void)arg;
    atomic_store(&sync_pending, false);
    unsigned session = atomic_load(&want);
    if (session != pcb_session) {
        teardown();
        if (session) {
            if (setup()) {
                atomic_fetch_add(&n_opened, 1);
            } else {
                teardown();
                atomic_store(&failed, session);
                atomic_fetch_add(&n_open_failed, 1);
            }
        }
        pcb_session = session;
    }
    atomic_store(&applied, session);
}

static void transmit(void *arg)
{
    struct tx *m = arg;
    struct pbuf *p = NULL;
    atomic_fetch_sub(&tx_pending, 1);
    // A close or link loss after the datagram was queued refuses it here.
    if (m->session == pcb_session && m->epoch == pcb_epoch && socket_usable())
        p = pbuf_alloc(PBUF_TRANSPORT, m->len, PBUF_RAM);
    bool ok = false;
    if (p) {
        ip_addr_t dst;
        memset(&dst, 0, sizeof(dst));
        memcpy(ip_2_ip6(&dst)->addr, m->dst, 16);
        IP_SET_TYPE_VAL(dst, IPADDR_TYPE_V6);
        ip6_addr_assign_zone(ip_2_ip6(&dst), IP6_UNKNOWN, pcb_lan);
        ok = pbuf_take(p, m->data, m->len) == ERR_OK &&
             udp_sendto_if(pcb, p, &dst, m->port, pcb_lan) == ERR_OK;
        pbuf_free(p);
    }
    atomic_fetch_add(ok ? &n_tx : &n_tx_dropped, 1);
    free(m);
}

static void inspect(void *arg)
{
    (void)arg;
    atomic_store(&inspect_pending, false);
    if (!socket_usable()) return;
    uint8_t now[LWIP_IPV6_NUM_ADDRESSES][16];
    uint16_t count = 0;
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++)
        if (ip6_addr_isvalid(netif_ip6_addr_state(pcb_lan, i)))
            memcpy(now[count++], netif_ip6_addr(pcb_lan, i)->addr, 16);
    if (memo_valid && count == memo_count && !memcmp(now, memo, (size_t)count * 16)) return;
    struct event *e = malloc(sizeof(*e) + (size_t)count * 16);
    if (!e) return;
    memset(e, 0, sizeof(*e));
    e->kind = ADDRESSES;
    e->session = pcb_session;
    e->epoch = pcb_epoch;
    e->len = count;
    memcpy(e->data, now, (size_t)count * 16);
    if (!push(e)) { // retried by the next inspection
        free(e);
        return;
    }
    memcpy(memo, now, (size_t)count * 16);
    memo_count = count;
    memo_valid = true;
}

// ---- OT lock ----

static void request_sync(void)
{
    if (atomic_exchange(&sync_pending, true)) return;
    if (tcpip_try_callback(reconcile, NULL) != ERR_OK) atomic_store(&sync_pending, false); // poll retries
}

static bool backend_open(uint32_t ifindex)
{
    if (!bound_lan || !ifindex || ifindex != bound_index) return false;
    if (!++last_session) ++last_session;
    open_session = last_session;
    open_epoch = lab_link_epoch();
    addresses_session = 0;
    atomic_store(&want_lan, bound_lan);
    atomic_store(&want_index, bound_index);
    atomic_store(&want_epoch, open_epoch);
    atomic_store(&want, open_session);
    // The socket is created on the TCP/IP thread. A failure there is
    // reported through `failed` and stops mDNS from the next poll.
    request_sync();
    return true;
}

static void backend_close(void)
{
    open_session = 0;
    atomic_store(&want, 0);
    request_sync();
}

static bool backend_send(const uint8_t dst[16], uint16_t port, uint32_t ifindex, const uint8_t *data, uint16_t len)
{
    struct tx *m = NULL;
    if (open_session && ifindex == bound_index && open_epoch == lab_link_epoch() && dst && data && port &&
        len >= LAB_MDNS_MIN_MESSAGE && len <= LAB_MDNS_MAX_MESSAGE && atomic_load(&failed) != open_session &&
        atomic_load(&tx_pending) < TX_PENDING)
        m = malloc(sizeof(*m) + len);
    if (m) {
        m->session = open_session;
        m->epoch = open_epoch;
        m->port = port;
        m->len = len;
        memcpy(m->dst, dst, 16);
        memcpy(m->data, data, len);
        atomic_fetch_add(&tx_pending, 1);
        if (tcpip_try_callback(transmit, m) == ERR_OK) return true;
        atomic_fetch_sub(&tx_pending, 1);
        free(m);
    }
    atomic_fetch_add(&n_tx_dropped, 1);
    return false;
}

static const struct lab_mdns_backend backend = {backend_open, backend_close, backend_send};

bool lab_mdns_lwip_bind(struct netif *lan, uint32_t index)
{
    if (!lan || !index) {
        if (!lab_srp_mdns_bind(NULL, 0)) return false;
        bound_lan = NULL;
        bound_index = 0;
        return true;
    }
    if (index > UINT8_MAX) return false; // lwIP netif indexes are 8 bit
    // Repeated start on the same interface, possibly while listening.
    if (lan == bound_lan && index == bound_index) return true;
    if (!lab_srp_mdns_bind(&backend, index)) return false;
    bound_lan = lan;
    bound_index = index;
    return true;
}

void lab_mdns_lwip_poll(otInstance *ot)
{
    if (!ot) return;
    // A TX callback may already have closed the socket and cleared open_session.
    lab_srp_mdns_finish_stop(ot);
    unsigned session = open_session;
    if (session && (open_epoch != lab_link_epoch() || atomic_load(&failed) == session || !lab_srp_owned(ot))) {
        atomic_fetch_add(&n_stops, 1);
        // The interface has no usable address for the records any more.
        lab_srp_mdns_addresses(ot, bound_index, NULL, 0);
        lab_srp_mdns_stop(ot);
        // The binding can refuse the stop when it no longer owns mDNS.
        // Close this side regardless: nothing is sent or delivered until
        // OpenThread closes and the lab starts mDNS again.
        if (open_session == session) backend_close();
    }
    for (unsigned i = 0; i < RING; i++) {
        struct event *e = pop();
        if (!e) break;
        if (!open_session || e->session != open_session || e->epoch != lab_link_epoch() ||
            atomic_load(&failed) == open_session) {
            atomic_fetch_add(&n_stale, 1);
        } else if (e->kind == DATAGRAM) {
            lab_srp_mdns_rx(ot, bound_index, e->src, e->port, e->unicast, e->data, e->len);
        } else {
            lab_srp_mdns_addresses(ot, bound_index, (const uint8_t (*)[16])e->data, e->len);
            addresses_session = e->session;
        }
        free(e);
    }
    if (atomic_load(&applied) != atomic_load(&want)) {
        request_sync();
    } else if (open_session && (addresses_session != open_session || ++inspect_ticks >= INSPECT_TICKS)) {
        inspect_ticks = 0;
        if (!atomic_exchange(&inspect_pending, true) && tcpip_try_callback(inspect, NULL) != ERR_OK)
            atomic_store(&inspect_pending, false);
    }
}

struct lab_mdns_lwip_stats lab_mdns_lwip_stats(void)
{
    return (struct lab_mdns_lwip_stats){
        .opened = atomic_load(&n_opened), .open_failed = atomic_load(&n_open_failed),
        .tx = atomic_load(&n_tx), .tx_dropped = atomic_load(&n_tx_dropped),
        .rx = atomic_load(&n_rx), .rx_dropped = atomic_load(&n_rx_dropped),
        .stale = atomic_load(&n_stale), .stops = atomic_load(&n_stops),
    };
}

void lab_mdns_lwip_status(void)
{
    struct lab_mdns_lwip_stats s = lab_mdns_lwip_stats();
    printf("mdns_lwip bound=%d open=%d socket=%d opened=%u open_failed=%u tx=%u tx_dropped=%u rx=%u "
           "rx_dropped=%u stale=%u stops=%u\n",
           bound_lan != NULL, open_session != 0,
           atomic_load(&applied) && atomic_load(&applied) == atomic_load(&want) &&
               atomic_load(&failed) != atomic_load(&applied),
           (unsigned)s.opened, (unsigned)s.open_failed, (unsigned)s.tx, (unsigned)s.tx_dropped,
           (unsigned)s.rx, (unsigned)s.rx_dropped, (unsigned)s.stale, (unsigned)s.stops);
}
