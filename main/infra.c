#include "infra.h"
#include "election_neighbor.h"
#include "route_repair.h"
#ifdef LAB_BTMF
#include "btmf.h"
#include "group.h"
#include "group_tx.h"
#endif
#ifdef LAB_SRP_MDNS
#include "discovery_follow.h"
#include "mdns_lwip.h"
#include "srp_mdns.h"
#endif
#ifdef LAB_SRP
#include "srp.h"
#endif
#include "forward.h"
#include "policy.h"
#include "nd.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include "esp_netif_net_stack.h"
#include "esp_timer.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "lwip/mld6.h"
#include "lwip/tcpip.h"
#include "openthread/border_routing.h"
#include "openthread/border_router.h"
#include "openthread/platform/infra_if.h"
#include "openthread/thread.h"

static esp_netif_t *eth;
static struct netif *lan;
static uint32_t index_lan;
static QueueHandle_t rx;
static atomic_bool configured;
static atomic_bool link_lost;
static atomic_bool duplicate_link_local_warned;
static atomic_bool published;
static atomic_bool manual_link_lost;
static atomic_uint manual_ready_session; // generation + 1 after Ethernet DAD
struct pending_nd {
    unsigned session;
    struct nd_message *msg;
};
static atomic_uint sent, received, dropped, apply_failures;
static atomic_uint rio64_positive, rio64_zero, rio64_rejected, rio64_failed;
enum { RIO_POSITIVE = 1, RIO_ZERO = 2 };

// Count each lifetime class at most once per all-nodes RA. A renumbering
// RA can carry both. These observations never authorize a withdrawal.
// Track positive lifetimes for every RIO independently of the /64
// counters. The stop path must never extend a route via extra options.
static uint8_t rio64_classes(const uint8_t *data, unsigned len, bool *positive)
{
    *positive = false;
    if (len < 16 || data[0] != 134 || data[1]) return 0;
    uint8_t classes = 0;
    for (unsigned pos = 16; pos < len;) {
        unsigned size = len - pos >= 2 ? 8u * data[pos + 1] : 0;
        if (!size || size > len - pos) return 0;
        if (data[pos] == 24) {
            bool live = memcmp(data + pos + 4, (uint8_t[4]){0}, 4) != 0;
            if (live) *positive = true;
            if ((size == 16 || size == 24) && data[pos + 2] == 64 && (data[pos + 3] & 0x18) != 0x10)
                classes |= live ? RIO_POSITIVE : RIO_ZERO;
        }
        pos += size;
    }
    return classes;
}

// Only an explicit stop observes the pinned manager's synchronous final RA.
// The low bits describe the result. A new arm retires outstanding callbacks.
enum { RA_NONE, RA_MISSING, RA_ENQUEUE_FAILED, RA_QUEUED, RA_OUTPUT_FAILED, RA_SENT, RA_MASK = 7 };
static atomic_uint withdrawal_ra;
static struct {
    bool active, known;
    otIp6Prefix omr;
} withdrawing; // OT lock, only during synchronous manager shutdown
enum { CLEANUP_NONE, CLEANUP_OK, CLEANUP_FAILED };
static atomic_uint withdrawal_cleanup;

static void begin_withdrawal_status(unsigned status)
{
    // OT owns the attempt number. A concurrent lwIP completion can
    // change only its low result bits and must match the whole token.
    unsigned next = (atomic_load(&withdrawal_ra) | RA_MASK) + 1u;
    atomic_store(&withdrawal_ra, next | status);
}

static bool invalidating_ra(const uint8_t *data, unsigned len, const otIp6Prefix *omr)
{
    if (len < 16 || data[0] != 134 || data[1]) return false;
    bool found = false;
    for (unsigned pos = 16; pos < len;) {
        unsigned size = len - pos >= 2 ? 8u * data[pos + 1] : 0;
        if (!size || size > len - pos) return false;
        if (data[pos] == 24) { // Route Information Option, RFC 4191
            if (size > 24 || data[pos + 2] > (size - 8u) * 8u || (data[pos + 3] & 0x18) == 0x10 ||
                memcmp(data + pos + 4, (uint8_t[4]){0}, 4)) return false;
            // Stop() invalidates every previously advertised prefix, including
            // deprecating routes. Only the current OMR proves its own withdrawal.
            if (!omr->mLength || (data[pos + 2] == 64 &&
                !memcmp(data + pos + 8, omr->mPrefix.mFields.m8, 8))) found = true;
        }
        pos += size;
    }
    return found;
}

// IDF's source-built otPlatGetInfraIfLinkLayerAddress calls this accessor.
esp_netif_t *esp_openthread_get_backbone_netif(void)
{
    return eth;
}

void infra_bind(esp_netif_t *net)
{
    eth = net;
    lan = esp_netif_get_netif_impl(net);
}

// The connect event and both worker modes run this on the TCP/IP thread.
// A delayed event must not restart DAD or overwrite a duplicate address.
void infra_router_interface(void *arg)
{
    struct netif *net = arg;
    if (!net || !netif_is_up(net) || !netif_is_link_up(net)) return;
#if CONFIG_ETHERNET_SPI_DEV0_W5500 && LWIP_IPV6_MLD
    // The W5500 always accepts 33:33 frames and cannot remove an IPv6
    // MAC filter. Keep lwIP MLD membership and IPv4 filtering intact.
    netif_set_mld_mac_filter(net, NULL);
#endif
#if LWIP_IPV6_AUTOCONFIG
    // netif_add resets this flag when the Ethernet driver starts.
    netif_set_ip6_autoconfig_enabled(net, 0);
#endif
    if (ip6_addr_isinvalid(netif_ip6_addr_state(net, 0)))
        netif_create_ip6_linklocal_address(net, 1);
}

static bool link_local_ready(bool active, bool carrier)
{
    if (carrier && ip6_addr_isduplicated(netif_ip6_addr_state(lan, 0))) {
        if (active && !atomic_exchange(&duplicate_link_local_warned, true))
            puts("Duplicate Ethernet link-local address. Resolve the conflict and reconnect Ethernet.");
        return false;
    }
    atomic_store(&duplicate_link_local_warned, false);
    if (!active || !carrier) return false;
    // IDF clears slot zero on disconnect. Retry a missed connect callback
    // while carrier remains up, without waiting for another cable cycle.
    if (ip6_addr_isinvalid(netif_ip6_addr_state(lan, 0))) infra_router_interface(lan);
    return ip6_addr_isvalid(netif_ip6_addr_state(lan, 0));
}

struct snapshot {
    unsigned link_epoch, session;
    bool up;
    unsigned count;
    otIp6Address addr[LWIP_IPV6_NUM_ADDRESSES];
};
static struct snapshot current; // protected by the OpenThread lock
static bool stopping_manager; // under the same lock, only during synchronous teardown
#ifdef LAB_BTMF
// Odd while waiting for local output. Only the OT lock holder starts or
// retires a generation. The TCP/IP thread may clear its pending bit.
static atomic_uint initial_ra;
static bool initial_sample_requested; // OT lock, once per manager lifetime
// The callback schedules policy evaluation on the current instance. It
// retains neither the routing manager nor a prebuilt advertisement.
static void (*initial_retry)(otInstance *);
static otInstance *initial_owner;

void lab_initial_ra_defer(otInstance *ot, void (*retry)(otInstance *))
{
    if (stopping_manager || lab_initial_ra_unconfirmed(ot)) return;
    initial_owner = ot;
    initial_retry = retry;
}

static void clear_initial_retry(void)
{
    initial_retry = NULL;
    initial_owner = NULL;
}

bool lab_initial_ra_unconfirmed(otInstance *ot)
{
    (void)ot;
    return (atomic_load(&initial_ra) & 1u) != 0;
}

void lab_initial_ra_reset(otInstance *ot)
{
    (void)ot;
    clear_initial_retry();
    initial_sample_requested = false;
    atomic_store(&initial_ra, (atomic_load(&initial_ra) & ~1u) + 2u);
}

static bool retired_ra(const struct nd_message *msg)
{
    // Confirmation can clear the pending bit while another advertisement
    // from the same manager (possibly with withdrawals) is still queued.
    return msg->initial_ra && ((msg->initial_ra ^ atomic_load(&initial_ra)) & ~1u);
}
#endif
static struct nd_address onlink = { .owned = -1 };

static bool snapshot_has_address(const struct snapshot *s, const uint8_t address[16])
{
    for (unsigned i = 0; i < s->count; i++)
        if (!memcmp(address, &s->addr[i], 16)) return true;
    return false;
}

bool otPlatInfraIfHasAddress(otInstance *ot, uint32_t index, const otIp6Address *address)
{
    return index == index_lan && current.up && current.link_epoch == lab_link_epoch() &&
           snapshot_has_address(&current, address->mFields.m8);
}

enum { ND_UNBOUND, ND_STARTUP, ND_INSTALLED, ND_STOPPED };

// TCP/IP thread only. An initial advertisement can cross the first
// installation, but every positive RIO must then describe its OMR.
static bool startup_output_allowed(const struct nd_message *msg)
{
    unsigned changes = lab_discovery_epoch() - msg->route_epoch;
    if (!lab_auto_ready()) return changes == 0;
    // Zero is possible if enqueue sampled the epoch in the middle of
    // installation, before the new routes were marked ready.
    if (changes > 1) return false;
    bool found = false;
    for (unsigned pos = 16; pos < msg->length;) {
        const uint8_t *opt = msg->data + pos;
        unsigned size = msg->length - pos >= 2 ? 8u * opt[1] : 0;
        if (!size || size > msg->length - pos) return false;
        if (opt[0] == 24 && memcmp(opt + 4, (uint8_t[4]){0}, 4)) {
            if ((size != 16 && size != 24) || opt[2] != 64 || (opt[3] & 0x18) == 0x10 ||
                lab_route(opt + 8) != THREAD) return false;
            found = true;
        }
        pos += size;
    }
    return found;
}

static bool route_output_allowed(const struct nd_message *msg)
{
#ifdef LAB_BTMF
    if (retired_ra(msg)) return false;
#endif
    switch (msg->route_guard) {
    case ND_UNBOUND: return true;
    case ND_STARTUP: return startup_output_allowed(msg);
    case ND_INSTALLED: return lab_auto_ready() && msg->route_epoch == lab_discovery_epoch();
    case ND_STOPPED: return !lab_auto_ready();
    default: return false;
    }
}

// TCP/IP thread only. Match a successful all-nodes /64 advertisement
// to one installation, including the interval before DAD completes.
// Only boot-relative times and the route epoch leave the device.
struct rio_report {
    unsigned epoch;
    int64_t installed_us, advertised_us, now_us;
};

static struct {
    struct rio_report report;
    unsigned session;
    uint8_t prefix[8];
} rio_clock;

// rio64_classes already validated all option boundaries for these packets.
static const uint8_t *next_rio64(const struct nd_message *msg, unsigned *pos, bool *live)
{
    while (*pos < msg->length) {
        const uint8_t *opt = msg->data + *pos;
        unsigned size = msg->length - *pos >= 2 ? 8u * opt[1] : 0;
        if (!size || size > msg->length - *pos) return NULL;
        *pos += size;
        if (opt[0] != 24 || (size != 16 && size != 24) || opt[2] != 64 || (opt[3] & 0x18) == 0x10)
            continue;
        *live = memcmp(opt + 4, (uint8_t[4]){0}, 4) != 0;
        return opt + 8;
    }
    return NULL;
}

static void observe_rio(const struct nd_message *msg)
{
#ifdef LAB_BTMF
    if (retired_ra(msg)) return;
#endif
    int64_t sent_us = esp_timer_get_time();
    unsigned epoch = lab_discovery_epoch();
    if (msg->session != lab_generation()) return;
    if (rio_clock.session != msg->session || rio_clock.report.epoch != epoch) {
        rio_clock.session = msg->session;
        rio_clock.report = (struct rio_report){.epoch = epoch};
    }
    const uint8_t *candidate = NULL, *prefix;
    bool ambiguous = false, live;
    unsigned pos = 16;
    while ((prefix = next_rio64(msg, &pos, &live))) {
        if (lab_auto_ready() && lab_route(prefix) != THREAD) continue;
        if (!live) {
            if (!memcmp(prefix, rio_clock.prefix, 8)) rio_clock.report.advertised_us = 0;
        } else {
            if (candidate && memcmp(candidate, prefix, 8)) ambiguous = true;
            candidate = prefix;
        }
    }
    // A zero for a retiring prefix is normal. Conflicting lifetimes
    // for the same prefix cannot prove a usable advertisement.
    if (candidate && (msg->rio64 & RIO_ZERO)) {
        pos = 16;
        while ((prefix = next_rio64(msg, &pos, &live)))
            if (!live && !memcmp(candidate, prefix, 8)) ambiguous = true;
    }
#ifdef LAB_BTMF
    // A restart can reuse both prefixes and even the same route epoch.
    // Confirm the local send independently of any older timing pair.
    unsigned pending = msg->initial_ra;
    if (pending && candidate && !ambiguous && lab_auto_ready() && msg->route_epoch == epoch &&
        msg->link_epoch == lab_link_epoch() && lab_route(candidate) == THREAD) {
        unsigned confirmed = pending & ~1u;
        atomic_compare_exchange_strong(&initial_ra, &pending, confirmed);
    }
#endif
    if (ambiguous) {
        rio_clock.report.advertised_us = 0;
    } else if (candidate && (!rio_clock.report.advertised_us || memcmp(candidate, rio_clock.prefix, 8))) {
        memcpy(rio_clock.prefix, candidate, 8);
        rio_clock.report.advertised_us = sent_us;
        // Discovery may have just produced the missing on-link prefix.
        // Request a fresh locked sample instead of waiting up to 500 ms.
        // A full queue already wakes the worker. DAD still gates transit.
        if (!lab_auto_ready() && lab_enabled()) {
            struct pending_nd wake = {0};
            xQueueSend(rx, &wake, 0);
        }
    }
}

static void rio_installed(unsigned session, const uint8_t *mesh)
{
    unsigned epoch = lab_discovery_epoch();
    if (session != rio_clock.session || rio_clock.report.installed_us ||
        epoch != rio_clock.report.epoch + 1 || memcmp(mesh, rio_clock.prefix, 8))
        rio_clock.report.advertised_us = 0;
    rio_clock.session = session;
    rio_clock.report.epoch = epoch;
    rio_clock.report.installed_us = esp_timer_get_time();
}

static void read_rio(void *arg)
{
    struct rio_report *out = arg;
    *out = (struct rio_report){0};
    if (!lab_auto_ready() || !lab_enabled() || !rio_clock.report.advertised_us ||
        !rio_clock.report.installed_us || lab_route(rio_clock.prefix) != THREAD ||
        rio_clock.session != lab_generation() || rio_clock.report.epoch != lab_discovery_epoch()) return;
    *out = rio_clock.report;
    out->now_us = esp_timer_get_time();
}

bool infra_rio_status(void)
{
    struct rio_report r;
    if (tcpip_callback_wait(read_rio, &r) != ERR_OK || !r.now_us || r.epoch != lab_discovery_epoch())
        return false;
    printf("rio epoch=%u installed_us=%lld advertised_us=%lld now_us=%lld\n", r.epoch,
           (long long)r.installed_us, (long long)r.advertised_us, (long long)r.now_us);
    return true;
}

// Never block the OpenThread main loop waiting for lwIP or vice versa.
static void transmit(void *arg)
{
    struct nd_message *msg = arg;
    unsigned token = msg->withdrawal;
    bool ok = (token ? token == atomic_load(&withdrawal_ra) : msg->session == lab_generation()) &&
              msg->link_epoch == lab_link_epoch() &&
              route_output_allowed(msg) &&
              nd_send(lan, msg) == ERR_OK;
    if (ok) atomic_fetch_add(&sent, 1);
    else atomic_fetch_add(&dropped, 1);
    if (ok) {
        if (msg->rio64) observe_rio(msg);
        if (msg->rio64 & RIO_POSITIVE) atomic_fetch_add(&rio64_positive, 1);
        if (msg->rio64 & RIO_ZERO) atomic_fetch_add(&rio64_zero, 1);
    } else if (msg->rio64) atomic_fetch_add(&rio64_failed, 1);
    if ((token & RA_MASK) == RA_QUEUED) {
        unsigned completed = (token & ~RA_MASK) | (ok ? RA_SENT : RA_OUTPUT_FAILED);
        atomic_compare_exchange_strong(&withdrawal_ra, &token, completed);
    }
    free(msg);
}

static bool verify_binding(otInstance *ot);

otError otPlatInfraIfSendIcmp6Nd(otInstance *ot, uint32_t index, const otIp6Address *dest,
                                const uint8_t *data, uint16_t len)
{
    if (!atomic_load(&configured) || index != index_lan || len < 8 || len > 1460) return OT_ERROR_INVALID_ARGS;
    unsigned token = 0;
    static const uint8_t all_nodes[16] = {0xff, 2, [15] = 1};
    bool multicast = !memcmp(dest, all_nodes, sizeof(all_nodes));
    // An installed prefix can disappear and return without a link or
    // session change. Sample before the dataset check can yield to lwIP.
    unsigned route_epoch = lab_discovery_epoch();
    bool positive;
    uint8_t lifetimes = rio64_classes(data, len, &positive);
    uint8_t classes = multicast ? lifetimes : 0;
    // Startup advertisements can precede the first lwIP installation.
    // OpenThread need not retry them promptly after a send failure.
    bool route_bound = positive && lab_auto_ready();
    if (withdrawing.active && withdrawing.known && multicast &&
        invalidating_ra(data, len, &withdrawing.omr)) {
        token = (atomic_load(&withdrawal_ra) & ~RA_MASK) | RA_QUEUED;
        atomic_store(&withdrawal_ra, (token & ~RA_MASK) | RA_ENQUEUE_FAILED);
    }
    // The old manager can keep running until the worker sees a disconnect
    // or dataset cancellation. Allow its own synchronous stop withdrawal.
    unsigned session = lab_generation();
    if (!current.up || current.link_epoch != lab_link_epoch() || (stopping_manager && positive) ||
        (!stopping_manager && (current.session != session || !lab_enabled() || !verify_binding(ot)))) {
        if (classes) atomic_fetch_add(&rio64_rejected, 1);
        atomic_fetch_add(&dropped, 1);
        return OT_ERROR_FAILED;
    }
    struct nd_message *msg = calloc(1, sizeof(*msg) + len);
    if (!msg) {
        if (classes) atomic_fetch_add(&rio64_rejected, 1);
        atomic_fetch_add(&dropped, 1);
        return OT_ERROR_NO_BUFS;
    }
    msg->link_epoch = current.link_epoch;
    msg->session = session;
    msg->withdrawal = token;
    msg->rio64 = classes;
    // A delayed automatic stop shares a session with requalification.
    // Do not withdraw a route that is already back in service.
    msg->route_guard = stopping_manager && data[0] == 134 ? ND_STOPPED :
                       route_bound ? ND_INSTALLED : positive ? ND_STARTUP : ND_UNBOUND;
    msg->route_epoch = route_epoch;
#ifdef LAB_BTMF
    if (route_bound && (classes & RIO_POSITIVE)) {
        unsigned pending = atomic_load(&initial_ra);
        if (pending & 1u) msg->initial_ra = pending;
    }
#endif
    // Still dispatch an unmatched final RA, but fence it across rearm.
    // RA_MISSING carries the attempt number without certifying output.
    if (!token && withdrawing.active && data[0] == 134)
        msg->withdrawal = (atomic_load(&withdrawal_ra) & ~RA_MASK) | RA_MISSING;
    memcpy(msg->address.addr, dest, 16);
    msg->length = len;
    memcpy(msg->data, data, len);
    // lwIP can complete before the posting task returns.
    if (token) atomic_store(&withdrawal_ra, token);
    if (tcpip_try_callback(transmit, msg) != ERR_OK) {
        if (classes) atomic_fetch_add(&rio64_rejected, 1);
        if (token) atomic_store(&withdrawal_ra, (token & ~RA_MASK) | RA_ENQUEUE_FAILED);
        atomic_fetch_add(&dropped, 1);
        free(msg);
        return OT_ERROR_NO_BUFS;
    }
    return OT_ERROR_NONE;
}

// TCP/IP thread only. A frame already in the lwIP mailbox can reach
// receive() after a disconnect advanced the generation. Admit it only
// after a successful inspection of the replacement link.
static bool nd_rx_ready;
static unsigned nd_rx_epoch;

static void receive(struct pbuf *p)
{
    unsigned session = lab_generation();
    if (!atomic_load(&configured) || !lab_enabled() || !nd_rx_ready ||
        nd_rx_epoch != lab_link_epoch() || atomic_load(&link_lost) ||
        !netif_is_up(lan) || !netif_is_link_up(lan)) return;
    struct pending_nd item = {session, nd_receive(lan, p)};
    if (item.msg && xQueueSend(rx, &item, 0) != pdTRUE) {
        atomic_fetch_add(&dropped, 1);
        free(item.msg);
    }
}

static bool joined_routers; // owned MLD membership, TCP/IP thread only

static void check_ethernet_sockets(void)
{
#ifdef LAB_SRP_MDNS
    lab_mdns_lwip_check_socket();
#endif
#ifdef LAB_BTMF
    lab_btmf_check_socket();
    lab_group_check_membership(lan);
#endif
}

static void inspect(void *arg)
{
    // Sample before link-local repair can conceal an address loss.
    check_ethernet_sockets();
    struct snapshot *s = arg;
    nd_rx_ready = false;
    ip6_addr_t routers;
    ip6_addr_set_allrouters_linklocal(&routers);
    ip6_addr_assign_zone(&routers, IP6_MULTICAST, lan);
    static bool had_carrier; // TCP/IP thread only, independent of MLD membership
    bool carrier = netif_is_up(lan) && netif_is_link_up(lan);
    // Polling can beat the Ethernet event task. Fence queued ND before
    // the next transmit callback can run, even if joining MLD failed.
    // Thread pause can leave a send queued. A pending down notification
    // may only mean manager shutdown failed, so always fence a falling edge.
    if (had_carrier && !carrier) {
        lab_link_down();
        atomic_store(&link_lost, true);
    }
    had_carrier = carrier;
    if (!link_local_ready(lab_enabled(), carrier)) {
        if (joined_routers) {
            mld6_leavegroup_netif(lan, &routers);
            joined_routers = false;
        }
        return;
    }
    if (!joined_routers || !mld6_lookfor_group(lan, &routers)) {
        joined_routers = mld6_joingroup_netif(lan, &routers) == ERR_OK;
        if (!joined_routers) return;
    }
    nd_rx_epoch = s->link_epoch;
    nd_rx_ready = true;
    s->up = true;
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++)
        if (ip6_addr_isvalid(netif_ip6_addr_state(lan, i)))
            memcpy(&s->addr[s->count++], netif_ip6_addr(lan, i)->addr, 16);
}

struct routes {
    unsigned session;
    otIp6Prefix link, omr;
    bool link_valid, valid, waiting;
#ifdef LAB_SRP_MDNS
    bool omr_swap; // apply() output, only for a direct replacement on a healthy socket
#endif
    unsigned hold_token;
    int64_t dad_retry_ms, hold_until_ms;
};
static struct routes installed; // TCP/IP thread only

static void read_routes(void *arg)
{
    *(struct routes *)arg = installed;
}

// Run only on the TCP/IP thread. A static address makes lwIP resolve
// peers in the selected /64 directly via ND. Let lwIP perform DAD.
static void apply(void *arg)
{
    // The interface can change while the routing worker waits for OT.
    check_ethernet_sockets();
    struct routes *r = arg;
    // Sample before checking the session. A concurrent down event must
    // never stamp the old address as validated on the replacement link.
    unsigned link_epoch = lab_link_epoch();
    if (r->session != lab_generation()) return;
    const uint8_t *link = r->link.mPrefix.mFields.m8;
    const uint8_t *mesh = r->omr.mPrefix.mFields.m8;
    bool keep = lab_enabled() && r->link_valid;
    int64_t now = esp_timer_get_time() / 1000;
    if (!keep || installed.session != r->session ||
        memcmp(link, installed.link.mPrefix.mFields.m8, 8))
        installed.dad_retry_ms = 0;
    if (now < installed.dad_retry_ms) {
        lab_finish_hold(r->hold_token, 0);
        return;
    }
    installed.dad_retry_ms = 0;
    if (!nd_routes_ready(lan, &onlink, keep ? link : NULL, r->valid ? mesh : NULL, link_epoch)) {
        if (onlink.duplicated) {
            nd_onlink(lan, &onlink, NULL); // release only our own slot
            installed.session = r->session;
            installed.link = r->link;
            installed.dad_retry_ms = now + 10000;
            puts("Duplicate automatic Ethernet address. Retrying DAD in 10 seconds.");
        }
        if (installed.valid) lab_auto_routes(r->session, NULL, NULL);
        installed.valid = false;
        // Transit stays closed. A new Ethernet address can still be
        // tentative after OMR returns. Keep the existing deadline until
        // DAD completes so the replacement pair can use the same hold.
        bool rebuilding = !r->valid || (onlink.tentative && memcmp(link, mesh, 8) != 0);
        if (!(keep && rebuilding && r->hold_until_ms > now && !installed.dad_retry_ms))
            lab_finish_hold(r->hold_token, 0);
        return;
    }
    if (!installed.valid || installed.session != r->session || memcmp(link, installed.link.mPrefix.mFields.m8, 8) ||
        memcmp(mesh, installed.omr.mPrefix.mFields.m8, 8)) {
#ifdef LAB_SRP_MDNS
        r->omr_swap = installed.valid && installed.session == r->session && lab_auto_ready() &&
            !r->waiting && !memcmp(link, installed.link.mPrefix.mFields.m8, 8) &&
            memcmp(mesh, installed.omr.mPrefix.mFields.m8, 8) && lab_mdns_lwip_can_follow(lan);
#endif
        lab_auto_routes(r->session, link, mesh);
        rio_installed(r->session, mesh);
        installed = *r;
    }
    // The TCP/IP callback can run after the OT sample's deadline. A
    // late route may be usable for new traffic, but cannot revive a hold.
    if (r->hold_until_ms && esp_timer_get_time() / 1000 >= r->hold_until_ms)
        lab_finish_hold(r->hold_token, 0);
    else if (!r->waiting)
        lab_finish_hold(r->hold_token, r->hold_until_ms);
}

static void prepare(void *arg)
{
    struct routes empty = { .session = lab_invalidate(), .hold_token = lab_hold_token() };
    if (atomic_load(&configured)) apply(&empty);
    lab_set_nd_receiver(receive);
}

// These FTD builds report weight 65 even when used solely as a Thread
// endpoint. Prefer the partition formed by a qualified gateway over an
// otherwise equal endpoint. This affects future elections only, never
// forces a role change, and leaves non-default operator settings alone.
// Called under the OpenThread lock.
static void prefer_gateway(otInstance *ot, bool qualified)
{
    enum { DEFAULT_WEIGHT = 65, GATEWAY_WEIGHT = DEFAULT_WEIGHT + 1 };
    static bool owned;
    uint8_t weight = otThreadGetLocalLeaderWeight(ot);
    if (owned && weight != GATEWAY_WEIGHT) owned = false;
    if (qualified && weight == DEFAULT_WEIGHT) {
        otThreadSetLocalLeaderWeight(ot, GATEWAY_WEIGHT);
        owned = true;
    } else if (!qualified && owned) {
        otThreadSetLocalLeaderWeight(ot, DEFAULT_WEIGHT);
        owned = false;
    }
}

#ifdef LAB_SRP_MDNS
static struct lab_follow follow; // OT lock
#endif

// Called under the OT lock. Let the manager send its withdrawal before
// marking the interface down, even when Ethernet is still connected.
static bool stop_manager(otInstance *ot)
{
    bool ok = true;
    prefer_gateway(ot, false);
#ifdef LAB_BTMF
    lab_btmf_stop(ot);
#endif
#ifdef LAB_SRP_MDNS
    follow.state = FOLLOW_OFF;
    lab_srp_stop(ot);
#endif
    if (otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_UNINITIALIZED) {
        stopping_manager = true;
        if (otBorderRoutingSetEnabled(ot, false) != OT_ERROR_NONE) {
            ok = false;
            puts("Failed to disable the routing manager");
        }
        if (otPlatInfraIfStateChanged(ot, index_lan, false) != OT_ERROR_NONE) {
            ok = false;
            atomic_store(&link_lost, true);
            puts("Failed to report Ethernet down");
        }
        stopping_manager = false;
    }
    current = (struct snapshot){0};
    return ok;
}

static void drain(void)
{
    struct pending_nd item;
    while (xQueueReceive(rx, &item, 0) == pdTRUE) free(item.msg);
}

static bool infra_configured(void)
{
    return atomic_load(&configured);
}

void infra_disconnect(void)
{
    // A short cable cycle can complete between worker samples.
    atomic_store(&duplicate_link_local_warned, false);
    lab_link_down();
    if (infra_configured()) {
        atomic_store(&link_lost, true);
    } else if (atomic_load(&published)) {
        atomic_store(&manual_link_lost, true);
    } else {
        return;
    }
    // A full queue already guarantees a wakeup. Preserve the down edge
    // even if the link has returned before the next netif inspection.
    struct pending_nd wake = {0};
    xQueueSendToFront(rx, &wake, 0);
}

static bool eligible(otInstance *ot)
{
    return lab_role_allowed(otThreadGetDeviceRole(ot), true) &&
           !strcmp(otThreadGetNetworkName(ot), LAB_NAME);
}

// Guarded by the OT lock. Distinguish a transient detach from an
// explicit stop or dataset replacement, which require a new command.
static bool armed;
static struct lab_partition partition;
static struct lab_route_repair repair;

// OT lock only. A running manager can have valid prefixes while lwIP
// is still waiting for DAD or has rejected the route installation.
static void qualify_gateway(otInstance *ot, bool qualified)
{
    if (!qualified) repair = (struct lab_route_repair){0};
    partition.qualified_router = qualified;
    prefer_gateway(ot, qualified);
}

static uint32_t retained_children[32];

static bool neighbor_ready(otInstance *ot, bool snapshot, int64_t now)
{
    return lab_neighbor_ready(ot, snapshot, now, retained_children, &partition);
}

static otExtendedPanId bound;
// Never log the active dataset. OpenThread also signals a dataset change
// when restoring unchanged settings during leader election.
static otOperationalDatasetTlvs active;

bool infra_matches_session(otInstance *ot, const otOperationalDatasetTlvs *dataset)
{
    return armed && lab_enabled() && lab_same_dataset(&active, dataset) &&
           !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound));
}

static bool same_active_dataset(otInstance *ot, const otOperationalDatasetTlvs *saved)
{
    otOperationalDatasetTlvs now;
    return otDatasetGetActiveTlvs(ot, &now) == OT_ERROR_NONE && lab_same_dataset(saved, &now);
}

// OT lock. A notification can arrive after a worker sample or manager
// output. Latch a mismatch here even if the old dataset returns before
// the callback. Do not stop OpenThread re-entrantly from its send hook.
static bool verify_binding(otInstance *ot)
{
    if (!armed) return false;
    if (!strcmp(otThreadGetNetworkName(ot), LAB_NAME) &&
        !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
        same_active_dataset(ot, &active)) return true;
    armed = false;
    lab_disable();
    lab_invalidate();
    memset(&active, 0, sizeof(active));
    puts("Automatic routing cancelled: cannot verify the active Thread dataset");
    return false;
}

static bool binding_lost(otInstance *ot)
{
    if (!armed || verify_binding(ot)) return false;
    partition = (struct lab_partition){0};
    stop_manager(ot);
    return true;
}

static void worker(void *arg);

// Created by the console. Manual mode shares the worker so callbacks under
// the OT lock never have to wait for lwIP, even if its mailbox is full.
static otError ensure_worker(void)
{
    static TaskHandle_t task;
    if (!rx) rx = xQueueCreate(8, sizeof(struct pending_nd));
    if (!rx) return OT_ERROR_NO_BUFS;
    if (!task && xTaskCreate(worker, "infra", 5120, NULL, 4, &task) != pdPASS)
        return OT_ERROR_NO_BUFS;
    return OT_ERROR_NONE;
}

static bool withdrawal_pending; // OT lock
static struct nd_address manual = { .owned = -1 }; // TCP/IP thread

static void set_published(bool value)
{
    atomic_store(&published, value);
    struct pending_nd wake = {0};
    xQueueSendToFront(rx, &wake, 0); // a full queue already wakes the worker
}

struct manual_sample {
    unsigned session;
    bool duplicate;
};

static void sync_manual(void *arg)
{
    check_ethernet_sockets();
    struct manual_sample *sample = arg;
    // A replacement may have completed while this callback was queued.
    // Associate a consumed duplicate with the publication actually seen.
    unsigned session = sample->session = lab_generation();
    ip6_addr_t address = {0};
    memcpy(address.addr, ethernet_router, 16);
    // Consume the edge only on lwIP so a failed callback cannot lose it.
    // Even a brief disconnect requires fresh DAD for an owned address.
    if (atomic_exchange(&manual_link_lost, false))
        nd_static_address(lan, &manual, NULL);
    bool publishing = atomic_load(&published);
    bool want = link_local_ready(publishing, netif_is_up(lan) && netif_is_link_up(lan));
    // Polling can observe a disconnect before the Ethernet event arrives.
    if (publishing && !want && atomic_load(&manual_ready_session)) lab_link_down();
    static bool warned;
    bool ready = nd_static_address(lan, &manual, want ? &address : NULL);
    // Cancellation can race with address assignment. Never leave a late add.
    if (want && !atomic_load(&published)) {
        nd_static_address(lan, &manual, NULL);
        want = false;
    }
    unsigned previous = atomic_exchange(&manual_ready_session, want && ready ? session + 1 : 0);
    if (want && manual.duplicated) {
        // Close the fixed routes on lwIP before waiting for the OT lock.
        // A later publication still has to pass its own address check.
        lab_manual_conflict(1);
        // A static duplicate never expires in lwIP. Release our slot so
        // the next explicit publish can start a fresh address check.
        nd_static_address(lan, &manual, NULL);
        sample->duplicate = true;
        warned = false;
        return;
    }
    if (want && ready && session == lab_generation()) lab_manual_conflict(0);
    // Carrier may stay up while the address becomes tentative or loses
    // its slot. Fence in-flight grants too. A duplicate instead needs the
    // original generation for the worker's publication cancellation.
    if (want && !ready && previous && previous == session + 1)
        lab_invalidate_if_current(session);
    bool unavailable = want && !ready && manual.owned < 0;
    if (unavailable && !warned) puts("Manual Ethernet address unavailable");
    warned = unavailable;
}

static bool attached(otInstance *ot)
{
    otDeviceRole role = otThreadGetDeviceRole(ot);
    return role != OT_DEVICE_ROLE_DETACHED && role != OT_DEVICE_ROLE_DISABLED;
}

static void withdraw_manual(otInstance *ot, bool remove_route)
{
    lab_disable();
    set_published(false);
#ifdef LAB_BTMF
    lab_btmf_stop(ot);
#endif
#ifdef LAB_SRP_MDNS
    infra_mdns_off(ot);
#endif
#ifdef LAB_SRP
    lab_srp_stop(ot);
#endif
    lab_invalidate();
    otIp6Prefix mesh = { .mLength = 64 }, lan = { .mLength = 64 };
    memcpy(mesh.mPrefix.mFields.m8, thread_prefix, 8);
    memcpy(lan.mPrefix.mFields.m8, ethernet_router, 8);
    otError m = otBorderRouterRemoveOnMeshPrefix(ot, &mesh);
    otError l = remove_route ? otBorderRouterRemoveRoute(ot, &lan) : OT_ERROR_NONE;
    if ((m && m != OT_ERROR_NOT_FOUND) || (l && l != OT_ERROR_NOT_FOUND))
        puts("Manual withdrawal incomplete. Check local Thread network data.");
    // Registration queues an update. It does not confirm delivery to peers.
    withdrawal_pending = !attached(ot) || otBorderRouterRegister(ot) != OT_ERROR_NONE;
    if (withdrawal_pending)
        puts("Manual withdrawal deferred until Thread attaches. Peers may retain old routes.");
    memset(&active, 0, sizeof(active));
}

static bool manual_session(otInstance *ot)
{
    return atomic_load(&published) && lab_enabled() &&
           otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_LEADER && same_active_dataset(ot, &active);
}

#ifdef LAB_SRP_MDNS
// The routing worker owns InfraIf in automatic mode. Discovery may only
// borrow it while the same installed prefixes and Thread identity are live.
static unsigned srp_epoch; // OT lock
static bool mdns_required; // only for the current automatic SRP session

bool infra_mdns_required(otInstance *ot)
{
    return mdns_required && infra_configured() && lab_srp_owned(ot);
}

// Worker polls share the identity check from this uninterrupted OT
// lock interval. Explicit grants still perform their own dataset read.
static bool discovery_path_ready(otInstance *ot, unsigned epoch)
{
    return ot && armed && lab_enabled() && lab_auto_ready() && current.up &&
           !atomic_load(&link_lost) && current.link_epoch == lab_link_epoch() &&
           lan && index_lan && index_lan == netif_get_index(lan) &&
           otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
           eligible(ot) && partition.stable && !partition.election_until_ms &&
           partition.id == otThreadGetPartitionId(ot) &&
           !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
           epoch == lab_discovery_epoch();
}

static bool auto_discovery_ready(otInstance *ot, unsigned epoch)
{
    return discovery_path_ready(ot, epoch) && same_active_dataset(ot, &active);
}
#endif

#ifdef LAB_SRP
bool infra_srp_on(otInstance *ot)
{
#ifdef LAB_SRP_MDNS
    if (infra_configured()) {
        follow.state = FOLLOW_OFF;
        unsigned epoch = lab_discovery_epoch();
        if (srp_epoch != epoch) lab_srp_stop(ot);
        if (!lab_srp_owned(ot)) mdns_required = false;
        if (auto_discovery_ready(ot, epoch) && lab_srp_start(ot) &&
            auto_discovery_ready(ot, epoch)) {
            srp_epoch = epoch;
            return true;
        }
        lab_srp_stop(ot);
        return false;
    }
#endif
    if (!manual_session(ot)) {
        lab_srp_stop(ot);
        return false;
    }
    return lab_srp_start(ot);
}
#endif

static bool manual_ready(otInstance *ot, unsigned session)
{
    // Never publish implicitly. Recheck identity before granting permission,
    // including when the dataset callback has not yet been dispatched.
    return session + 1 && atomic_load(&manual_ready_session) == session + 1 &&
           manual_session(ot) && session == lab_generation();
}

#ifdef LAB_BTMF
// The backbone socket and SRP server can be started independently.
static unsigned btmf_epoch; // OT lock

bool infra_btmf_on(otInstance *ot)
{
    if (!infra_configured())
        return manual_ready(ot, lab_generation()) && lab_btmf_start(ot, lan);
    unsigned epoch = lab_discovery_epoch();
    if (!auto_discovery_ready(ot, epoch) || !current.count ||
        !lab_btmf_start_auto(ot, lan, current.addr[0].mFields.m8)) return false;
    if (!auto_discovery_ready(ot, epoch)) {
        lab_btmf_stop(ot);
        return false;
    }
    btmf_epoch = epoch;
    return true;
}
#endif

static bool manual_grant_ready(otInstance *ot, unsigned session)
{
    if (manual_ready(ot, session)) return true;
    lab_reverse_off();
    lab_service_off();
    return false;
}

#ifdef LAB_SRP_MDNS
// Both native proxies require a running InfraIf. This is separate from
// enabling the routing manager, which must stay disabled in manual mode.
static uint32_t discovery_index;

void infra_mdns_off(otInstance *ot)
{
    follow.state = FOLLOW_OFF;
    mdns_required = false;
    lab_srp_mdns_stop(ot);
    if (discovery_index && !infra_configured()) {
        if (otPlatInfraIfStateChanged(ot, discovery_index, false) == OT_ERROR_NONE)
            discovery_index = 0;
        else
            puts("Failed to report discovery link down");
    }
}

bool infra_mdns_on(otInstance *ot, bool required)
{
    follow.state = FOLLOW_OFF;
    if (required && !infra_configured()) return false;
    if (infra_configured()) {
        if (!auto_discovery_ready(ot, srp_epoch) || !lab_srp_owned(ot)) {
            lab_srp_stop(ot);
            return false;
        }
        if (current.count && lab_mdns_lwip_bind_auto(lan, index_lan, current.addr[0].mFields.m8) &&
            auto_discovery_ready(ot, srp_epoch) &&
            lab_srp_mdns_start(ot) && auto_discovery_ready(ot, srp_epoch)) {
            mdns_required = required;
            return true;
        }
        infra_mdns_off(ot);
        if (required || !auto_discovery_ready(ot, srp_epoch)) lab_srp_stop(ot);
        return false;
    }
    unsigned session = lab_generation();
    uint32_t index = lan ? netif_get_index(lan) : 0;
    otBorderRoutingState state = otBorderRoutingGetState(ot);
    if (!index || !manual_ready(ot, session) || !lab_srp_owned(ot) ||
        (state != OT_BORDER_ROUTING_STATE_UNINITIALIZED && state != OT_BORDER_ROUTING_STATE_DISABLED))
        goto fail;
    if (discovery_index) {
        if (index == discovery_index && state == OT_BORDER_ROUTING_STATE_DISABLED &&
            lab_srp_mdns_active(ot) && lab_srp_mdns_start(ot) && session == lab_generation()) return true;
        goto fail;
    }
    if (!lab_mdns_lwip_bind(lan, index) || session != lab_generation() ||
        otBorderRoutingInit(ot, index, false) != OT_ERROR_NONE ||
        otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED ||
        !lab_srp_mdns_start(ot) || session != lab_generation()) goto fail;
    discovery_index = index;
    if (otPlatInfraIfStateChanged(ot, index, true) == OT_ERROR_NONE &&
        session == lab_generation() && manual_ready(ot, session)) return true;
fail:
    infra_mdns_off(ot);
    return false;
}
#endif

bool infra_service_on(otInstance *ot, uint8_t proto, uint16_t port)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_service_arm(session, proto, port);
    return lab_service_enabled(NULL, NULL);
}

bool infra_service_reports_on(otInstance *ot)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_service_arm_reports(session);
    return lab_service_reports_enabled();
}

bool infra_reverse_on(otInstance *ot)
{
    unsigned session = lab_generation();
    if (!manual_grant_ready(ot, session)) return false;
    lab_reverse_arm(session);
    return lab_reverse_enabled();
}

static bool manual_candidate(otInstance *ot, otOperationalDatasetTlvs *dataset)
{
    // Automatic policy and its worker remain configured after lab stop.
    // Only reboot can restore the manual forwarding path.
    return !infra_configured() && !armed && lab_role_allowed(otThreadGetDeviceRole(ot), false) &&
           !strcmp(otThreadGetNetworkName(ot), LAB_NAME) &&
           otDatasetGetActiveTlvs(ot, dataset) == OT_ERROR_NONE && dataset->mLength &&
           dataset->mLength <= sizeof(dataset->mTlvs);
}

// Caller holds the OpenThread lock.
static otError publish_manual(otInstance *ot, const otOperationalDatasetTlvs *expected)
{
    bool existing = atomic_load(&published);
    otOperationalDatasetTlvs dataset;
    if (!manual_candidate(ot, &dataset) ||
        (expected && !lab_same_dataset(expected, &dataset)) ||
        (existing && !lab_same_dataset(&active, &dataset))) {
        if (existing) withdraw_manual(ot, true);
        return OT_ERROR_INVALID_STATE;
    }
    // Never expose a transient withdrawal to lwIP on an unchanged publish.
    if (existing) return OT_ERROR_NONE;

    otError worker_error = ensure_worker();
    if (worker_error != OT_ERROR_NONE) return worker_error;

    // A stable SLAAC prefix for the peer and a specific return route.
    // No default route or Ethernet router advertisements.
    otBorderRouterConfig mesh = {
        .mPrefix.mLength = 64, .mStable = true, .mOnMesh = true,
        .mSlaac = true, .mPreferred = true,
    };
    otExternalRouteConfig lan = { .mPrefix.mLength = 64, .mStable = true };
    memcpy(mesh.mPrefix.mPrefix.mFields.m8, thread_prefix, 8);
    memcpy(lan.mPrefix.mPrefix.mFields.m8, ethernet_router, 8);
    otError result = otBorderRouterAddOnMeshPrefix(ot, &mesh);
    if (result != OT_ERROR_NONE) return result;
    result = otBorderRouterAddRoute(ot, &lan);
    bool added_route = result == OT_ERROR_NONE;
    if (added_route) result = otBorderRouterRegister(ot);
    if (result == OT_ERROR_NONE) {
        active = dataset;
        withdrawal_pending = false;
        set_published(true);
        lab_enable();
    } else {
        withdraw_manual(ot, added_route);
    }
    return result;
}

otError infra_start_manual(bool (*start_driver)(void))
{
    if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return OT_ERROR_FAILED;
    otInstance *ot = esp_openthread_get_instance();
    otOperationalDatasetTlvs expected;
    if (start_driver) {
        // Do not advertise even briefly on a failed driver start. Recheck
        // the original Thread identity after the potentially blocking call.
        bool eligible = ot && manual_candidate(ot, &expected);
        esp_openthread_lock_release();
        if (!eligible) return OT_ERROR_INVALID_STATE;
        if (!start_driver()) return OT_ERROR_FAILED;
        if (!esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) return OT_ERROR_FAILED;
        if (esp_openthread_get_instance() != ot) ot = NULL;
    }
    otError err = ot ? publish_manual(ot, start_driver ? &expected : NULL) : OT_ERROR_INVALID_STATE;
    esp_openthread_lock_release();
    return err;
}

void infra_thread_changed(otChangedFlags flags, void *context)
{
    otInstance *ot = context;
    if (flags & (OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID | OT_CHANGED_THREAD_RLOC_ADDED |
                 OT_CHANGED_THREAD_RLOC_REMOVED | OT_CHANGED_ACTIVE_DATASET))
        repair = (struct lab_route_repair){0};
#ifdef LAB_BTMF
    if (flags & OT_CHANGED_THREAD_BACKBONE_ROUTER_STATE) lab_btmf_role_changed(ot);
    if (flags & (OT_CHANGED_THREAD_PARTITION_ID |
                 OT_CHANGED_THREAD_ROLE | OT_CHANGED_ACTIVE_DATASET))
        lab_btmf_revoke();
#endif
    if (withdrawal_pending && attached(ot) && otBorderRouterRegister(ot) == OT_ERROR_NONE) {
        withdrawal_pending = false;
        puts("Thread reattached. Requested Network Data update for manual withdrawal.");
    }
    if (!armed && !atomic_load(&published)) return;
    // Dataset reads access settings. Share one result across this locked
    // callback, including a combined dataset/partition/role notification.
    bool dataset_matches = (flags & OT_CHANGED_ACTIVE_DATASET) && same_active_dataset(ot, &active);
    if (dataset_matches)
        flags &= ~OT_CHANGED_ACTIVE_DATASET;
    otDeviceRole role = otThreadGetDeviceRole(ot);
    enum lab_action action = lab_transition(flags, role, armed);
    if (action == LAB_RESUME && !dataset_matches)
        dataset_matches = same_active_dataset(ot, &active);
    if (armed && (flags & OT_CHANGED_THREAD_PARTITION_ID)) {
        // The new partition has already sampled its weight. Release our
        // preference before another election can run ahead of the worker.
        // Keep the previous qualification for the takeover check below.
        prefer_gateway(ot, false);
#ifdef LAB_BTMF
        // A promotion can retain the installed routes during election.
        // Do not carry a backbone service across the partition boundary.
        lab_btmf_stop(ot);
#endif
#ifdef LAB_SRP_MDNS
        follow.state = FOLLOW_OFF;
        lab_srp_stop(ot);
#endif
        int64_t now_ms = esp_timer_get_time() / 1000;
        if (action == LAB_RESUME && role == OT_DEVICE_ROLE_LEADER &&
            otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
            !atomic_load(&link_lost) && lab_auto_ready() && eligible(ot) &&
            !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
            dataset_matches &&
            lab_takeover(&partition, otThreadGetPartitionId(ot), now_ms)) {
            lab_hold_transit();
            neighbor_ready(ot, true, 0);
            // Start checking neighbors without waiting for the idle poll.
            struct pending_nd wake = {0};
            xQueueSendToFront(rx, &wake, 0); // a full queue already wakes the worker
            printf("election_event at_ms=%lld event=promotion\n", (long long)now_ms);
            return;
        }
        partition = (struct lab_partition){0};
        lab_invalidate();
    }
    switch (action) {
    case LAB_KEEP:
        return;
    case LAB_RESUME:
        if (eligible(ot) && !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
            dataset_matches) {
            // A promotion can reuse the partition ID. Retire only the
            // router qualification, leaving any active hold untouched.
            if (role == OT_DEVICE_ROLE_LEADER && partition.qualified_router)
                qualify_gateway(ot, false);
            lab_enable();
            return;
        }
        // A changed identity cancels rather than resumes the previous request.
        /* fall through */
    case LAB_CANCEL:
        if (atomic_load(&published)) {
            withdraw_manual(ot, true);
            puts("Manual routing cancelled. Verify the lab dataset and leader role, then run lab publish again.");
            return;
        }
        printf("Automatic routing cancelled: role=%s flags=0x%08x\n",
               otThreadDeviceRoleToString(role), (unsigned)flags);
        memset(&active, 0, sizeof(active));
        armed = false;
        break;
    case LAB_PAUSE:
        break;
    }
#ifdef LAB_BTMF
    lab_btmf_stop(ot);
#endif
#ifdef LAB_SRP_MDNS
    follow.state = FOLLOW_OFF;
    lab_srp_stop(ot);
#endif
    prefer_gateway(ot, false);
    partition = (struct lab_partition){0};
    lab_disable();
    lab_invalidate();
}

// Called under the OT lock. Restart before the resolver discards the
// queued packets. A second attempt covers a child still attaching.
static void retry_after_election(otInstance *ot, const otIp6Prefix *omr)
{
    unsigned count = lab_retry_queries(ot, omr, esp_timer_get_time() / 1000, retained_children, &partition);
    if (count)
        printf("Election: restarted %u OMR queries (attempt %u)\n", count, partition.restarts);
}

// Applying routes releases the OT lock. Recheck the current neighbor and
// both favored prefixes before acting on the installed sample.
static bool routes_still_current(otInstance *ot, const struct routes *r, int64_t now_ms)
{
    otIp6Prefix link, omr;
    otRoutePreference pref;
    return neighbor_ready(ot, false, now_ms) &&
           otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE && link.mLength == 64 &&
           otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref) == OT_ERROR_NONE && omr.mLength == 64 &&
           !memcmp(&link.mPrefix, &r->link.mPrefix, 8) && !memcmp(&omr.mPrefix, &r->omr.mPrefix, 8);
}

#ifdef LAB_BTMF
// Only the OT thread/worker under the OT lock touches this copy. Never
// call into lwIP while OpenThread is evaluating its routing policy.
static struct routes ra_routes;
static unsigned ra_epoch;

static bool initial_active(otInstance *ot)
{
    return current.up && armed && lab_enabled() && !atomic_load(&link_lost) &&
           current.link_epoch == lab_link_epoch() && ra_routes.session == lab_generation() &&
           partition.stable && !partition.election_until_ms && !partition.missing_until_ms &&
           partition.id == otThreadGetPartitionId(ot) && eligible(ot) &&
           otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING;
}

static bool initial_installed(otInstance *ot)
{
    return ra_routes.valid && !ra_routes.waiting && lab_auto_ready() &&
           ra_epoch == lab_discovery_epoch() &&
           routes_still_current(ot, &ra_routes, esp_timer_get_time() / 1000);
}

bool lab_initial_ra_ready(otInstance *ot)
{
    bool active = initial_active(ot);
    bool ready = active && initial_installed(ot);
    // The TCP/IP callback may finish before enqueue returns.
    if (ready) {
        clear_initial_retry(); // A periodic evaluation may win the race.
        atomic_fetch_or(&initial_ra, 1u);
    } else if (active && !initial_sample_requested && !ra_routes.link_valid && rx && !stopping_manager) {
        // This first RA cannot reach the usual post-send wake until routes
        // are installed. Discovery may just have selected the on-link /64.
        otIp6Prefix link, omr;
        otRoutePreference pref;
        if (otBorderRoutingGetFavoredOnLinkPrefix(ot, &link) == OT_ERROR_NONE && link.mLength == 64 &&
            otBorderRoutingGetFavoredOmrPrefix(ot, &omr, &pref) == OT_ERROR_NONE && omr.mLength == 64) {
            initial_sample_requested = true;
            struct pending_nd wake = {0};
            xQueueSend(rx, &wake, 0); // A full queue already wakes the worker.
        }
    }
    return ready;
}
#endif

#ifdef LAB_SRP_MDNS
// inspect() puts the valid slot-zero address first. Keep it across the
// withdrawal, when there is no live mDNS socket to detect replacement.
static otIp6Address follow_link_local;

bool infra_mdns_follow(otInstance *ot)
{
    follow.state = FOLLOW_OFF;
    if (!infra_configured() || !current.count || partition.missing_until_ms || current.session != lab_generation() ||
        !infra_mdns_on(ot, true)) return false;
    follow_link_local = current.addr[0];
    lab_follow_arm(&follow, current.session, current.link_epoch, srp_epoch);
    return true;
}

void infra_mdns_follow_status(void)
{
    if (follow.state != FOLLOW_OFF) printf("mdns_follow=1 pending=%d\n", follow.state == FOLLOW_PENDING);
}

// A route gap, second transition or changed authorization cancels the request.
// Keep the old service withdrawn during the entire qualification interval.
static void poll_follow(otInstance *ot, const struct routes *r)
{
    if (follow.state == FOLLOW_OFF) return;
    unsigned epoch = lab_discovery_epoch();
    bool ready = r && r->valid && !r->waiting && r->session == current.session &&
                 current.count && !memcmp(&follow_link_local, &current.addr[0], sizeof(follow_link_local)) &&
                 r->session == lab_generation() && !partition.missing_until_ms && discovery_path_ready(ot, epoch);
    int64_t now_ms = esp_timer_get_time() / 1000;
    if (ready && (r->omr_swap || follow.state == FOLLOW_PENDING))
        ready = routes_still_current(ot, r, now_ms);
    bool owned = ready && follow.state == FOLLOW_ACTIVE && infra_mdns_required(ot) && lab_srp_mdns_active(ot);
    bool idle = ready && follow.state == FOLLOW_PENDING && lab_srp_follow_untouched(ot) &&
                lab_srp_idle(ot) && lab_srp_mdns_idle(ot);
    // A console can arm follow on the new epoch after apply() installs
    // it but before this worker regains the OT lock. That swap predates
    // the new grant. A second swap while pending still cancels restart.
    bool swap = r && r->omr_swap && !(follow.state == FOLLOW_ACTIVE && follow.epoch == epoch);
    enum lab_follow_action action = lab_follow_step(&follow, now_ms,
        lab_generation(), lab_link_epoch(), epoch, ready, swap, owned, idle);
    if (action == LAB_FOLLOW_WITHDRAW) {
        lab_srp_stop(ot);
        lab_srp_watch_follow(ot);
        mdns_required = false;
        return;
    }
    // The OT binding can be idle while lwIP still owns the old port.
    // Allow asynchronous teardown during qualification, but consume the
    // one-shot grant if teardown has not completed by the restart attempt.
    if (action != LAB_FOLLOW_RESTART || !lab_mdns_lwip_released()) return;
    if (infra_srp_on(ot) && !infra_mdns_follow(ot)) lab_srp_stop(ot);
}

// Run after applying routes, including failed applies. Even an inactive
// socket needs polling to retry a close rejected by a full lwIP mailbox.
static void poll_auto_discovery(otInstance *ot, unsigned *poll_ms, const struct routes *r)
{
    poll_follow(ot, r);
    if (lab_srp_owned(ot) && !discovery_path_ready(ot, srp_epoch)) lab_srp_stop(ot);
    lab_mdns_lwip_poll(ot);
    bool listening = lab_srp_mdns_active(ot);
    if (follow.state == FOLLOW_ACTIVE && !listening) follow.state = FOLLOW_OFF;
    if (ot && mdns_required && !listening) {
        mdns_required = false;
        if (lab_srp_owned(ot)) {
            // An SRP client can keep renewing here indefinitely even if
            // the LAN can no longer discover any of its services.
            lab_srp_stop(ot);
            puts("Withdrew lab SRP after loss of required mDNS");
        }
    }
    if (listening && *poll_ms > 100) *poll_ms = 100;
#ifdef LAB_BTMF
    lab_btmf_poll(ot, lab_btmf_busy() && discovery_path_ready(ot, btmf_epoch));
    lab_group_drain(ot);
    if (lab_btmf_busy() && *poll_ms > 100) *poll_ms = 100;
#endif
}
#endif

static void manual_step(unsigned *poll_ms)
{
    // Reconcile the latest intent on lwIP, including after link recovery
    // or a failed callback. No queued operation carries a stale address.
    unsigned session = lab_generation();
    // A duplicate check consumes the lwIP address. Keep the result
    // until we can withdraw under the OT lock, but never apply it to
    // another publication or a replacement link.
    static bool deferred_duplicate;
    static unsigned duplicate_session;
    struct manual_sample sample = { session, deferred_duplicate && duplicate_session == session };
    deferred_duplicate = false;
    err_t result = sample.duplicate ? ERR_OK : tcpip_callback_wait(sync_manual, &sample);
    session = sample.session;
    bool duplicate = sample.duplicate;
#ifndef LAB_SRP_MDNS
    if (result == ERR_OK && !duplicate) return;
#else
    *poll_ms = 100;
    static bool missed_discovery;
#endif
    bool acquired = esp_openthread_lock_acquire(portMAX_DELAY);
    otInstance *instance = acquired ? esp_openthread_get_instance() : NULL;
    if (!instance) {
        if (atomic_load(&published) && lab_invalidate_if_current(session)) {
            atomic_fetch_add(&apply_failures, 1);
            if (duplicate) {
                deferred_duplicate = true;
                duplicate_session = session + 1;
            }
            if (result != ERR_OK) atomic_store(&manual_link_lost, true);
        }
#ifdef LAB_SRP_MDNS
        missed_discovery = true;
#endif
        if (acquired) esp_openthread_lock_release();
        return;
    }
    if (atomic_load(&published) && session == lab_generation()) {
        if (result != ERR_OK) {
            // A missed sample can hide a bounce. Recheck the address
            // on lwIP before accepting any new grants.
            if (!atomic_exchange(&manual_link_lost, true)) lab_link_down();
            atomic_store(&manual_ready_session, 0);
        } else if (duplicate) {
            withdraw_manual(instance, true);
            puts("Duplicate Ethernet gateway fd5a:33b4:1701:1::1. Manual routing cancelled. "
                 "Resolve the address conflict and run lab publish again.");
        }
    }
#ifdef LAB_SRP_MDNS
    // Ethernet discovery requires the manual gateway to remain ready.
    // Thread-local SRP can continue while Ethernet is unavailable.
    unsigned sampled = lab_generation();
    bool ready = !missed_discovery && manual_ready(instance, sampled);
    if (!ready ||
        (discovery_index && (!lan || discovery_index != netif_get_index(lan))))
        infra_mdns_off(instance);
#ifdef LAB_BTMF
    // Share the locked identity check, but catch a concurrent link edge.
    lab_btmf_poll(instance, ready && sampled == lab_generation());
    lab_group_drain(instance);
#endif
    lab_mdns_lwip_poll(instance);
    if (discovery_index && !lab_srp_mdns_active(instance)) infra_mdns_off(instance);
    missed_discovery = false;
#endif
    esp_openthread_lock_release();
}

static void worker_step(struct pending_nd item, unsigned *poll_ms)
{
    // Worker-owned. Allow one retry before withdrawing advertisements.
    // A successful empty update proves lwIP can take callbacks again.
    enum { APPLY_OK, APPLY_RETRY, APPLY_SUSPENDED };
    static unsigned apply_state;
    static bool missed_thread_sample;
    if (!atomic_load(&configured)) {
        manual_step(poll_ms);
        free(item.msg);
        return;
    }
    struct nd_message *msg = item.msg;
    struct routes routes = { .session = lab_generation() };
    struct snapshot next = { .link_epoch = lab_link_epoch(), .session = routes.session };
    bool inspected = tcpip_callback_wait(inspect, &next) == ERR_OK;
    // A failed inspection can hide a cable cycle. Fence the old address
    // before waiting on OT. A manager stopping after a missed lock may
    // send its final RA across a session change, never across a link change.
    if (!inspected) {
        if (lab_link_unverified(routes.session)) routes.session++;
        atomic_store(&link_lost, true);
    }
    bool acquired = esp_openthread_lock_acquire(portMAX_DELAY);
    otInstance *ot = acquired ? esp_openthread_get_instance() : NULL;
    if (!ot) {
        // No safe manager access. Fence the sampled routes and queued ND
        // now, then withdraw and qualify anew on the next locked sample.
        if (inspected) lab_invalidate_if_current(routes.session);
        atomic_fetch_add(&apply_failures, 1);
        missed_thread_sample = true;
        *poll_ms = 500;
        if (acquired) esp_openthread_lock_release();
        free(msg);
        return;
    }
    if (binding_lost(ot)) *poll_ms = 0;
    if (routes.session != lab_generation()) {
        // A down edge detected by inspect invalidated this very sample.
        // Process it immediately even if no queue wakeup was posted.
        if (!lab_auto_ready()) qualify_gateway(ot, false);
#ifdef LAB_SRP_MDNS
        poll_auto_discovery(ot, poll_ms, NULL);
#endif
        if (atomic_load(&link_lost)) *poll_ms = 0;
        esp_openthread_lock_release();
        free(msg);
        return;
    }
    bool lost = atomic_exchange(&link_lost, false);
    if (lost) {
        // Never report up until OpenThread has acknowledged the previous
        // outage. A failed notification must survive a fast carrier return.
        current = (struct snapshot){0};
        if (otPlatInfraIfStateChanged(ot, index_lan, false) != OT_ERROR_NONE) {
            atomic_store(&link_lost, true);
            puts("Failed to report Ethernet down");
        }
        next = (struct snapshot){0};
    }
    routes.hold_token = lab_hold_token();
    bool candidate = armed && lab_enabled() && eligible(ot);
    if (!candidate || missed_thread_sample) partition = (struct lab_partition){0};
    missed_thread_sample = false;
    bool waiting = partition.election_until_ms != 0;
    int64_t now_ms = esp_timer_get_time() / 1000;
    bool ready = candidate && lab_partition_ready(&partition, otThreadGetPartitionId(ot),
                                                  neighbor_ready(ot, false, now_ms), now_ms);
    bool ended = waiting && !partition.election_until_ms;
    if (!ready || apply_state == APPLY_SUSPENDED) {
        if (otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED) {
            lab_invalidate();
            routes.session = lab_generation();
            stop_manager(ot);
        }
    } else if (otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED ||
               (!atomic_load(&link_lost) && otBorderRoutingSetEnabled(ot, true) == OT_ERROR_NONE)) {
        routes.hold_until_ms = partition.retry_until_ms;
        // Route debounce tolerates a brief loss after the first sighting.
        // Buffered probes still need a usable neighbor on this sample.
        routes.waiting = partition.election_until_ms != 0 ||
                         (partition.missing_until_ms && now_ms < routes.hold_until_ms);
        current = next;
        if (!lost && otPlatInfraIfStateChanged(ot, index_lan, next.up) != OT_ERROR_NONE) {
            if (!next.up) atomic_store(&link_lost, true);
            next.up = false;
            current = (struct snapshot){0};
        }
        // A disconnect can invalidate both cached sessions while OpenThread
        // handles the state notification, even with the OT lock held.
        // A unicast destination can expire while queued on the same link.
        // nd_receive already checked the allowed multicast destinations.
        if (next.up && msg && item.session == routes.session &&
            (msg->rx_destination[0] == 0xff || snapshot_has_address(&next, msg->rx_destination)) &&
            next.link_epoch == lab_link_epoch() && item.session == lab_generation()) {
            otIp6Address src;
            memcpy(&src, msg->address.addr, 16);
            otPlatInfraIfRecvIcmp6Nd(ot, index_lan, &src, msg->data, msg->length);
            atomic_fetch_add(&received, 1);
        }
        otRoutePreference pref;
        routes.link_valid = next.up &&
            otBorderRoutingGetFavoredOnLinkPrefix(ot, &routes.link) == OT_ERROR_NONE &&
            routes.link.mLength == 64;
        routes.valid = routes.link_valid &&
            otBorderRoutingGetFavoredOmrPrefix(ot, &routes.omr, &pref) == OT_ERROR_NONE &&
            routes.omr.mLength == 64;
        // A neighbor may return before the OMR. Neither event alone
        // releases the hold, and neither extends the original deadline.
        if (!routes.valid && now_ms < partition.retry_until_ms) routes.waiting = true;
        if (routes.valid && partition.retry_until_ms) retry_after_election(ot, &routes.omr);
    }
    // Preserve an already qualified router during a healthy refresh.
    // A promotion can run while the worker waits for lwIP without the OT lock.
    bool router = routes.valid && otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_ROUTER;
    if (!router || !lab_auto_ready() || atomic_load(&link_lost)) qualify_gateway(ot, false);
#ifdef LAB_BTMF
    // Even a refresh can withdraw the pair during DAD. Exclude the
    // first RA from the entire unlocked apply window, through relock.
    ra_routes.valid = false;
#endif
    *poll_ms = lab_retry_due(&partition, esp_timer_get_time() / 1000) ? 100 : 500;
    esp_openthread_lock_release();
    free(msg);
    if (tcpip_callback_wait(apply, &routes) != ERR_OK) {
        // lwIP can fail to allocate its completion semaphore before apply
        // runs. Block the previous prefixes until a fresh snapshot installs.
        lab_invalidate_if_current(routes.session);
        atomic_fetch_add(&apply_failures, 1);
        apply_state = apply_state == APPLY_OK ? APPLY_RETRY : APPLY_SUSPENDED;
    } else if (routes.session == lab_generation()) {
        apply_state = APPLY_OK;
    }
    acquired = esp_openthread_lock_acquire(portMAX_DELAY);
    if (!acquired || ot != esp_openthread_get_instance()) {
        // lwIP may have published this sample. Fence it without touching
        // a stale OT instance. The next locked pass must qualify anew.
        lab_invalidate_if_current(routes.session);
        missed_thread_sample = true;
        atomic_fetch_add(&apply_failures, 1);
    } else {
        // A dataset replacement can race apply while the OT lock is free.
        if (binding_lost(ot)) *poll_ms = 0;
#ifdef LAB_BTMF
        // The first advertisement can come from a leader or a router.
        // Publish only after apply() has completed and the OT lock is back.
        ra_routes = routes;
        ra_epoch = lab_discovery_epoch();
        ra_routes.valid = routes.valid && routes.session == lab_generation() && lab_auto_ready() &&
                          next.link_epoch == lab_link_epoch();
        if (initial_retry && initial_owner == ot && initial_active(ot) && initial_installed(ot)) {
            void (*retry)(otInstance *) = initial_retry;
            clear_initial_retry();
            retry(ot); // The timer callback must recheck readiness before sending.
        }
#endif
        bool installed_here = router && armed && lab_enabled() && routes.session == lab_generation() &&
            lab_auto_ready() && !atomic_load(&link_lost) && next.link_epoch == lab_link_epoch() &&
            partition.stable && partition.id == otThreadGetPartitionId(ot) &&
            otThreadGetDeviceRole(ot) == OT_DEVICE_ROLE_ROUTER &&
            otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING;
        qualify_gateway(ot, installed_here);
        bool tracking = installed_here && (repair.low || repair.watching ||
            otBorderRoutingGetRoutePreference(ot) == OT_ROUTE_PREFERENCE_LOW);
        if (!tracking || routes.waiting || partition.missing_until_ms || partition.election_until_ms ||
            !routes_still_current(ot, &routes, esp_timer_get_time() / 1000)) {
            repair = (struct lab_route_repair){0};
        } else {
            unsigned epoch = lab_discovery_epoch();
            if (lab_route_repair_due(&repair, ot, epoch, esp_timer_get_time() / 1000) &&
                routes.session == lab_generation() && next.link_epoch == lab_link_epoch() &&
                epoch == lab_discovery_epoch() && !atomic_load(&link_lost)) {
                otError result = otBorderRouterRegister(ot);
                printf("Route preference rollback: registration request result=%d\n", result);
            }
        }
#ifdef LAB_SRP_MDNS
        poll_auto_discovery(ot, poll_ms, &routes);
#endif
        // Two idle polls can overshoot the 750 ms retry spacing and
        // miss a late neighbor's last opportunity before the deadline.
        // If apply crossed the due time, resample immediately. A retry
        // already due at the start of this pass keeps its normal backoff.
        if (partition.restarts == 1 && now_ms < partition.next_query_ms &&
            partition.next_query_ms < partition.retry_until_ms) {
            int64_t remaining = partition.next_query_ms - esp_timer_get_time() / 1000;
            if (remaining < *poll_ms) *poll_ms = remaining > 0 ? (unsigned)remaining : 0;
        }
    }
    if (acquired) esp_openthread_lock_release();
    if (ended) {
        printf("election_event at_ms=%lld event=%s\n", (long long)now_ms,
               ready ? "neighbor_seen" : "grace_ended");
    }
}

#ifdef LAB_BBR
#include "bbr_observer.h"

static atomic_bool observation_queued;

static void consume_observation(void *arg)
{
    lab_mld_service(arg);
    atomic_store(&observation_queued, false);
}

// Worker only. Never hold the OT lock while posting to lwIP. Do not
// enable or change the Backbone Router role as a side effect of polling.
static void observe_thread(void)
{
    static struct bbr_producer producer;
    static uint8_t frame[LISTENER_SNAPSHOT_MAX_LEN];
    static uint64_t next_ms;
    static unsigned previous;
    unsigned session = lab_mld_session();
    if (!session) return;
    uint64_t now = esp_timer_get_time() / 1000;
    if (session == previous && now < next_ms) return;
    previous = session;
    next_ms = now + 1000;
    size_t len = 0;
    if (esp_openthread_lock_acquire(0)) {
        otInstance *ot = esp_openthread_get_instance();
        bool up = ot && attached(ot);
        otBackboneRouterState role = up ? otBackboneRouterGetState(ot) : OT_BACKBONE_ROUTER_STATE_DISABLED;
        bbr_capture(&producer, ot, up, role, esp_timer_get_time() / 1000, frame, sizeof(frame), &len);
        esp_openthread_lock_release();
        lab_mld_post(session, frame, len);
    }
    // A busy OT task still needs a receiver age check. A busy TCP/IP
    // task needs at most one wakeup for the latest complete table.
    if (!atomic_exchange(&observation_queued, true) &&
        tcpip_try_callback(consume_observation, NULL) != ERR_OK)
        atomic_store(&observation_queued, false);
}
#endif

static TickType_t worker_wait_ticks(unsigned poll_ms)
{
    // A zero delay requests an immediate resample. A positive remainder
    // shorter than one scheduler tick must still block on an empty queue.
    TickType_t ticks = pdMS_TO_TICKS(poll_ms);
    return poll_ms && !ticks ? 1 : ticks;
}

static void worker(void *arg)
{
    unsigned poll_ms = 500;
    for (;;) {
        struct pending_nd item = {0};
        xQueueReceive(rx, &item, worker_wait_ticks(poll_ms));
        worker_step(item, &poll_ms);
#ifdef LAB_BBR
        observe_thread();
#endif
    }
}

// Classify the role under the same OT lock as the failed startup check.
// A later role sample could mask an unrelated failure or miss reattachment.
static bool startup_role(otInstance *ot, bool *wait_for_role)
{
    otDeviceRole role = otThreadGetDeviceRole(ot);
    if (wait_for_role && (role == OT_DEVICE_ROLE_DETACHED || role == OT_DEVICE_ROLE_CHILD))
        *wait_for_role = true;
    return lab_role_allowed(role, true);
}

otError infra_start_with(bool (*start_ethernet)(void), otError (*restore)(otInstance *), bool *wait_for_role)
{
    if (wait_for_role) *wait_for_role = false;
    if (lab_enabled()) return OT_ERROR_NONE;

    if (!esp_openthread_lock_acquire(portMAX_DELAY)) return OT_ERROR_FAILED;
    otInstance *ot = esp_openthread_get_instance();
    otError err = OT_ERROR_NONE;
    otOperationalDatasetTlvs dataset;
    if (!ot || strcmp(otThreadGetNetworkName(ot), LAB_NAME) ||
        otDatasetGetActiveTlvs(ot, &dataset) != OT_ERROR_NONE || !dataset.mLength ||
        dataset.mLength > sizeof(dataset.mTlvs) || !startup_role(ot, wait_for_role)) {
        esp_openthread_lock_release();
        return OT_ERROR_INVALID_STATE;
    }
    const otExtendedPanId identity = *otThreadGetExtendedPanId(ot);
    esp_openthread_lock_release();
    if (!start_ethernet()) return OT_ERROR_INVALID_STATE;
    if (!esp_openthread_lock_acquire(portMAX_DELAY)) return OT_ERROR_FAILED;
    if (ot != esp_openthread_get_instance()) {
        esp_openthread_lock_release();
        return OT_ERROR_INVALID_STATE;
    }
    armed = false;
    partition = (struct lab_partition){0};
    // A cancelled restore stops Ethernet. lwIP may assign another index
    // on the next start, even though the netif object is unchanged.
    // The disabled manager also serves manual discovery and may have
    // been rebound since the last automatic session.
    uint32_t index = netif_get_index(lan), actual;
    if (!index) {
        err = OT_ERROR_INVALID_STATE;
    } else if (otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_UNINITIALIZED ||
               index_lan != index || otBorderRoutingGetInfraIfInfo(ot, &actual, NULL) != OT_ERROR_NONE ||
               actual != index) {
        err = otBorderRoutingInit(ot, index, false);
        if (err == OT_ERROR_NONE) index_lan = index;
    } else if (!stop_manager(ot)) {
        err = OT_ERROR_FAILED;
    }
    esp_openthread_lock_release();
    if (err != OT_ERROR_NONE) return err;

    err = ensure_worker();
    if (err != OT_ERROR_NONE) return err;
    drain();
    if (tcpip_callback_wait(prepare, NULL) != ERR_OK) return OT_ERROR_NO_BUFS;
    if (!esp_openthread_lock_acquire(portMAX_DELAY)) return OT_ERROR_FAILED;
    // The pinned manager caches the local prefix while disabled. Reusing
    // the same interface index does not force it to recompute that prefix.
    otIp6Prefix local;
    bool running;
    if (ot != esp_openthread_get_instance() || index_lan != index || index != netif_get_index(lan) ||
        otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED ||
        otBorderRoutingGetInfraIfInfo(ot, &actual, &running) != OT_ERROR_NONE || actual != index || running) {
        puts("Ethernet or OpenThread interface changed during startup.");
        err = OT_ERROR_INVALID_STATE;
    } else if (strcmp(otThreadGetNetworkName(ot), LAB_NAME) ||
               !same_active_dataset(ot, &dataset) ||
               memcmp(&identity, otThreadGetExtendedPanId(ot), sizeof(identity)) ||
               (infra_configured() && memcmp(&bound, &identity, sizeof(identity))) ||
               otBorderRoutingGetOnLinkPrefix(ot, &local) != OT_ERROR_NONE || local.mLength != 64 ||
               !lab_local_prefix_matches(local.mPrefix.mFields.m8, identity.m8)) {
        puts("Routing identity changed or prefix stale. Verify the dataset and reboot before activation.");
        err = OT_ERROR_INVALID_STATE;
    } else if (!startup_role(ot, wait_for_role)) {
        err = OT_ERROR_INVALID_STATE;
    }
    if (err == OT_ERROR_NONE && restore) err = restore(ot);
    // The worker enables advertisements only after partition qualification.
    if (err == OT_ERROR_NONE) {
        // Publish the initial empty policy before enabling either packet path.
        if (!atomic_load(&configured)) lab_begin_auto();
        begin_withdrawal_status(RA_NONE);
        atomic_store(&withdrawal_cleanup, CLEANUP_NONE);
        bound = identity;
        active = dataset;
        armed = true;
        atomic_store(&configured, true);
        lab_enable();
        puts("Automatic routing armed. Waiting for a stable Thread partition with a neighbor.");
    }
    esp_openthread_lock_release();
    return err;
}

bool infra_stop(void)
{
    if (!esp_openthread_lock_acquire(portMAX_DELAY)) {
        atomic_store(&withdrawal_cleanup, CLEANUP_FAILED);
        return false;
    }
    armed = false;
    memset(&active, 0, sizeof(active));
    partition = (struct lab_partition){0};
    lab_stop_forwarding();
    lab_invalidate();
    otInstance *ot = esp_openthread_get_instance();
    withdrawing.active = ot && otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING;
    if (withdrawing.active) {
        begin_withdrawal_status(RA_MISSING);
        // Snapshot before disabling the manager. Its own stop clears the
        // favored prefix. An empty prefix imposes no fixed lab address.
        otRoutePreference pref;
        withdrawing.known = otBorderRoutingGetFavoredOmrPrefix(ot, &withdrawing.omr, &pref) == OT_ERROR_NONE &&
                            (!withdrawing.omr.mLength || withdrawing.omr.mLength == 64);
    }
    bool ok = ot && stop_manager(ot);
    withdrawing.active = false;
    esp_openthread_lock_release();
    drain();
    struct routes empty = { .session = lab_generation(), .hold_token = lab_hold_token() };
    if (tcpip_callback_wait(apply, &empty) != ERR_OK || empty.session != lab_generation()) {
        atomic_fetch_add(&apply_failures, 1);
        ok = false;
    }
    atomic_store(&withdrawal_cleanup, ok ? CLEANUP_OK : CLEANUP_FAILED);
    unsigned status = atomic_load(&withdrawal_ra) & RA_MASK;
    return ok && (status == RA_NONE || status == RA_SENT);
}

void infra_status(void)
{
    static const char *const ra[] = {"none", "missing", "enqueue_failed", "queued", "output_failed", "sent"};
    static const char *const cleanup[] = {"none", "ok", "failed"};
    printf("withdrawal_ra=%s cleanup=%s\n", ra[atomic_load(&withdrawal_ra) & RA_MASK],
           cleanup[atomic_load(&withdrawal_cleanup)]);
    struct routes r = {0};
    if (tcpip_callback_wait(read_routes, &r) == ERR_OK && r.valid && r.session == lab_generation() && lab_enabled()) {
        char link[OT_IP6_PREFIX_STRING_SIZE], mesh[OT_IP6_PREFIX_STRING_SIZE];
        otIp6PrefixToString(&r.link, link, sizeof(link));
        otIp6PrefixToString(&r.omr, mesh, sizeof(mesh));
        printf("routes ready ethernet=%s thread=%s\n", link, mesh);
    } else {
        if (r.dad_retry_ms && r.session == lab_generation())
            puts("automatic routes inactive: duplicate Ethernet address, DAD retry pending");
        else
            puts("automatic routes inactive");
    }
    printf("Route update failures=%u\n", atomic_load(&apply_failures));
#if LAB_FAST_NUD
    puts("Experimental RA reachable_time_ms=5000 when unspecified");
#endif
    printf("ND sent=%u received=%u dropped=%u\n", atomic_load(&sent),
           atomic_load(&received), atomic_load(&dropped));
    printf("RA rio64_positive=%u rio64_zero=%u rejected=%u failed=%u\n",
           atomic_load(&rio64_positive), atomic_load(&rio64_zero),
           atomic_load(&rio64_rejected), atomic_load(&rio64_failed));
}
