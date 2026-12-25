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

#include "infra_rio.h"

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
// Both native proxies require a running InfraIf. This is separate from
// enabling the routing manager, which must stay disabled in manual mode.
static uint32_t discovery_index;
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

// Guarded by the OT lock. Distinguish a transient detach or dataset read
// failure from an explicit stop or dataset replacement, which require a
// new command.
static bool armed;
static bool dataset_paused;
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

enum dataset_check { DATASET_MATCH, DATASET_CHANGED, DATASET_UNREADABLE };

static enum dataset_check check_active_dataset(otInstance *ot, const otOperationalDatasetTlvs *saved)
{
    otOperationalDatasetTlvs now;
    if (otDatasetGetActiveTlvs(ot, &now) != OT_ERROR_NONE) return DATASET_UNREADABLE;
    return lab_same_dataset(saved, &now) ? DATASET_MATCH : DATASET_CHANGED;
}

static bool same_active_dataset(otInstance *ot, const otOperationalDatasetTlvs *saved)
{
    return check_active_dataset(ot, saved) == DATASET_MATCH;
}

static void cancel_auto_binding(const char *reason)
{
    armed = false;
    dataset_paused = false;
    lab_disable();
    lab_invalidate();
    memset(&active, 0, sizeof(active));
    puts(reason);
}

static void pause_auto_binding(void)
{
    bool first = !dataset_paused;
    dataset_paused = true;
    lab_disable();
    lab_invalidate();
    if (first) puts("Automatic routing paused: cannot read the active Thread dataset");
}

// OT lock. A notification can arrive after a worker sample or manager
// output. Latch a verified mismatch permanently even if the old dataset
// returns before the callback. Pause on a transient read failure so the
// worker can stop the manager and requalify once the dataset reads back.
// Do not stop OpenThread re-entrantly from its send hook.
static bool verify_binding(otInstance *ot)
{
    if (!armed) return false;
    if (strcmp(otThreadGetNetworkName(ot), LAB_NAME) ||
        memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound))) {
        cancel_auto_binding("Automatic routing cancelled: Thread network identity changed");
        return false;
    }
    enum dataset_check result = check_active_dataset(ot, &active);
    if (result == DATASET_MATCH) return true;
    if (result == DATASET_CHANGED) {
        cancel_auto_binding("Automatic routing cancelled: active Thread dataset changed");
        return false;
    }
    pause_auto_binding();
    return false;
}

static bool binding_lost(otInstance *ot)
{
    if (!armed) return false;
    if (dataset_paused) {
        // Finish tearing down any still-running manager before checking
        // whether the dataset is readable again, so recovery requalifies fresh.
        if (otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_DISABLED) {
            partition = (struct lab_partition){0};
            stop_manager(ot);
            return true;
        }
        if (!verify_binding(ot)) {
            partition = (struct lab_partition){0};
            return false;
        }
        dataset_paused = false;
        if (eligible(ot)) lab_enable();
        return false;
    }
    if (verify_binding(ot)) return false;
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

static bool attached(otInstance *ot)
{
    otDeviceRole role = otThreadGetDeviceRole(ot);
    return role != OT_DEVICE_ROLE_DETACHED && role != OT_DEVICE_ROLE_DISABLED;
}

#include "infra_manual.h"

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
    enum dataset_check dataset_state = DATASET_UNREADABLE;
    bool dataset_checked = false;
    if (flags & OT_CHANGED_ACTIVE_DATASET) {
        dataset_state = check_active_dataset(ot, &active);
        dataset_checked = true;
        if (dataset_state == DATASET_MATCH)
            flags &= ~OT_CHANGED_ACTIVE_DATASET;
    }
    otDeviceRole role = otThreadGetDeviceRole(ot);
    enum lab_action action = lab_transition(flags, role, armed);
    if (action == LAB_RESUME && !dataset_checked) {
        dataset_state = check_active_dataset(ot, &active);
        dataset_checked = true;
    }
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
        if (action == LAB_RESUME && role == OT_DEVICE_ROLE_LEADER && !dataset_paused &&
            otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_RUNNING &&
            !atomic_load(&link_lost) && lab_auto_ready() && eligible(ot) &&
            !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound)) &&
            dataset_state == DATASET_MATCH &&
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
    bool transient_pause = false;
    switch (action) {
    case LAB_KEEP:
        return;
    case LAB_RESUME:
        if (eligible(ot) && !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound))) {
            if (dataset_state == DATASET_MATCH) {
                // A promotion can reuse the partition ID. Retire only the
                // router qualification, leaving any active hold untouched.
                if (role == OT_DEVICE_ROLE_LEADER && partition.qualified_router)
                    qualify_gateway(ot, false);
                if (!dataset_paused ||
                    otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_DISABLED) {
                    dataset_paused = false;
                    lab_enable();
                }
                return;
            }
            if (dataset_state == DATASET_UNREADABLE) {
                transient_pause = true;
                break;
            }
        }
        // A changed identity cancels rather than resumes the previous request.
        /* fall through */
    case LAB_CANCEL:
        if (atomic_load(&published)) {
            withdraw_manual(ot, true);
            puts("Manual routing cancelled. Verify the lab dataset and leader role, then run lab publish again.");
            return;
        }
        // A single unreadable dataset event pauses automatic routing instead
        // of permanently disarming it, provided live identity and role remain valid.
        if (armed && dataset_checked && dataset_state == DATASET_UNREADABLE &&
            lab_transition(flags & ~OT_CHANGED_ACTIVE_DATASET, role, armed) != LAB_CANCEL &&
            !strcmp(otThreadGetNetworkName(ot), LAB_NAME) &&
            !memcmp(&bound, otThreadGetExtendedPanId(ot), sizeof(bound))) {
            transient_pause = true;
            break;
        }
        printf("Automatic routing cancelled: role=%s flags=0x%08x\n",
               otThreadDeviceRoleToString(role), (unsigned)flags);
        memset(&active, 0, sizeof(active));
        armed = false;
        dataset_paused = false;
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
    if (transient_pause) {
        pause_auto_binding();
        struct pending_nd wake = {0};
        xQueueSendToFront(rx, &wake, 0);
    } else {
        lab_disable();
        lab_invalidate();
    }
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

#include "infra_services.h"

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
        // Do not resume a dataset pause until the teardown apply completes.
        if (!dataset_paused && binding_lost(ot)) *poll_ms = 0;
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
    dataset_paused = false;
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
        dataset_paused = false;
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
    dataset_paused = false;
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
