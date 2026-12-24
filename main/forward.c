#include "forward.h"
#include "nd.h"
#include "policy.h"
#ifdef LAB_BTMF
#include "group.h"
#include "btmf.h"
#endif

#include <stdatomic.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include "lwip/netif.h"
#include "lwip/ip.h"
#include "lwip/ip6.h"
#include "lwip/inet_chksum.h"
#include "lwip/sys.h"
#ifdef ESP_PLATFORM
#include "esp_timer.h"
#endif
#include "lwip_default_hooks.h"

#if !LWIP_IPV6_FORWARD || defined(CONFIG_OPENTHREAD_BORDER_ROUTER)
#error "This target requires lwIP forwarding without the IDF BR library"
#endif

static struct netif *lan, *mesh;
static void watch_endpoints(void);
static atomic_bool enabled;
// Only an intentional stop advances by one. Other transitions invalidate
// the TCP/IP thread's observation, including a disable without a new route.
static atomic_uint forwarding_epoch, stop_session;
static atomic_ullong stop_us;
#ifdef LAB_MLD
static atomic_uint disable_epoch;
#endif
static atomic_uint requests, replies, denied, reverse_requests, reverse_replies;
static atomic_uint service_requests, service_replies, service_errors, service_unreachable;

// Only lwIP touches these slots. The console invalidates them by changing
// the grant epoch. Return packets never extend a wired client's window.
enum { CLIENT_SLOTS = 8, CLIENT_MS = 30000, REPORT_MS = 300000, MAX_PENDING_ERRORS = 2 };
struct pending_error {
    uint64_t since;
    uint8_t signature[4]; // UDP length and checksum in wire order
};
struct client {
    uint8_t peer[16];
    uint16_t port;
    struct pending_error quotes[MAX_PENDING_ERRORS]; // oldest first
    uint8_t pending_errors;
    uint64_t since;
};
static struct client clients[CLIENT_SLOTS];
static unsigned client_epoch;

enum client_action { UDP_REQUEST, TCP_REQUEST, SERVICE_REPLY, PORT_ERROR };

static uint64_t service_time(void)
{
#ifdef ESP_PLATFORM
    return (uint64_t)esp_timer_get_time() / 1000;
#else
    return sys_now();
#endif
}

static bool client_allowed(const uint8_t *peer, const uint8_t *p, unsigned epoch, enum client_action action)
{
    uint64_t now = service_time();
    if (epoch != client_epoch) {
        memset(clients, 0, sizeof(clients));
        client_epoch = epoch;
    }
    uint16_t port = (uint16_t)((p[0] << 8) | p[1]);
    struct client *slot = NULL;
    unsigned pending = 0;
    // Reports extend the client window only. ICMP quotes still expire after 30s.
    unsigned window = lab_service_reports_enabled() ? REPORT_MS : CLIENT_MS;
    for (size_t i = 0; i < CLIENT_SLOTS; i++) {
        struct client *c = &clients[i];
        if (!c->port || now - c->since >= window) {
            slot = c;
        } else if (c->port == port && !memcmp(c->peer, peer, 16)) {
            if (action == SERVICE_REPLY) return true;
            if (action == PORT_ERROR) {
                for (unsigned j = 0; j < c->pending_errors; j++) {
                    // New traffic refreshes the pair, never an older quote.
                    const struct pending_error *quote = &c->quotes[j];
                    if (now - quote->since >= CLIENT_MS || memcmp(quote->signature, p + 4, 4))
                        continue;
                    c->pending_errors--;
                    if (j < c->pending_errors)
                        memmove(c->quotes + j, c->quotes + j + 1,
                                (c->pending_errors - j) * sizeof(c->quotes[0]));
                    return true;
                }
                return false;
            }
            pending = c->pending_errors;
            slot = c;
            break;
        }
    }
    if (action == SERVICE_REPLY || action == PORT_ERROR || !slot) return false;
    if (action == UDP_REQUEST) {
        if (pending == MAX_PENDING_ERRORS) {
            pending--;
            memmove(slot->quotes, slot->quotes + 1, pending * sizeof(slot->quotes[0]));
        }
        slot->quotes[pending].since = now;
        memcpy(slot->quotes[pending++].signature, p + 4, 4);
    }
    slot->pending_errors = pending;
    memcpy(slot->peer, peer, 16);
    slot->port = port;
    slot->since = now;
    return true;
}

// Short ingress FIFO for a promoted router with no Thread neighbor yet.
// Copy only validated requests, never pin Ethernet RX buffers. The OT
// callback publishes a token, all packet ownership stays on the TCP/IP task.
static atomic_uint promotion;
static atomic_uint enqueued, reinjected, expired_count, cancelled, full, no_memory, max_wait_ms;

struct lab_hold_stats lab_hold_stats(void)
{
    return (struct lab_hold_stats){
        .enqueued = atomic_load(&enqueued), .reinjected = atomic_load(&reinjected),
        .expired = atomic_load(&expired_count), .cancelled = atomic_load(&cancelled),
        .full = atomic_load(&full), .no_memory = atomic_load(&no_memory),
        .max_wait_ms = atomic_load(&max_wait_ms),
    };
}

static unsigned handled, queued_token, queued_session, queued_revision, queued;
struct held_packet {
    struct pbuf *packet;
    uint32_t since;
};
enum { HOLD_CAPACITY = 4, HOLD_MS = 3000 };
static struct held_packet held[HOLD_CAPACITY];

static void prune_hold(unsigned token, uint32_t now)
{
    unsigned removed = 0;
    while (removed < queued) {
        bool stale = queued_token != token || queued_session != lab_generation() ||
                     queued_revision != lab_prefix_revision();
        if (!stale && now - held[removed].since < HOLD_MS) break;
        atomic_fetch_add(stale ? &cancelled : &expired_count, 1);
        pbuf_free(held[removed++].packet);
    }
    if (removed) {
        atomic_fetch_add(&denied, removed);
        queued -= removed;
        memmove(held, held + removed, queued * sizeof(*held));
    }
}

void lab_hold_transit(void)
{
    atomic_fetch_add(&promotion, 1);
}

unsigned lab_hold_token(void)
{
    return atomic_load(&promotion);
}

void lab_finish_hold(unsigned token, uint64_t deliver_before_ms)
{
    if (token != lab_hold_token() || token == handled) return;
    handled = token;
    unsigned count = queued;
    struct held_packet batch[HOLD_CAPACITY];
    memcpy(batch, held, sizeof(held));
    memset(held, 0, sizeof(held));
    queued = 0;
    for (unsigned i = 0; i < count; i++) {
        struct pbuf *p = batch[i].packet;
        uint32_t age = sys_now() - batch[i].since;
        bool stale = !deliver_before_ms || service_time() >= deliver_before_ms ||
                     token != lab_hold_token() || token != queued_token ||
                     queued_session != lab_generation() || queued_revision != lab_prefix_revision() ||
                     !lab_enabled();
        if (!stale && age < HOLD_MS) {
            // Single writer on the TCP/IP thread.
            if (age > atomic_load(&max_wait_ms)) atomic_store(&max_wait_ms, age);
            atomic_fetch_add(&reinjected, 1);
            // Re-enter the input path for fresh prefix, link and hop checks.
            ip6_input(p, lan);
        } else {
            atomic_fetch_add(stale ? &cancelled : &expired_count, 1);
            atomic_fetch_add(&denied, 1);
            pbuf_free(p);
        }
    }
}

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
#ifdef LAB_USB_RECOVERY
    if (!lab_usb_available()) return false;
#endif
    return atomic_load(&enabled);
}

void lab_enable(void)
{
    atomic_fetch_add(&forwarding_epoch, 2);
    atomic_store(&enabled, true);
}

static uint64_t trace_time_us(void)
{
#ifdef ESP_PLATFORM
    return esp_timer_get_time();
#else
    return (uint64_t)sys_now() * 1000;
#endif
}

static void disable_forwarding(bool intentional)
{
    if (intentional) {
        atomic_store(&stop_session, lab_generation());
        atomic_store(&stop_us, trace_time_us());
    }
    atomic_fetch_add(&forwarding_epoch, intentional ? 1 : 2);
    atomic_store(&enabled, false);
#ifdef LAB_BTMF
    lab_group_revoke();
#endif
#ifdef LAB_MLD
    atomic_fetch_add(&disable_epoch, 1);
#endif
    lab_reverse_off();
    lab_service_off();
}

void lab_disable(void)
{
    disable_forwarding(false);
}

void lab_stop_forwarding(void)
{
    disable_forwarding(lab_enabled());
}

static bool ready(const struct netif *n)
{
    return n && netif_is_up(n) && netif_is_link_up(n);
}

void lab_stats(void)
{
    printf("lab enabled=%u requests=%u replies=%u denied=%u\n",
           (unsigned)lab_enabled(), atomic_load(&requests),
           atomic_load(&replies), atomic_load(&denied));
    printf("manual_reverse_echo=%d reverse_requests=%u reverse_replies=%u\n",
           lab_reverse_enabled(), atomic_load(&reverse_requests), atomic_load(&reverse_replies));
    printf("auto_reverse_echo=%d\n", lab_pair_enabled());
    uint8_t proto = 0;
    uint16_t port = 0;
    int service = lab_service_enabled(&proto, &port);
    char selected[12] = "off";
    if (service) snprintf(selected, sizeof(selected), "%s/%u", proto == SERVICE_TCP ? "tcp" : "udp",
                          (unsigned)port);
    printf("manual_service=%s service_requests=%u service_replies=%u service_errors=%u service_unreachable=%u\n", selected,
           atomic_load(&service_requests), atomic_load(&service_replies), atomic_load(&service_errors),
           atomic_load(&service_unreachable));
    struct lab_matter_stats matter = lab_matter_stats(service_time());
    printf("auto_matter=%d\n", matter.remaining_ms != 0);
    printf("matter_grants=%u matter_remaining_ms=%u matter_peers=%u\n",
           matter.grants, matter.remaining_ms, matter.peers);
    printf("manual_service_reports=%d\n", lab_service_reports_enabled());
    struct lab_hold_stats h = lab_hold_stats();
    printf("election promotions=%u enqueued=%u reinjected=%u expired=%u cancelled=%u "
           "full=%u no_memory=%u max_wait_ms=%u\n", lab_hold_token(), h.enqueued, h.reinjected,
           h.expired, h.cancelled, h.full, h.no_memory, h.max_wait_ms);
}

// lwIP calls both hooks on its own TCP/IP thread. Never take the OT lock here.
struct netif *lwip_hook_ip6_route(const ip6_addr_t *src, const ip6_addr_t *dest)
{
    (void)src;
    if (!lab_enabled()) return NULL;
    switch (lab_route(dest->addr)) {
    case ETHERNET: return ready(lan) ? lan : NULL;
    case THREAD: return ready(mesh) ? mesh : NULL;
    default: return NULL;
    }
}

#ifdef LAB_MLD
#include "mld.h"

static struct mcast_tracker listeners;
static struct mld_snooper snooper;
static bool observing;
static unsigned observation_session, observation_epoch, rejected;

static uint64_t observe_time(void)
{
#ifdef ESP_PLATFORM
    return (uint64_t)esp_timer_get_time() / 1000;
#else
    return sys_now();
#endif
}

#ifdef LAB_BBR
#include "listener_exchange.h"

static struct listener_exchange exchange = LISTENER_EXCHANGE_INIT;
static struct listener_snapshot_rx receiver;
static atomic_uint monitor; // odd while enabled, changes on every stop and restart
static unsigned receiver_session;

unsigned lab_mld_session(void)
{
    unsigned session = atomic_load(&monitor);
    return (session & 1) ? session : 0;
}

bool lab_mld_post(unsigned session, const uint8_t *frame, size_t len)
{
    if (!session || session != lab_mld_session()) return false;
#ifdef LAB_BTMF
    // A later primary frame can supersede an unconsumed loss marker.
    if (lab_btmf_primary() &&
        (!frame || len < LISTENER_SNAPSHOT_HEADER_LEN || frame[5] != LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE)) {
        unsigned next = session + 2;
        if (!atomic_compare_exchange_strong(&monitor, &session, next)) return false;
        session = next;
    }
#endif
    if (listener_exchange_post(&exchange, frame, len, session)) return true;
    // Even a lost demotion must invalidate the previous table. A new
    // capture can recover, but the old queued frame no longer qualifies.
    atomic_compare_exchange_strong(&monitor, &session, session + 2);
    return false;
}
#endif

static void observation_stop(void)
{
#ifdef LAB_BBR
    if (observing) atomic_fetch_add(&monitor, 1);
#endif
#ifdef LAB_BTMF
    group_close(&listeners, lan);
#endif
    observing = false;
    memset(&listeners, 0, sizeof(listeners));
    memset(&snooper, 0, sizeof(snooper));
}

static bool observation_active(void)
{
    if (observing && (!lab_enabled() || !ready(lan) || observation_session != lab_generation() ||
                      observation_epoch != atomic_load(&disable_epoch))) {
        observation_stop();
    }
    return observing;
}

#ifdef LAB_BBR
#ifdef LAB_BTMF
uint64_t lab_group_now(void) { return observe_time(); }

static unsigned observed_primary;
static struct group_context group_context(void)
{
    return (struct group_context){lan, mesh, &listeners, &receiver, observed_primary,
                                  receiver_session, observation_session, observe_time()};
}
#endif

void lab_mld_service(void *arg)
{
    (void)arg;
    static uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    if (!observation_active()) return;
#ifdef LAB_BTMF
    unsigned primary = lab_btmf_primary();
    if (observed_primary != primary) {
        observed_primary = primary;
        atomic_fetch_add(&monitor, 2); // require a capture from this primary epoch
        // group_sync closes the old grant and can preserve a pending
        // standby request across exactly this transition.
    }
#endif
    unsigned tag = 0;
    size_t len = listener_exchange_take(&exchange, frame, sizeof(frame), &tag);
    uint64_t now = observe_time();
    unsigned session = lab_mld_session();
    if (session != receiver_session) {
        listener_snapshot_stop(&receiver, &listeners, now);
        receiver_session = session;
    }
    listener_snapshot_service(&receiver, &listeners, frame, tag == session ? len : 0, now, NULL);
#ifdef LAB_BTMF
    struct group_context c = group_context();
    group_sync(&c, NULL);
#endif
}
#endif

#ifdef LAB_BTMF
void lab_group_control(void *arg)
{
    watch_endpoints();
    lab_mld_service(NULL);
    struct group_context c = group_context();
    if (!observation_active()) c.primary = 0;
    group_sync(&c, arg);
}
#endif

void lab_mld_control(void *arg)
{
    struct lab_mld_snapshot *s = arg;
    if (s->action == LAB_MLD_STOP) {
        observation_stop();
    } else if (s->action == LAB_MLD_START && !observation_active()) {
        struct mld_config cfg = mld_config_default();
        cfg.passive = true;
#ifdef LAB_BTMF
        cfg.strict_asm = true;
#endif
        rejected = 0;
        observation_epoch = atomic_load(&disable_epoch);
        observation_session = lab_generation();
        observing = lab_enabled() && ready(lan) &&
                    mcast_tracker_init(&listeners, NULL) == MCAST_OK && mld_init(&snooper, &cfg) == MLD_OK;
#ifdef LAB_BBR
        if (observing) {
            listener_snapshot_rx_init(&receiver, NULL);
            receiver_session = atomic_fetch_add(&monitor, 1) + 1;
        }
#endif
    }
#ifdef LAB_BBR
    lab_mld_service(NULL);
#endif
    *s = (struct lab_mld_snapshot){.active = observation_active()};
    if (!s->active) return;
#ifdef LAB_BTMF
    s->forwarding = lab_group_token() != 0;
#endif
    uint64_t now = observe_time();
    mcast_prune(&listeners, now);
    s->listeners = mcast_active_count(&listeners, MCAST_LINK_ETHERNET, now);
#ifdef LAB_BBR
    s->thread_live = listener_snapshot_is_live(&receiver);
    s->thread_groups = mcast_active_count(&listeners, MCAST_LINK_THREAD, now);
    s->applied = receiver.stats.applied;
    s->role_lost = receiver.stats.role_lost;
    s->aged_out = receiver.stats.aged_out;
    s->incomplete = receiver.stats.overflow + receiver.stats.tracker_full;
#endif
    s->packets = snooper.stats.packets_accepted;
    s->joins = snooper.stats.joins_applied;
    s->leaves = snooper.stats.leaves_seen;
    s->full = snooper.stats.tracker_full;
    s->queries = snooper.stats.queries_seen;
    s->querier = snooper.has_querier && now - snooper.querier_last_seen_ms < snooper.cfg.membership_ttl_ms;
    s->rejected = rejected;
}

static void observe_report(struct pbuf *p)
{
    static uint8_t packet[MLD_MAX_PACKET_LEN];
#ifdef LAB_BTMF
    // A looped-back local join cannot grant reverse forwarding.
    uint8_t src[16];
    if (pbuf_copy_partial(p, src, sizeof(src), 8) != sizeof(src) ||
        !memcmp(src, netif_ip6_addr(lan, 0)->addr, 16)) return;
#endif
    if (!observation_active()) return;
    if (p->tot_len > sizeof(packet) || pbuf_copy_partial(p, packet, p->tot_len, 0) != p->tot_len ||
        mld_process_packet(&snooper, &listeners, MCAST_LINK_ETHERNET, packet, p->tot_len,
                           observe_time(), NULL) != MLD_OK) rejected++;
}
#endif

static bool local_destination(struct netif *in, const uint8_t *dst)
{
    // lwIP does not forward multicast or link-local destinations. Leave
    // most neighbor discovery and all tentative addresses to lwIP.
    if (dst[0] == 0xff || (dst[0] == 0xfe && (dst[1] & 0xc0) == 0x80))
        return true;
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++) {
        if (ip6_addr_isvalid(netif_ip6_addr_state(in, i)) &&
            memcmp(dst, netif_ip6_addr(in, i)->addr, 16) == 0)
            return true;
    }
    return false;
}

// All accesses, including installing and restoring the output callback,
// run on the TCP/IP thread. Keep the serial console out of the packet path.
static struct lab_peer_trace trace;
static unsigned trace_session;
static netif_output_ip6_fn peer_output;

static uint64_t trace_bit(const uint8_t h[48], unsigned size, bool reply)
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != (reply ? 129 : 128) || h[41] ||
        memcmp(h + 8, reply ? trace.peer : trace.host, 16) ||
        memcmp(h + 24, reply ? trace.host : trace.peer, 16)) return 0;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned len = (unsigned)h[4] << 8 | h[5];
    if (!trace.received && !reply) {
        trace.identifier = id;
        trace.payload = len >= 8 ? len - 8 : 0;
    }
    if (id != trace.identifier || seq >= 64 || size != 40 + len ||
        (len != 16 && len != 1240) || len != trace.payload + 8u) {
        trace.conflict = true;
        return 0;
    }
    return UINT64_C(1) << seq;
}

static err_t traced_output(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    uint8_t h[48];
    uint64_t bit = pbuf_copy_partial(p, h, sizeof(h), 0) == sizeof(h) ?
                   trace_bit(h, p->tot_len, true) : 0;
    err_t result = peer_output(out, p, dst);
    if (bit) {
        if (!(trace.received & bit) || ((trace.accepted | trace.failed) & bit)) trace.conflict = true;
        if (result == ERR_OK) trace.accepted |= bit;
        else trace.failed |= bit;
    }
    return result;
}

void lab_peer_control(void *arg)
{
    struct lab_peer_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (peer_output || !ready(mesh) || !mesh->output_ip6 || lab_enabled() ||
            !lab_unicast_endpoint(request->host) || !lab_unicast_endpoint(request->peer) ||
            !memcmp(request->host, request->peer, 8) || local_destination(mesh, request->host) ||
            !local_destination(mesh, request->peer)) return;
        memset(&trace, 0, sizeof(trace));
        memcpy(trace.host, request->host, 16);
        memcpy(trace.peer, request->peer, 16);
        trace_session = lab_generation();
        peer_output = mesh->output_ip6;
        mesh->output_ip6 = traced_output;
    } else {
        if (!peer_output) return;
        if (mesh->output_ip6 == traced_output) mesh->output_ip6 = peer_output;
        else trace.conflict = true;
        peer_output = NULL;
        if (trace_session != lab_generation() || !ready(mesh) || lab_enabled() ||
            !local_destination(mesh, trace.peer)) trace.conflict = true;
        *request = trace;
        memset(&trace, 0, sizeof(trace));
    }
    request->ok = true;
}

static bool remote_endpoint(const uint8_t address[16])
{
    return !local_destination(lan, address) && !local_destination(mesh, address);
}

void lab_pair_control(void *arg)
{
    watch_endpoints();
    struct lab_pair *pair = arg;
    lab_reverse_off();
    pair->accepted = pair->discovery == lab_discovery_epoch() &&
                     lab_enabled() && ready(lan) && ready(mesh) &&
                     remote_endpoint(pair->host) && remote_endpoint(pair->peer) &&
                     lab_pair_arm(pair->session, pair->host, pair->peer);
}

static struct lab_admit_trace admissions;
static struct lab_return_trace returns;

static void endpoint_address_changed(struct netif *n, netif_nsc_reason_t reason,
                                   const netif_ext_callback_args_t *args)
{
    if (n != lan && n != mesh) return;
    int index;
    if (reason == LWIP_NSC_IPV6_SET) index = args->ipv6_set.addr_index;
    else if (reason == LWIP_NSC_IPV6_ADDR_STATE_CHANGED) index = args->ipv6_addr_state_changed.addr_index;
    else return;
    if (!ip6_addr_isvalid(netif_ip6_addr_state(n, index))) return;
    const uint8_t *address = (const uint8_t *)netif_ip6_addr(n, index)->addr;
    if (returns.start && (!memcmp(address, returns.host, 16) || !memcmp(address, returns.peer, 16)))
        returns.conflict = true;
    if (admissions.start && (!memcmp(address, admissions.host, 16) ||
        !memcmp(address, admissions.peer[0], 16) || !memcmp(address, admissions.peer[1], 16)))
        admissions.conflict = true;
    lab_policy_local_address(address);
#ifdef LAB_BTMF
    lab_group_local_address(address);
#endif
}

static void watch_endpoints(void)
{
    // Register once on the TCP/IP thread. The bound netifs live until reboot.
    static netif_ext_callback_t changes;
    static bool watching;
    if (!watching) {
        netif_add_ext_callback(&changes, endpoint_address_changed);
        watching = true;
    }
}

void lab_matter_control(void *arg)
{
    watch_endpoints();
    struct lab_matter *pin = arg;
    lab_service_off();
    pin->accepted = pin->discovery == lab_discovery_epoch() &&
                    lab_enabled() && ready(lan) && ready(mesh) &&
                    remote_endpoint(pin->host) && remote_endpoint(pin->peer) &&
                    (!pin->dual || remote_endpoint(pin->second)) &&
                    lab_matter_arm_peers(pin->session, pin->host, pin->client_port, pin->peer,
                                         pin->dual ? pin->second : NULL, service_time());
}

static bool valid_checksum(struct pbuf *p, const uint8_t h[48])
{
    unsigned len = ((unsigned)h[4] << 8) | h[5];
    if (p->len < 40 || p->tot_len != 40 + len) return false;
    // Borrow the chain without moving the original IPv6 header.
    struct pbuf view = *p;
    view.payload = (uint8_t *)view.payload + 40;
    view.len -= 40;
    view.tot_len -= 40;
    ip6_addr_t src = {0}, dst = {0};
    memcpy(src.addr, h + 8, 16);
    memcpy(dst.addr, h + 24, 16);
    return ip6_chksum_pseudo(&view, h[6], len, &src, &dst) == 0;
}

// This observer never moves a packet or changes the admission decision.
// Pin the path even across withdrawal and reinstallation of the same /64.
enum { ADMIT_WINDOW_US = 90000000 };
static unsigned admit_epoch, admit_session, admit_revision, admit_discovery, admit_link;
static uint64_t admit_start_us;

static bool admit_path(const struct lab_admit_trace *t)
{
    if (!lab_enabled() || !lab_auto_ready() || !ready(lan) || !ready(mesh) ||
        !lab_unicast_endpoint(t->host) || !remote_endpoint(t->host) ||
        lab_route(t->host) != ETHERNET || !memcmp(t->peer[0], t->peer[1], 16)) return false;
    for (unsigned i = 0; i < 2; ++i) {
        if (!lab_unicast_endpoint(t->peer[i]) || !remote_endpoint(t->peer[i]) ||
            lab_route(t->peer[i]) != THREAD) return false;
    }
    return admit_epoch == atomic_load(&forwarding_epoch) && admit_session == lab_generation() &&
           admit_revision == lab_prefix_revision() && admit_discovery == lab_discovery_epoch() &&
           admit_link == lab_link_epoch();
}

void lab_admit_control(void *arg)
{
    struct lab_admit_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (admissions.start || queued) return;
        admit_epoch = atomic_load(&forwarding_epoch);
        admit_session = lab_generation();
        admit_revision = lab_prefix_revision();
        admit_discovery = lab_discovery_epoch();
        admit_link = lab_link_epoch();
        if (!admit_path(request)) return;
        watch_endpoints();
        admissions = (struct lab_admit_trace){.start = true};
        memcpy(admissions.host, request->host, sizeof(admissions.host));
        memcpy(admissions.peer, request->peer, sizeof(admissions.peer));
        admit_start_us = trace_time_us();
    } else {
        if (!admissions.start) return;
        uint64_t elapsed = trace_time_us() - admit_start_us;
        admissions.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (queued || elapsed > ADMIT_WINDOW_US || !admit_path(&admissions)) admissions.conflict = true;
        *request = admissions;
        request->start = false;
        memset(&admissions, 0, sizeof(admissions));
    }
    request->ok = true;
}

static void observe_admission(struct pbuf *p, const uint8_t h[48])
{
    if (admissions.conflict || memcmp(h + 8, admissions.host, 16)) return;
    unsigned i = memcmp(h + 24, admissions.peer[0], 16) != 0;
    if (i && memcmp(h + 24, admissions.peer[1], 16)) return;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (trace_time_us() - admit_start_us > ADMIT_WINDOW_US || !admit_path(&admissions) ||
        seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (admissions.admitted[i] && (admissions.identifier[i] != id || admissions.payload[i] != payload)) ||
        (admissions.admitted[i] & (UINT64_C(1) << seq))) {
        admissions.conflict = true;
        return;
    }
    admissions.identifier[i] = id;
    admissions.payload[i] = payload;
    admissions.admitted[i] |= UINT64_C(1) << seq;
}

// Observe one lab UDP flow before the service decision. A grant can
// change during the trace. A change to either route invalidates it.
static struct lab_report_trace reports;
static unsigned report_epoch, report_session, report_discovery;
static uint64_t report_start_us;
enum { REPORT_WINDOW_US = 30000000 };

static bool report_path(const struct lab_report_trace *t)
{
    return lab_enabled() && lab_auto_ready() && ready(lan) && ready(mesh) &&
           lab_unicast_endpoint(t->host) && lab_unicast_endpoint(t->peer) &&
           remote_endpoint(t->host) && remote_endpoint(t->peer) &&
           lab_route(t->host) == ETHERNET && lab_route(t->peer) == THREAD &&
           report_discovery == lab_discovery_epoch() && report_session == lab_generation() &&
           report_epoch == atomic_load(&forwarding_epoch);
}

void lab_report_control(void *arg)
{
    struct lab_report_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (reports.start) return;
        report_epoch = atomic_load(&forwarding_epoch);
        report_session = lab_generation();
        // Also catches withdrawal and reinstallation of identical prefixes.
        report_discovery = lab_discovery_epoch();
        if (!report_path(request)) return;
        reports = (struct lab_report_trace){.start = true};
        memcpy(reports.host, request->host, 16);
        memcpy(reports.peer, request->peer, 16);
        report_start_us = trace_time_us();
    } else {
        if (!reports.start) return;
        uint64_t elapsed = trace_time_us() - report_start_us;
        reports.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (elapsed > REPORT_WINDOW_US || !report_path(&reports)) reports.conflict = true;
        *request = reports;
        request->start = false;
        memset(&reports, 0, sizeof(reports));
    }
    request->ok = true;
}

static bool observe_report_udp(struct pbuf *p, const uint8_t h[48])
{
    if (h[6] != SERVICE_UDP || memcmp(h + 8, reports.peer, 16) || memcmp(h + 24, reports.host, 16) ||
        (h[40] << 8 | h[41]) != 5540 || (h[42] << 8 | h[43]) != 49153) return false;
    uint64_t elapsed = trace_time_us() - report_start_us;
    if (elapsed > REPORT_WINDOW_US || !report_path(&reports) || h[0] >> 4 != 6 || h[7] <= 1 ||
        p->tot_len > 1280 || (h[44] << 8 | h[45]) != p->tot_len - 40 ||
        !(h[46] | h[47]) || !valid_checksum(p, h) || reports.seen == UINT_MAX) {
        reports.conflict = true;
        return false;
    }
    if (!reports.seen) reports.first_us = (unsigned)elapsed;
    reports.seen++;
    return true;
}

// The console reaches these fields only through a TCP/IP callback. A
// request may have entered the other gateway, so learn the stream from
// the first rejected reply, independently of any Ethernet observations.
static struct lab_drop_trace drops;
static unsigned drop_session, drop_epoch;

void lab_drop_control(void *arg)
{
    struct lab_drop_trace *request = arg;
    request->ok = false;
    if (request->start) {
        unsigned epoch = atomic_load(&forwarding_epoch);
        unsigned session = lab_generation();
        if (drops.start || returns.start || peer_output || !lab_enabled() || !ready(lan) || !ready(mesh) ||
            !lab_unicast_endpoint(request->host) || !lab_unicast_endpoint(request->peer) ||
            !remote_endpoint(request->host) || !remote_endpoint(request->peer) ||
            lab_route(request->host) != ETHERNET || lab_route(request->peer) != THREAD ||
            epoch != atomic_load(&forwarding_epoch) || session != lab_generation()) return;
        drop_epoch = epoch;
        drop_session = session;
        drops = (struct lab_drop_trace){.start = true};
        memcpy(drops.host, request->host, 16);
        memcpy(drops.peer, request->peer, 16);
    } else {
        if (!drops.start) return;
        if (lab_enabled() || lab_generation() != drop_session + 1 ||
            atomic_load(&stop_session) != drop_session ||
            atomic_load(&forwarding_epoch) != drop_epoch + 1) drops.conflict = true;
        *request = drops;
        request->start = false;
        memset(&drops, 0, sizeof(drops));
    }
    request->ok = true;
}

static void observe_drop(struct pbuf *p, const uint8_t h[48])
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != 129 || h[41] ||
        memcmp(h + 8, drops.peer, 16) || memcmp(h + 24, drops.host, 16)) return;
    uint64_t delay = trace_time_us() - atomic_load(&stop_us);
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (atomic_load(&forwarding_epoch) != drop_epoch + 1 || delay > UINT_MAX ||
        h[7] <= 1 || seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (drops.rejected && (drops.identifier != id || drops.payload != payload)) ||
        (drops.rejected & (UINT64_C(1) << seq))) {
        drops.conflict = true;
        return;
    }
    if (!drops.rejected) {
        drops.identifier = id;
        drops.payload = payload;
        drops.first_seq = seq;
        drops.first_us = (unsigned)delay;
    }
    drops.rejected |= UINT64_C(1) << seq;
}

// The active return path may lose its routes without losing the link.
// Keep observing that gap, but never combine different prefix pairs.
// All access, including the temporary Ethernet hook, is on the TCP/IP thread.
static netif_output_ip6_fn return_output;
static unsigned return_session, return_epoch, return_link, return_revision;
static uint64_t return_start_us;

static bool return_current(void)
{
    return lab_enabled() && lab_automatic() && ready(lan) && ready(mesh) &&
           return_session == lab_generation() && return_epoch == atomic_load(&forwarding_epoch) &&
           return_link == lab_link_epoch() && return_revision == lab_prefix_revision() &&
           remote_endpoint(returns.host) && remote_endpoint(returns.peer);
}

static uint64_t return_bit(struct pbuf *p, const uint8_t h[48], bool ingress)
{
    if (h[0] >> 4 != 6 || h[6] != 58 || h[40] != 129 || h[41] ||
        memcmp(h + 8, returns.peer, 16) || memcmp(h + 24, returns.host, 16)) return 0;
    unsigned id = (unsigned)h[44] << 8 | h[45];
    unsigned seq = (unsigned)h[46] << 8 | h[47];
    unsigned payload = p->tot_len - 48;
    if (seq >= 64 || (payload != 8 && payload != 1232) || !valid_checksum(p, h) ||
        (ingress && h[7] <= 1) || !return_current() ||
        trace_time_us() - return_start_us > ADMIT_WINDOW_US ||
        (returns.seen && (returns.identifier != id || returns.payload != payload))) {
        returns.conflict = true;
        return 0;
    }
    uint64_t bit = UINT64_C(1) << seq;
    if (ingress) {
        if (returns.seen & bit) returns.conflict = true;
        returns.identifier = id;
        returns.payload = payload;
        returns.seen |= bit;
    } else if (!(returns.admitted & bit) || ((returns.accepted | returns.failed) & bit)) {
        returns.conflict = true;
    }
    return bit;
}

static err_t traced_return(struct netif *out, struct pbuf *p, const ip6_addr_t *dst)
{
    // Count only ip6_forward's submission. ND6 may invoke this callback
    // again with its own destination when a queued packet is released.
    if (ip_current_input_netif() != mesh || dst != ip6_current_dest_addr())
        return return_output(out, p, dst);
    uint8_t h[48];
    uint64_t bit = pbuf_copy_partial(p, h, sizeof(h), 0) == sizeof(h) ? return_bit(p, h, false) : 0;
    err_t result = return_output(out, p, dst);
    if (result == ERR_OK) returns.accepted |= bit;
    else returns.failed |= bit;
    return result;
}

void lab_return_control(void *arg)
{
    struct lab_return_trace *request = arg;
    request->ok = false;
    if (request->start) {
        if (return_output || drops.start || peer_output || !ready(lan) || !lan->output_ip6) return;
        return_session = lab_generation();
        return_epoch = atomic_load(&forwarding_epoch);
        return_link = lab_link_epoch();
        return_revision = lab_prefix_revision();
        returns = (struct lab_return_trace){0};
        memcpy(returns.host, request->host, 16);
        memcpy(returns.peer, request->peer, 16);
        if (!lab_unicast_endpoint(returns.host) || !lab_unicast_endpoint(returns.peer) ||
            !lab_auto_ready() || lab_route(returns.host) != ETHERNET ||
            lab_route(returns.peer) != THREAD || !return_current()) return;
        watch_endpoints();
        return_start_us = trace_time_us();
        returns.start = true;
        return_output = lan->output_ip6;
        lan->output_ip6 = traced_return;
    } else {
        if (!return_output) return;
        if (lan->output_ip6 == traced_return) lan->output_ip6 = return_output;
        else returns.conflict = true;
        return_output = NULL;
        uint64_t elapsed = trace_time_us() - return_start_us;
        returns.elapsed_us = elapsed > UINT_MAX ? UINT_MAX : (unsigned)elapsed;
        if (elapsed > ADMIT_WINDOW_US || !return_current()) returns.conflict = true;
        *request = returns;
        request->start = false;
        returns = (struct lab_return_trace){0};
    }
    request->ok = true;
}

// Only the selected UDP endpoint may report a closed port. The quote may
// stop after the UDP header, but cannot describe a packet above the mesh MTU.
static bool port_unreachable(struct pbuf *p, const uint8_t h[48], unsigned session)
{
    unsigned epoch = lab_service_epoch();
    unsigned len = ((unsigned)h[4] << 8) | h[5];
    uint8_t q[48];
    // ip6_chksum_pseudo sums the entire chain, so reject trailing bytes.
    if (h[0] >> 4 != 6 || h[7] <= 1 || h[41] != 4 || len < 56 || len > 1240 ||
        p->tot_len != 40 + len || p->len < 40 || !ready(mesh) || !ready(lan) ||
        (lan->mtu && 40 + len > lan->mtu) ||
        local_destination(mesh, h + 8) || local_destination(lan, h + 24) ||
        pbuf_copy_partial(p, q, sizeof(q), 48) != sizeof(q)) return false;

    unsigned original = 40u + ((unsigned)q[4] << 8) + q[5];
    if (q[6] != SERVICE_UDP || !q[7] || original > 1280 || original < len - 8 ||
        memcmp(q + 8, h + 24, 16) || memcmp(q + 24, h + 8, 16) ||
        service_route(ETHERNET, q, original, mesh->mtu) != THREAD) return false;

    return valid_checksum(p, h) &&
           client_allowed(q + 24, q + 40, epoch, PORT_ERROR) &&
           epoch == lab_service_epoch() && session == lab_generation();
}

int lwip_hook_ip6_input(struct pbuf *p, struct netif *in)
{
    uint8_t header[48];
    unsigned n = pbuf_copy_partial(p, header, sizeof(header), 0);
    // Match lwIP ingress before recording state or cloning a chain for election.
    if (p->len < 40 || n < 40) goto drop;
    if (local_destination(in, header + 24)) {
        if (peer_output && in == mesh && n == sizeof(header)) {
            uint64_t bit = trace_bit(header, p->tot_len, false);
            if (trace.received & bit) trace.conflict = true;
            trace.received |= bit;
        }
#ifdef LAB_MLD
        if (in == lan && header[24] == 0xff && header[6] == 0 && header[7] == 1)
            observe_report(p);
#ifdef LAB_BTMF
        if (header[24] == 0xff && header[25] == 0x35 && header[6] == SERVICE_UDP && lab_group_token()) {
            lab_mld_service(NULL);
            struct group_context c = group_context();
            group_forward(&c, in, p);
        }
#endif
#endif
        if (in == lan && n == sizeof(header) && header[6] == 58 && header[40] == 135 &&
            lab_enabled() && lab_auto_ready() && nd_router_dad(in, p, header)) {
            pbuf_free(p);
            return 1;
        }
        if (in == lan && receive_nd && header[6] == 58 && header[7] == 255)
            receive_nd(p);
        return 0;
    }
    if (n != sizeof(header)) goto drop;
    uint64_t returning = returns.start && in == mesh ? return_bit(p, header, true) : 0;
    bool observed = reports.start && in == mesh && observe_report_udp(p, header);
    if (!lab_enabled()) {
        if (drops.start && in == mesh) observe_drop(p, header);
        goto drop;
    }

    // Bind any queued packet to the policy used for its original lookup.
    // The Ethernet event task can advance the generation during ingress.
    unsigned session = lab_generation();
    enum link from = in == lan ? ETHERNET : in == mesh ? THREAD : OTHER;
    if (from == THREAD && header[6] == 58 && header[40] == 1) {
        if (!port_unreachable(p, header, session)) goto drop;
        atomic_fetch_add(&service_unreachable, 1);
        return 0;
    }
    // Only ICMPv6 echo uses the election queue. Ports overlap the type byte.
    bool service = header[6] != 58;
    unsigned epoch = service ? lab_service_epoch() : 0;
    unsigned mtu = mesh ? mesh->mtu : 0;
    bool matter = service && lab_matter_enabled(service_time());
    enum link to;
    if (matter) to = matter_route(from, header, p->tot_len, service_time());
    else if (service) to = service_route(from, header, p->tot_len, mtu);
    else to = echo_route(from, header, p->tot_len);
    if (to == OTHER) goto drop;
    if (service && header[6] == SERVICE_TCP) {
        // The TCP data offset and flags may lie in a later pbuf.
        uint8_t fields[2];
        if (pbuf_copy_partial(p, fields, sizeof(fields), 52) != sizeof(fields)) goto drop;
        unsigned size = (fields[0] >> 4) * 4u;
        if (size < 20 || size > ((unsigned)header[4] << 8) + header[5]) goto drop;
        // Only the wired client may initiate a TCP connection.
        if (from == THREAD && (fields[1] & 0x12) == 0x02) goto drop;
    }
    struct netif *out = to == THREAD ? mesh : lan;
    if (!ready(in) || !ready(out)) goto drop;
    // lwIP can deliver an ingress packet to another local interface. A
    // reply from this router would give the bench operator a false pass.
    if (local_destination(out, header + 24)) goto drop;
    // A reverse experiment must originate at a peer, never a router address.
    bool reverse = !service && ((from == THREAD && header[40] == 128) ||
                                (from == ETHERNET && header[40] == 129));
    // Service traffic must also originate at a peer, never a router address.
    if ((reverse || service) && local_destination(in, header + 8)) goto drop;

    unsigned token = lab_hold_token();
    if (!service && to == THREAD && header[40] == 128 && token != handled) {
        uint32_t now = sys_now();
        prune_hold(token, now);
        if (!queued) {
            queued_token = token;
            queued_session = session;
            queued_revision = lab_prefix_revision();
        }
        if (queued_token != token || queued_session != session || session != lab_generation() ||
            p->tot_len > 1280) goto drop;
        if (queued >= HOLD_CAPACITY) {
            atomic_fetch_add(&full, 1);
            goto drop;
        }
        struct pbuf *copy = pbuf_clone(PBUF_LINK, PBUF_RAM, p);
        if (!copy) {
            atomic_fetch_add(&no_memory, 1);
            goto drop;
        }
        atomic_fetch_add(&enqueued, 1);
        held[queued++] = (struct held_packet){copy, now};
        pbuf_free(p);
        return 1;
    }

    if (service) {
        if (session != lab_generation() || (!matter && to != service_route(from, header, p->tot_len, mtu)))
            goto drop;
        // lwIP returns Time Exceeded or Packet Too Big before output.
        unsigned length = 40u + ((unsigned)header[4] << 8) + header[5];
        bool deliver = header[7] > 1 && (!out->mtu || length <= out->mtu);
        if (matter) {
            // The reverse router may never observe a wired request. Require
            // the explicit pair in both directions and never learn a slot.
            if (!valid_checksum(p, header) ||
                to != matter_route(from, header, p->tot_len, service_time())) goto drop;
        } else if (from == THREAD) {
            if (!client_allowed(header + 8, header + 42, epoch, SERVICE_REPLY)) goto drop;
        } else if (deliver) {
            enum client_action action = header[6] == SERVICE_UDP ? UDP_REQUEST : TCP_REQUEST;
            if (!client_allowed(header + 24, header + 40, epoch, action)) goto drop;
        }
        if (epoch != lab_service_epoch() || session != lab_generation()) goto drop;
        if (deliver) atomic_fetch_add(to == THREAD ? &service_requests : &service_replies, 1);
        else atomic_fetch_add(&service_errors, 1);
    } else if (reverse) {
        if (session != lab_generation() || to != echo_route(from, header, p->tot_len)) goto drop;
        atomic_fetch_add(header[40] == 128 ? &reverse_requests : &reverse_replies, 1);
    } else {
        atomic_fetch_add(to == THREAD ? &requests : &replies, 1);
        if (to == THREAD && admissions.start) observe_admission(p, header);
    }
    if (observed) reports.admitted++;
    if (returning) returns.admitted |= returning;
    // lwIP owns the packet, decrements hop limit and calls output_ip6.
    return 0;
drop:
    atomic_fetch_add(&denied, 1);
    pbuf_free(p);
    return 1;
}
