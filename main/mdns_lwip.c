#include "mdns_lwip.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/ethip6.h"
#include "lwip/sys.h"
#include "mdns_nd6.h"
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
    TX_PENDING = 8,     // pending callbacks and unresolved destinations combined
    RESOLVE_MS = 2000,
    PROBE_INTERVAL_MS = 250, // OpenThread advances probing on this timer even if output stalls
    OPEN_TIMEOUT_MS = 3000,
    INSPECT_TICKS = 10, // address refresh, in polls
    HOP_LIMIT = 255,    // required on TX and RX under the opt-in lab profile
};

struct event {
    unsigned session, epoch;
    uint16_t port, len;
    bool unicast;
    uint8_t src[16];
    uint8_t data[];
};

struct addr_snapshot {
    unsigned session, epoch;
    uint16_t count;
    uint8_t addrs[LAB_MDNS_MAX_ADDRESSES][16];
};

struct tx {
    uint32_t created;
    unsigned session, epoch;
    uint16_t port, len;
    uint8_t dst[16];
    uint8_t data[];
};

static const uint8_t group_bytes[16] = {0xff, 0x02, [15] = 0xfb};

// OT lock.
static struct netif *bound_lan;
static uint32_t bound_index;
static bool bound_pinned;
static uint8_t bound_address[16];
static unsigned open_session; // 0 while closed or fenced
static unsigned open_epoch, open_discovery;
static unsigned last_session;
static unsigned addresses_session; // session whose address list reached OpenThread
static uint16_t delivered_count;
static uint8_t delivered[LAB_MDNS_MAX_ADDRESSES][16];
static unsigned inspect_ticks;

// Requested socket, written under the OT lock and read by the TCP/IP thread.
// A torn read only produces a session that differs from `want`, which the
// next poll reconciles.
static _Atomic(struct netif *) want_lan;
static atomic_uint want_index, want_epoch, want_discovery;
static atomic_bool want_pinned;
static atomic_uchar want_address[16];
static atomic_uint want_started;
static atomic_uint want;    // requested session, 0 = closed
static atomic_uint applied; // last session the TCP/IP thread processed
static atomic_uint failed;  // session whose socket failed to open or lost its link
static atomic_bool inspect_pending;
// Allow a close and replacement open in FIFO order. Keep the count until
// the TCP/IP thread publishes its final socket state, including during join.
static unsigned last_posted; // OT lock only
static atomic_uint sync_outstanding;
static atomic_uint tx_pending;
static atomic_bool waiting, retry_pending;
static struct tx *deferred[TX_PENDING]; // TCP/IP thread only
static unsigned deferred_count;

// TCP/IP thread only.
static struct udp_pcb *pcb;
static struct netif *pcb_lan;
static unsigned pcb_index, pcb_session, pcb_epoch, pcb_discovery;
static uint8_t pcb_link_local[16];
static bool joined;
static bool memo_valid;
static uint16_t memo_count;
static uint8_t memo[LAB_MDNS_MAX_ADDRESSES][16];

// Single producer (TCP/IP thread), single consumer (poll under the OT lock).
static struct event *ring[RING];
static atomic_uint ring_head, ring_tail;

// Latest-snapshot triple buffer (TCP/IP producer, OT consumer).
// Low bit = dirty, upper bits = slot index (0..2). Zero-init starts at slot 0 clean.
static struct addr_snapshot snap_pool[3];
static unsigned prod_slot = 1; // TCP/IP thread only
static unsigned cons_slot = 2; // OT lock only
static atomic_uint shared_snap;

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

static void publish_snapshot(unsigned session, unsigned epoch, const uint8_t addrs[LAB_MDNS_MAX_ADDRESSES][16],
                             uint16_t count)
{
    struct addr_snapshot *s = &snap_pool[prod_slot];
    s->session = session;
    s->epoch = epoch;
    s->count = count;
    if (count) memcpy(s->addrs, addrs, (size_t)count * 16);
    unsigned prev = atomic_exchange(&shared_snap, (prod_slot << 1) | 1u);
    prod_slot = prev >> 1;
}

static const struct addr_snapshot *consume_snapshot(void)
{
    if (!(atomic_load(&shared_snap) & 1u)) return NULL;
    unsigned prev = atomic_exchange(&shared_snap, cons_slot << 1);
    cons_slot = prev >> 1;
    return &snap_pool[cons_slot];
}

static uint8_t addr_rank(const uint8_t a[16], u8_t state)
{
    uint8_t rank = lab_mdns_link_local(a) ? 0u : 2u;
    if (!ip6_addr_ispreferred(state)) rank |= 1u;
    return rank;
}

static int compare_canonical(const uint8_t a[16], const uint8_t b[16])
{
    bool a_ll = lab_mdns_link_local(a), b_ll = lab_mdns_link_local(b);
    if (a_ll != b_ll) return a_ll ? -1 : 1;
    return memcmp(a, b, 16);
}

static uint16_t collect_addresses(struct netif *lan, uint8_t out[LAB_MDNS_MAX_ADDRESSES][16])
{
    struct {
        uint8_t addr[16];
        uint8_t rank;
    } cand[LWIP_IPV6_NUM_ADDRESSES];
    uint16_t n = 0;

    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++) {
        u8_t state = netif_ip6_addr_state(lan, i);
        if (!ip6_addr_isvalid(state)) continue;
        uint8_t addr[16];
        memcpy(addr, netif_ip6_addr(lan, i)->addr, 16);
        if (!lab_mdns_reportable(addr)) continue;
        uint8_t rank = addr_rank(addr, state);
        bool seen = false;
        for (uint16_t j = 0; j < n; j++) {
            if (!memcmp(cand[j].addr, addr, 16)) {
                if (rank < cand[j].rank) cand[j].rank = rank;
                seen = true;
                break;
            }
        }
        if (!seen) {
            memcpy(cand[n].addr, addr, 16);
            cand[n].rank = rank;
            n++;
        }
    }

    // Prioritize link-local and preferred addresses before applying the cap.
    for (uint16_t i = 1; i < n; i++) {
        uint8_t addr[16];
        uint8_t rank = cand[i].rank;
        memcpy(addr, cand[i].addr, 16);
        uint16_t j = i;
        while (j > 0 && (cand[j - 1].rank > rank ||
                         (cand[j - 1].rank == rank && memcmp(cand[j - 1].addr, addr, 16) > 0))) {
            cand[j] = cand[j - 1];
            j--;
        }
        memcpy(cand[j].addr, addr, 16);
        cand[j].rank = rank;
    }

    uint16_t count = n < LAB_MDNS_MAX_ADDRESSES ? n : LAB_MDNS_MAX_ADDRESSES;
    for (uint16_t i = 0; i < count; i++) memcpy(out[i], cand[i].addr, 16);

    // Canonicalize the selected set so preferred/deprecated flips or slot moves
    // within the same effective set do not trigger duplicate refreshes.
    for (uint16_t i = 1; i < count; i++) {
        uint8_t addr[16];
        memcpy(addr, out[i], 16);
        uint16_t j = i;
        while (j > 0 && compare_canonical(out[j - 1], addr) > 0) {
            memcpy(out[j], out[j - 1], 16);
            j--;
        }
        memcpy(out[j], addr, 16);
    }
    return count;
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

// Each socket session retains its original link and discovery epochs.
// A route withdrawal or renumbering can leave the Ethernet link intact.
static bool epochs_current(unsigned epoch, unsigned discovery)
{
    return epoch == lab_link_epoch() && discovery == lab_discovery_epoch();
}

// ---- TCP/IP thread ----

// netif_remove() drops MLD memberships and the owner can free the netif
// before our close callback runs. Neither index nor pointer alone suffices.
static bool interface_registered(void)
{
    return pcb_index && netif_get_by_index((u8_t)pcb_index) == pcb_lan;
}

// A preferred address can replace another between polls without a link event.
static bool interface_current(void)
{
    if (interface_registered()) {
        ip6_addr_t g;
        group(&g, pcb_lan);
        // A bound PCB can outlive its MLD membership. Once that happens
        // teardown must not leave a later join made by another user.
        if (!mld6_lookfor_group(pcb_lan, &g)) joined = false;
        return joined && epochs_current(pcb_epoch, pcb_discovery) && usable(pcb_lan) &&
               !memcmp(pcb_link_local, netif_ip6_addr(pcb_lan, 0)->addr, sizeof(pcb_link_local));
    }
    joined = false;
    return false;
}

// Fence an observed outage until the OT worker closes this session.
// A missing driver event must not allow queued packets across a reconnect.
static bool socket_usable(void)
{
    if (!pcb) return false;
    // Even a fenced PCB can observe membership loss before teardown.
    // Forget our join so a later user's reference survives cleanup.
    bool current = interface_current();
    if (pcb_session != atomic_load(&want) || pcb_session == atomic_load(&failed)) return false;
    if (current) return true;
    atomic_store(&failed, pcb_session);
    return false;
}

void lab_mdns_lwip_check_socket(void)
{
    (void)socket_usable();
}

bool lab_mdns_lwip_can_follow(struct netif *lan)
{
    return lan && lan == pcb_lan && pcb_session && pcb_session == atomic_load(&applied) &&
           socket_usable() && pcb_session == atomic_load(&want);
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
    // Reject out-of-scope sources before allocation so they cannot fill
    // the RX ring between polls. The binding rechecks under the OT lock.
    if (from_pcb == pcb && socket_usable() &&
        ip_current_input_netif() == pcb_lan && hdr && IP6H_HOPLIM(hdr) == HOP_LIMIT &&
        addr && IP_IS_V6(addr) && port &&
        lab_mdns_link_local((const uint8_t *)ip_2_ip6(addr)->addr) &&
        (!multicast || !memcmp(dst->addr, group_bytes, 16)) &&
        p->tot_len >= LAB_MDNS_MIN_MESSAGE && p->tot_len <= LAB_MDNS_MAX_MESSAGE)
        e = malloc(sizeof(*e) + p->tot_len);
    if (e) {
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

static void finish_tx(struct tx *m, bool ok)
{
    if (!ok && m->session == atomic_load(&want) && m->dst[0] == 0xff && lab_mdns_probe(m->data))
        atomic_store(&failed, m->session);
    atomic_fetch_sub(&tx_pending, 1);
    atomic_fetch_add(ok ? &n_tx : &n_tx_dropped, 1);
    free(m);
}

static void teardown(void)
{
    while (deferred_count) finish_tx(deferred[--deferred_count], false);
    atomic_store(&waiting, false);
    if (pcb) udp_remove(pcb);
    pcb = NULL;
    if (joined && interface_registered()) {
        ip6_addr_t g;
        group(&g, pcb_lan);
        mld6_leavegroup_netif(pcb_lan, &g);
    }
    joined = false;
    pcb_lan = NULL;
    pcb_index = 0;
    memo_valid = false;
    memo_count = 0;
}

static bool setup(void)
{
    struct netif *lan = atomic_load(&want_lan);
    unsigned index = atomic_load(&want_index);
    pcb_epoch = atomic_load(&want_epoch);
    pcb_discovery = atomic_load(&want_discovery);
    if (!lan || !index || netif_get_by_index((u8_t)index) != lan || !usable(lan) ||
        !epochs_current(pcb_epoch, pcb_discovery))
        return false;
    pcb_lan = lan;
    pcb_index = index;
    memcpy(pcb_link_local, netif_ip6_addr(lan, 0)->addr, sizeof(pcb_link_local));
    // A different preferred address can appear after the last worker
    // sample, including during a follow restart with no old PCB left.
    if (atomic_load(&want_pinned))
        for (unsigned i = 0; i < sizeof(pcb_link_local); i++)
            if (pcb_link_local[i] != atomic_load(&want_address[i])) return false;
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
    if (!joined || !interface_registered()) return false;
    // A full TCP/IP mailbox can defer lwIP's multicast loopback until a
    // later send, even across PCB replacement. Service the interface queue
    // here on the TCP/IP thread, while this PCB still has no RX callback.
    // Otherwise old announcements acquire the new session on delivery.
    netif_poll(lan);
    if (!interface_current()) return false;
    memo_count = collect_addresses(lan, memo);
    udp_recv(pcb, receive, NULL);
    return true;
}

static bool open_expired(void)
{
    uint32_t started = atomic_load(&want_started);
    return (uint32_t)(sys_now() - started) >= OPEN_TIMEOUT_MS;
}

static void reconcile(void *arg)
{
    unsigned posted = (unsigned)(uintptr_t)arg;
    unsigned session = atomic_load(&want);
    bool opened = false;
    // A queued close can precede input frames which have not reached UDP
    // yet. Never open a later session at the earlier callback's position.
    // A stale callback may tear down, but only the matching one can open.
    if (session != posted) session = 0;
    if (session != pcb_session) {
        teardown();
        if (session) {
            // The worker can be waiting on this same thread. Reject a
            // delayed callback even if the worker hasn't polled yet.
            if (open_expired() || session != atomic_load(&want)) {
                atomic_store(&failed, session);
            } else if (!setup()) {
                teardown();
                atomic_store(&failed, session);
                atomic_fetch_add(&n_open_failed, 1);
            } else if (open_expired() || session != atomic_load(&want)) {
                teardown();
                atomic_store(&failed, session);
            } else {
                opened = true;
            }
        }
        pcb_session = session;
    }
    atomic_store(&applied, session);
    if (opened) {
        // Commit before publishing: a poll crossing the deadline must
        // never discard an on-time socket's only initial address list.
        // UDP input runs on this same thread after the callback returns.
        publish_snapshot(session, pcb_epoch, memo, memo_count);
        memo_valid = true;
        atomic_fetch_add(&n_opened, 1);
    }
    atomic_fetch_sub(&sync_outstanding, 1);
}

static bool has_deferred_reply(const struct tx *m)
{
    // During retry this array contains only earlier, still unresolved replies.
    for (unsigned i = 0; i < deferred_count; ++i)
        if (!memcmp(deferred[i]->dst, m->dst, sizeof(m->dst))) return true;
    return false;
}

static void transmit(void *arg)
{
    struct tx *m = arg;
    if (m->session != pcb_session || m->epoch != pcb_epoch || !socket_usable()) {
        finish_tx(m, false);
        return;
    }
    // A return trace can wrap ethip6_output. Keep unresolved unicast out
    // of ND6's queue so a late NA cannot release a stale reply.
    bool resolve = m->dst[0] != 0xff && ((pcb_lan->flags & NETIF_FLAG_ETHERNET) ||
                                        pcb_lan->output_ip6 == ethip6_output);
    uint32_t limit = resolve ? RESOLVE_MS : 0;
    // Never flush delayed probes and their announcements in a single burst.
    if (m->dst[0] == 0xff && lab_mdns_probe(m->data)) limit = PROBE_INTERVAL_MS;
    if (limit && (uint32_t)(sys_now() - m->created) >= limit) {
        finish_tx(m, false);
        return;
    }
    ip_addr_t dst = {0};
    memcpy(ip_2_ip6(&dst)->addr, m->dst, 16);
    IP_SET_TYPE_VAL(dst, IPADDR_TYPE_V6);
    ip6_addr_assign_zone(ip_2_ip6(&dst), IP6_UNKNOWN, pcb_lan);
    if (resolve) {
        // No packet reaches ND6 while its destination is unresolved.
        // Lookup and send share the TCP/IP thread, with no intervening wait.
        // An NA can arrive between callbacks, before the next retry poll.
        // Keep newer answers behind this peer's pending replies until then.
        err_t result = has_deferred_reply(m) ? ERR_INPROGRESS :
                       lab_mdns_resolve(pcb_lan, ip_2_ip6(&dst));
        if (result == ERR_INPROGRESS && deferred_count < TX_PENDING) {
            deferred[deferred_count++] = m;
            atomic_store(&waiting, true);
            return;
        }
        if (result != ERR_OK) {
            finish_tx(m, false);
            return;
        }
    }
    struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, m->len, PBUF_RAM);
    // Neighbor resolution, allocation or copying may cross the deadline.
    // Keep the wildcard receive binding but send from the session's
    // validated address even if another link-local becomes preferred.
    bool ok = p && pbuf_take(p, m->data, m->len) == ERR_OK && socket_usable() &&
              (!limit || (uint32_t)(sys_now() - m->created) < limit) &&
              udp_sendto_if_src(pcb, p, &dst, m->port, pcb_lan, netif_ip_addr6(pcb_lan, 0)) == ERR_OK;
    if (p) pbuf_free(p);
    finish_tx(m, ok);
}

static void retry_unicast(void *arg)
{
    (void)arg;
    atomic_store(&retry_pending, false);
    atomic_store(&waiting, false);
    unsigned count = deferred_count;
    deferred_count = 0;
    // transmit can reappend only the current entry, never overwrite a later one.
    for (unsigned i = 0; i < count; ++i) transmit(deferred[i]);
}

static void inspect(void *arg)
{
    (void)arg;
    atomic_store(&inspect_pending, false);
    if (!socket_usable()) return;
    uint8_t now[LAB_MDNS_MAX_ADDRESSES][16];
    uint16_t count = collect_addresses(pcb_lan, now);
    if (memo_valid && count == memo_count && (!count || !memcmp(now, memo, (size_t)count * 16))) return;
    publish_snapshot(pcb_session, pcb_epoch, now, count);
    if (count) memcpy(memo, now, (size_t)count * 16);
    memo_count = count;
    memo_valid = true;
}

// ---- OT lock ----
static void request_sync(void)
{
    unsigned posted = atomic_load(&want);
    unsigned outstanding = atomic_load(&sync_outstanding);
    if (outstanding >= 2 || (outstanding && posted == last_posted)) return;
    atomic_fetch_add(&sync_outstanding, 1);
    if (tcpip_try_callback(reconcile, (void *)(uintptr_t)posted) == ERR_OK) {
        last_posted = posted;
    } else {
        atomic_fetch_sub(&sync_outstanding, 1); // poll retries
    }
}

static bool request_inspect(void)
{
    if (atomic_exchange(&inspect_pending, true)) return false;
    if (tcpip_try_callback(inspect, NULL) == ERR_OK) return true;
    atomic_store(&inspect_pending, false);
    return false;
}

static bool backend_open(uint32_t ifindex)
{
    if (!bound_lan || !ifindex || ifindex != bound_index) return false;
    // This is the OT-side ring consumer. Release old capacity before a
    // replacement socket can receive its first reply. An enqueue already
    // in flight on lwIP still goes through the session check in poll.
    for (unsigned i = 0; i < RING; ++i) {
        struct event *e = pop();
        if (!e) break;
        free(e);
        atomic_fetch_add(&n_stale, 1);
    }
    if (!++last_session) ++last_session;
    open_session = last_session;
    open_epoch = lab_link_epoch();
    open_discovery = lab_discovery_epoch();
    addresses_session = 0;
    delivered_count = 0;
    inspect_ticks = 0;
    atomic_store(&want_lan, bound_lan);
    atomic_store(&want_index, bound_index);
    atomic_store(&want_epoch, open_epoch);
    atomic_store(&want_discovery, open_discovery);
    if (bound_pinned)
        for (unsigned i = 0; i < sizeof(bound_address); i++)
            atomic_store(&want_address[i], bound_address[i]);
    atomic_store(&want_pinned, bound_pinned);
    atomic_store(&want_started, sys_now());
    atomic_store(&want, open_session);
    // The socket is created on the TCP/IP thread. A failure there is
    // reported through `failed` and stops mDNS from the next poll.
    request_sync();
    return true;
}

static void backend_close(void)
{
    open_session = 0;
    addresses_session = 0;
    delivered_count = 0;
    inspect_ticks = 0;
    atomic_store(&want, 0);
    request_sync();
}

static bool session_current(void)
{
    // Sample time first so a timely completion racing this poll is visible.
    return open_session && epochs_current(open_epoch, open_discovery) &&
           (!open_expired() || atomic_load(&applied) == open_session) &&
           atomic_load(&failed) != open_session;
}

static bool backend_send(const uint8_t dst[16], uint16_t port, uint32_t ifindex, const uint8_t *data, uint16_t len)
{
    struct tx *m = NULL;
    bool probe = dst && dst[0] == 0xff && data && len >= LAB_MDNS_MIN_MESSAGE && lab_mdns_probe(data);
    if ((!probe || atomic_load(&applied) == open_session) &&
        session_current() && ifindex == bound_index && dst && data && port &&
        len >= LAB_MDNS_MIN_MESSAGE && len <= LAB_MDNS_MAX_MESSAGE &&
        atomic_load(&tx_pending) < TX_PENDING)
        m = malloc(sizeof(*m) + len);
    if (m) {
        m->created = sys_now();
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

static const struct lab_mdns_backend backend = {backend_open, backend_close, backend_send, session_current};

static bool bind_interface(struct netif *lan, uint32_t index, const uint8_t *address)
{
    if (!lan || !index) {
        if (!lab_srp_mdns_bind(NULL, 0)) return false;
        bound_lan = NULL;
        bound_index = 0;
        bound_pinned = false;
        return true;
    }
    if (index > UINT8_MAX) return false; // lwIP netif indexes are 8 bit
    // Repeated start on the same interface, possibly while listening.
    if ((lan != bound_lan || index != bound_index) && !lab_srp_mdns_bind(&backend, index)) return false;
    bound_lan = lan;
    bound_index = index;
    bound_pinned = address != NULL;
    if (address) memcpy(bound_address, address, sizeof(bound_address));
    return true;
}

bool lab_mdns_lwip_bind(struct netif *lan, uint32_t index)
{
    return bind_interface(lan, index, NULL);
}

bool lab_mdns_lwip_bind_auto(struct netif *lan, uint32_t index, const uint8_t address[16])
{
    return lan && index && address && bind_interface(lan, index, address);
}

void lab_mdns_lwip_poll(otInstance *ot)
{
    if (!ot) return;
    // A TX callback may already have closed the socket and cleared open_session.
    lab_srp_mdns_finish_stop(ot);
    unsigned session = open_session;
    if (session && (!session_current() || !lab_srp_owned(ot))) {
        atomic_fetch_add(&n_stops, 1);
        // The interface has no usable address for the records any more.
        lab_srp_mdns_addresses(ot, bound_index, NULL, 0);
        lab_srp_mdns_stop(ot);
        // The binding can refuse the stop when it no longer owns mDNS.
        // Close this side regardless: nothing is sent or delivered until
        // OpenThread closes and the lab starts mDNS again.
        if (open_session == session) backend_close();
    }
    const struct addr_snapshot *snap = consume_snapshot();
    if (snap) {
        if (!session_current() || snap->session != open_session || snap->epoch != open_epoch) {
            atomic_fetch_add(&n_stale, 1);
        } else if (addresses_session != snap->session || snap->count != delivered_count ||
                   (snap->count && memcmp(snap->addrs, delivered, (size_t)snap->count * 16) != 0)) {
            lab_srp_mdns_addresses(ot, bound_index, snap->count ? snap->addrs : NULL, snap->count);
            if (open_session == snap->session) {
                addresses_session = snap->session;
                delivered_count = snap->count;
                if (snap->count) memcpy(delivered, snap->addrs, (size_t)snap->count * 16);
                inspect_ticks = 0;
            }
        }
    }
    // Setup can publish the first snapshot and enqueue a packet just
    // after consume_snapshot(). Keep it queued for the next poll.
    for (unsigned i = 0; i < RING && addresses_session == open_session; i++) {
        struct event *e = pop();
        if (!e) break;
        if (!session_current() || e->session != open_session || e->epoch != open_epoch) {
            atomic_fetch_add(&n_stale, 1);
        } else {
            lab_srp_mdns_rx(ot, bound_index, e->src, e->port, e->unicast, e->data, e->len);
        }
        free(e);
    }
    if (atomic_load(&applied) != atomic_load(&want)) {
        request_sync();
    } else if (session_current()) {
        if (atomic_load(&waiting) && !atomic_exchange(&retry_pending, true) &&
            tcpip_try_callback(retry_unicast, NULL) != ERR_OK)
            atomic_store(&retry_pending, false);
        if (addresses_session != open_session) {
            inspect_ticks = 0;
            request_inspect();
        } else if (++inspect_ticks >= INSPECT_TICKS) {
            if (request_inspect()) inspect_ticks = 0;
            else inspect_ticks = INSPECT_TICKS;
        }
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

bool lab_mdns_lwip_released(void)
{
    // Only the OT lock holder can post new work. Check outstanding work
    // first: applied can still be zero inside the first bind or MLD join.
    return !open_session && !atomic_load(&want) && !atomic_load(&sync_outstanding) && !atomic_load(&applied);
}

void lab_mdns_lwip_status(void)
{
    bool released = lab_mdns_lwip_released();
    // The PCB can still be bound after a link or route change has fenced
    // traffic, before the worker gets its next chance to close it.
    bool ready = atomic_load(&applied) == open_session && atomic_load(&want) == open_session &&
                 session_current();
    struct lab_mdns_lwip_stats s = lab_mdns_lwip_stats();
    printf("mdns_lwip bound=%d open=%d socket=%d opened=%u open_failed=%u tx=%u tx_dropped=%u rx=%u "
           "rx_dropped=%u stale=%u stops=%u released=%d\n",
           bound_lan != NULL, open_session != 0, ready,
           (unsigned)s.opened, (unsigned)s.open_failed, (unsigned)s.tx, (unsigned)s.tx_dropped,
           (unsigned)s.rx, (unsigned)s.rx_dropped, (unsigned)s.stale, (unsigned)s.stops, released);
}
