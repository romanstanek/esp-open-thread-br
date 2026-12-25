// Drive one production worker iteration at a time, with a deterministic clock.
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lwip/err.h"
static err_t tcpip_callback_wait(void (*fn)(void *), void *arg);
static err_t tcpip_try_callback(void (*fn)(void *), void *arg);
static unsigned linklocal_warnings;
static int worker_puts(const char *line)
{
    if (!strcmp(line, "Duplicate Ethernet link-local address. Resolve the conflict and reconnect Ethernet."))
        linklocal_warnings++;
    return puts(line);
}
// ESP-IDF defaults to 100 Hz and rounds positive sub-tick waits down.
#define pdMS_TO_TICKS(ms) ((ms) / 10U)
#define puts worker_puts
#include "../main/infra.c"
#undef puts
#include "../main/restore.c"
#include "storage.h"
#ifdef LAB_SRP
#include <openthread/srp_server.h>
#endif

// Exercise locked worker transitions directly without restarting Ethernet.
static otError infra_publish(otInstance *ot) { return publish_manual(ot, NULL); }

bool fail_task_create;
static struct netif net;
static uint32_t manager_index;
static bool infra_running;
static bool locked, enabled, neighbor, mesh_added, route_added, fail_route, stale;
static unsigned token, handled, delivered, retries, registrations, downs;
static int64_t now;
static unsigned apply_delay_ms;
static uint32_t id = 1;
static otDeviceRole role = OT_DEVICE_ROLE_LEADER;
static otOperationalDatasetTlvs dataset = {.mLength = 1, .mTlvs = {1}};
static otExtendedPanId xpan;
enum identity_fault { IDENTITY_OK, CHANGE_TLVS, CHANGE_XPAN, FAIL_DATASET_READ };
static enum identity_fault after_apply;
static bool fail_dataset_read;
static unsigned dataset_reads;

static void inject_identity_fault(enum identity_fault fault)
{
    // No state-change callback. Only a fresh locked read can catch this.
    if (fault == CHANGE_TLVS) dataset.mTlvs[0] ^= 1;
    if (fault == CHANGE_XPAN) xpan.m8[0] ^= 1;
    if (fault == FAIL_DATASET_READ) fail_dataset_read = true;
}
static otBorderRoutingState state = OT_BORDER_ROUTING_STATE_UNINITIALIZED;
static bool fail_down, fail_apply, invalidate_on_apply, invalidate_on_inspect, defer_transmit;
static bool check_refresh;
static struct nd_message *delayed_tx;
static struct nd_message *queued_tx;
static bool emit_ra, fail_enqueue, fail_output, skip_ra, fail_disable, fast_output, expect_stale_ra;
static unsigned ra_outputs, unmatched_outputs;
static enum { FINAL_NORMAL, FINAL_WRONG, FINAL_MULTIPLE, FINAL_RESERVED, FINAL_SHORT, FINAL_BAD_TAIL,
              FINAL_WRONG_DEST, FINAL_NO_LOOKUP, FINAL_RENUMBER, FINAL_POSITIVE, FINAL_MIXED, FINAL_DEFAULT } final_ra;
static bool child, no_omr, no_favored_link, auto_duplicate;
static unsigned auto_adds, auto_removes;
static bool delay_auto_dad, auto_tentative;
static enum { ROUTER_OK, ROUTER_LOOKUP_FAILED, ROUTER_UNLINKED, ROUTER_NO_INBOUND, ROUTER_NO_OUTBOUND } router_status;
static bool alternate_router;
static bool foreign, fail_enable, fail_state, fail_callback, fail_inspect, fail_address;
static bool disconnect_during_up;
static bool fail_register, fail_manual_add, disconnect_on_read;
static unsigned manual_adds, manual_removes;
static bool assigned, cancel_during_add, duplicate_gateway, replace_before_duplicate, replace_after_duplicate;
static unsigned linklocal_attempts;

void netif_create_ip6_linklocal_address(struct netif *n, u8_t from_mac_48bit)
{
    assert(!locked && n == &net && from_mac_48bit == 1);
    assert(netif_is_up(n) && netif_is_link_up(n));
    assert(netif_ip6_addr_state(n, 0) == IP6_ADDR_INVALID);
    linklocal_attempts++;
    // DAD completes asynchronously. Re-running creation here would reset it.
    n->ip6_addr_state[0] = IP6_ADDR_TENTATIVE;
}

int64_t esp_timer_get_time(void) { return now * 1000; }
static unsigned lose_instance_in;
otInstance *esp_openthread_get_instance(void)
{
    if (lose_instance_in && !--lose_instance_in) return NULL;
    return (otInstance *)&net;
}
#ifdef LAB_SRP_MDNS
// Exercise the real worker and SRP adapter. The UDP backend and native
// binding have their own packet tests in tests/mdns_lwip.c.
static bool mdns_active, lose_on_bind, discovery_up, fail_init, fail_socket, replace_omr;
static unsigned discovery_starts;
static bool external_mdns, change_omr_after_apply, lose_neighbor_after_apply;
static bool change_lan_after_apply, replace_lan;
static bool replace_slot_after_apply, setup_address_changed, rearm_follow_after_apply;
bool lab_srp_mdns_idle(otInstance *ot) { return !external_mdns && !mdns_active; }
bool lab_srp_mdns_active(otInstance *ot) { return mdns_active; }
static bool request_discovery(otInstance *ot, bool required)
{
    esp_openthread_lock_acquire(portMAX_DELAY);
    bool ok = infra_mdns_on(ot, required);
    esp_openthread_lock_release();
    return ok;
}
static bool start_discovery(otInstance *ot) { return request_discovery(ot, false); }
static unsigned mdns_polls;
static unsigned socket_checks;
void lab_mdns_lwip_check_socket(void)
{
    assert(!locked);
    ++socket_checks;
}
static bool refuse_bind, close_pending;
bool lab_mdns_lwip_released(void)
{
    assert(locked);
    return !mdns_active && !close_pending;
}
bool lab_mdns_lwip_can_follow(struct netif *lan)
{
    assert(!locked && lan == &net);
    return mdns_active && !fail_socket;
}
bool lab_mdns_lwip_bind(struct netif *n, uint32_t index)
{
    assert(n == &net && index == netif_get_index(n));
    if (refuse_bind) return false;
    if (lose_on_bind) infra_disconnect();
    return true;
}
bool lab_mdns_lwip_bind_auto(struct netif *n, uint32_t index, const uint8_t address[16])
{
    if (!lab_mdns_lwip_bind(n, index)) return false;
    // Model an asynchronous failure reported on the next backend poll.
    setup_address_changed = memcmp(address, netif_ip6_addr(n, 0)->addr, 16) != 0;
    return true;
}
bool lab_srp_mdns_start(otInstance *ot)
{
    assert(lab_srp_owned(ot));
    if (fail_socket && mdns_active) return false;
    return mdns_active = true;
}
void lab_srp_mdns_stop(otInstance *ot) { mdns_active = false; }
void lab_srp_mdns_status(otInstance *ot) {}
void lab_mdns_lwip_poll(otInstance *ot)
{
    assert(locked && ot == esp_openthread_get_instance());
    if (fail_socket || setup_address_changed) mdns_active = false;
    setup_address_changed = false;
    mdns_polls++;
}
#endif
#ifdef LAB_BTMF
// The real BTMF socket has separate packet tests. Here only the worker
// knows when the routes change. A close takes one extra poll to complete.
static bool btmf_active, btmf_closing, invalidate_on_btmf_start;
static unsigned btmf_starts, btmf_polls, group_drains;
static unsigned btmf_checks, pinned_starts;
static unsigned membership_checks;
void lab_group_check_membership(struct netif *n)
{
    assert(!locked && n == &net);
    ++membership_checks;
}
void lab_btmf_check_socket(void)
{
    assert(!locked);
    ++btmf_checks;
}
bool lab_btmf_busy(void) { return btmf_active || btmf_closing; }
bool lab_btmf_start(otInstance *ot, struct netif *n)
{
    assert(locked && ot == (otInstance *)&net && n == &net);
    if (lab_btmf_busy()) return false;
    btmf_starts++;
    if (invalidate_on_btmf_start) lab_invalidate_if_current(lab_generation());
    return btmf_active = true;
}
bool lab_btmf_start_auto(otInstance *ot, struct netif *n, const uint8_t address[16])
{
    assert(infra_configured() && current.count && !memcmp(address, current.addr[0].mFields.m8, 16));
    ++pinned_starts;
    return lab_btmf_start(ot, n);
}
void lab_btmf_role_changed(otInstance *ot) { assert(ot == (otInstance *)&net); }
void lab_btmf_revoke(void) {} // Revoking a primary token alone does not close the socket.
void lab_btmf_stop(otInstance *ot)
{
    if (btmf_active) btmf_closing = true;
    btmf_active = false;
}
void lab_btmf_poll(otInstance *ot, bool ready)
{
    assert(locked && ot == (otInstance *)&net);
    btmf_polls++;
    btmf_closing = false;
    if (!ready) lab_btmf_stop(ot);
}
void lab_group_drain(otInstance *ot)
{
    assert(locked && ot == (otInstance *)&net);
    assert(btmf_polls == group_drains + 1);
    group_drains++;
}
static bool start_btmf(otInstance *ot)
{
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    bool ok = infra_btmf_on(ot);
    esp_openthread_lock_release();
    return ok;
}

static bool check_ra_before_relock, restart_in_send;
static bool initial_ra_ready(void)
{
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    bool ready = lab_initial_ra_ready(esp_openthread_get_instance());
    esp_openthread_lock_release();
    return ready;
}
#endif
#ifdef LAB_BBR
static bool defer_observation;
static unsigned wakeups;
#endif
static unsigned fail_lock_in;
static bool detach_in_prepare, rebind_in_prepare, renumber_in_prepare, up_in_prepare;
bool esp_openthread_lock_acquire(unsigned timeout)
{
    assert(!locked);
    if (fail_lock_in && !--fail_lock_in) return false;
    return locked = true;
}
void esp_openthread_lock_release(void) { assert(locked); locked = false; }
static err_t tcpip_try_callback(void (*fn)(void *), void *arg)
{
    if (fn != transmit) return tcpip_callback_wait(fn, arg);
    if (fail_enqueue) return ERR_MEM;
    if (defer_transmit) {
        assert(!delayed_tx);
        delayed_tx = arg;
    } else if (locked && !fast_output) {
        assert(!queued_tx);
        queued_tx = arg; // FIFO: dispatch before the next blocking callback
    } else {
        fn(arg);
    }
    return ERR_OK;
}

static err_t tcpip_callback_wait(void (*fn)(void *), void *arg)
{
    assert(!locked);
    if (queued_tx) {
        transmit(queued_tx);
        queued_tx = NULL;
    }
    if (invalidate_on_inspect && fn == inspect) lab_invalidate(); // Thread changed during inspection
    if (fail_callback || (fail_inspect && fn == inspect) || (fail_apply && fn == apply)) return ERR_MEM;
#ifdef LAB_BBR
    if (fn == consume_observation) {
        wakeups++;
        if (defer_observation) return ERR_OK;
    }
#endif
    if (fn == apply && check_refresh) {
        // An election may race a routine policy refresh while OT is unlocked.
        assert(partition.qualified_router && lab_auto_ready());
        check_refresh = false;
    }
    if (fn == sync_manual && replace_before_duplicate) {
        infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
        assert(infra_publish(NULL) == OT_ERROR_NONE);
    }
    if (invalidate_on_apply && fn == apply) lab_invalidate();
    if (fn == apply) {
        now += apply_delay_ms;
        apply_delay_ms = 0;
    }
    fn(arg);
    if (fn == apply && after_apply != IDENTITY_OK) {
        inject_identity_fault(after_apply);
        after_apply = IDENTITY_OK;
    }
#ifdef LAB_SRP_MDNS
    if (fn == apply && change_omr_after_apply) {
        change_omr_after_apply = false;
        replace_omr = !replace_omr;
    }
    if (fn == apply && change_lan_after_apply) {
        change_lan_after_apply = false;
        replace_lan = !replace_lan;
    }
    if (fn == apply && lose_neighbor_after_apply) {
        lose_neighbor_after_apply = false;
        neighbor = false;
    }
    if (fn == apply && replace_slot_after_apply) {
        replace_slot_after_apply = false;
        ((uint8_t *)ip_2_ip6(&net.ip6_addr[0])->addr)[15] = 2;
    }
    if (fn == apply && rearm_follow_after_apply) {
        rearm_follow_after_apply = false;
        assert(((struct routes *)arg)->omr_swap);
        assert(esp_openthread_lock_acquire(portMAX_DELAY));
        otInstance *ot = esp_openthread_get_instance();
        assert(infra_srp_on(ot));
        esp_openthread_lock_release();
        assert(esp_openthread_lock_acquire(portMAX_DELAY));
        assert(infra_mdns_follow(ot));
        assert(follow.epoch == lab_discovery_epoch() && follow.state == FOLLOW_ACTIVE);
        esp_openthread_lock_release();
    }
#endif
#ifdef LAB_BTMF
    if (fn == apply && check_ra_before_relock) {
        // The manager can run after lwIP installs the pair, before
        // the routing worker reacquires the OT lock to confirm it.
        check_ra_before_relock = false;
        assert(lab_auto_ready() && !initial_ra_ready());
    }
#endif
    if (fn == prepare && up_in_prepare) {
        up_in_prepare = false;
        infra_running = true;
    }
    if (fn == prepare && rebind_in_prepare) {
        rebind_in_prepare = false;
        manager_index++;
    }
    if (fn == prepare && renumber_in_prepare) {
        renumber_in_prepare = false;
        net.num++;
    }
    if (fn == prepare && detach_in_prepare) {
        detach_in_prepare = false;
        role = OT_DEVICE_ROLE_DETACHED;
    }
    if (fn == sync_manual && replace_after_duplicate) {
        assert(((struct manual_sample *)arg)->duplicate);
        infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
        assert(infra_publish(NULL) == OT_ERROR_NONE);
    }
    return ERR_OK;
}

bool lab_enabled(void) { return enabled; }
void lab_enable(void) { enabled = true; }
void lab_disable(void) { enabled = false; }
static unsigned intentional_stops;
void lab_stop_forwarding(void) { intentional_stops++; lab_disable(); }
void lab_hold_transit(void) { token++; }
unsigned lab_hold_token(void) { return token; }
static uint64_t last_deadline;
void lab_finish_hold(unsigned t, uint64_t deliver_before_ms)
{
    if (t != handled && t == token) {
        last_deadline = deliver_before_ms;
        if (deliver_before_ms) delivered++;
        handled = t;
    }
}
void lab_set_nd_receiver(void (*fn)(struct pbuf *)) {}
bool nd_onlink(struct netif *n, struct nd_address *a, const uint8_t *p) {
    if (a->owned >= 0 && (!p || memcmp(a->assigned.addr, p, 8))) {
        auto_removes++;
        a->owned = -1;
        auto_tentative = false;
    }
    if (p && a->owned < 0) {
        auto_adds++;
        memcpy(a->assigned.addr, p, 8);
        auto_tentative = delay_auto_dad;
    }
    a->owned = p ? 1 : -1;
    a->duplicated = p && auto_duplicate;
    a->tentative = p && auto_tentative && !fail_address && !a->duplicated;
    return p && !auto_tentative && !fail_address && !a->duplicated;
}
bool nd_static_address(struct netif *n, struct nd_address *a, const ip6_addr_t *desired)
{
    assert(!locked);
    if (desired) {
        assert(!memcmp(desired->addr, ethernet_router, 16));
        if (cancel_during_add) infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
    }
    if (assigned && !desired) manual_removes++;
    if (desired && !assigned && !fail_manual_add) manual_adds++;
    assigned = desired && !fail_manual_add;
    a->owned = assigned ? 1 : -1;
    a->duplicated = assigned && duplicate_gateway;
    return assigned && !fail_address && !a->duplicated;
}
struct nd_message *nd_receive(struct netif *n, struct pbuf *p)
{
    struct nd_message *msg = calloc(1, sizeof(*msg));
    assert(msg);
    memcpy(msg->rx_destination, (uint8_t[16]){0xff, 2, [15] = 1}, 16);
    return msg;
}
err_t nd_send(struct netif *n, const struct nd_message *msg)
{
    assert(!locked || fast_output);
#ifdef LAB_BTMF
    if (restart_in_send) {
        restart_in_send = false;
        assert(msg->initial_ra && esp_openthread_lock_acquire(portMAX_DELAY));
        otInstance *ot = esp_openthread_get_instance();
        lab_initial_ra_reset(ot);
        assert(lab_initial_ra_ready(ot) && lab_initial_ra_unconfirmed(ot));
        esp_openthread_lock_release();
    }
#endif
    if (msg->withdrawal) {
        assert(!enabled && msg->withdrawal == atomic_load(&withdrawal_ra));
        if ((msg->withdrawal & RA_MASK) == RA_QUEUED) {
            assert(invalidating_ra(msg->data, msg->length, &(otIp6Prefix){0}));
            ra_outputs++;
        } else {
            assert((msg->withdrawal & RA_MASK) == RA_MISSING);
            unmatched_outputs++;
        }
    }
    return fail_output ? ERR_IF : ERR_OK;
}
struct mld_group *mld6_lookfor_group(struct netif *n, const ip6_addr_t *a) { return NULL; }
err_t mld6_joingroup_netif(struct netif *n, const ip6_addr_t *a) { return ERR_OK; }
err_t mld6_leavegroup_netif(struct netif *n, const ip6_addr_t *a) { return ERR_OK; }

static uint8_t weight = 65;
uint8_t otThreadGetLocalLeaderWeight(otInstance *ot) { return weight; }
void otThreadSetLocalLeaderWeight(otInstance *ot, uint8_t value) { weight = value; }
otDeviceRole otThreadGetDeviceRole(otInstance *ot) { return role; }
const char *otThreadDeviceRoleToString(otDeviceRole r) { return "test"; }
const char *otThreadGetNetworkName(otInstance *ot) { return LAB_NAME; }
const otExtendedPanId *otThreadGetExtendedPanId(otInstance *ot) { return &xpan; }
uint32_t otThreadGetPartitionId(otInstance *ot) { return id; }
static uint16_t locator = 3072;
static otRoutePreference preference;
static otExternalRouteConfig local_route, learned_route;
static unsigned local_count;
static bool disconnect_on_route_read;
uint16_t otThreadGetRloc16(otInstance *ot) { assert(locked); return locator; }
otRoutePreference otBorderRoutingGetRoutePreference(otInstance *ot) { assert(locked); return preference; }
otError otBorderRouterGetNextRoute(otInstance *ot, otNetworkDataIterator *it, otExternalRouteConfig *route)
{
    assert(locked);
    if (*it >= local_count) return OT_ERROR_NOT_FOUND;
    ++*it;
    *route = local_route;
    return OT_ERROR_NONE;
}
otError otNetDataGetNextRoute(otInstance *ot, otNetworkDataIterator *it, otExternalRouteConfig *route)
{
    assert(locked);
    if (*it >= 2) return OT_ERROR_NOT_FOUND;
    *route = learned_route;
    // A neighbor's low route always precedes the router's own publication.
    if ((*it)++ == 0) {
        route->mRloc16 = 1024;
        route->mPreference = OT_ROUTE_PREFERENCE_LOW;
    } else if (disconnect_on_route_read) {
        disconnect_on_route_read = false;
        infra_disconnect();
    }
    return OT_ERROR_NONE;
}
otError otDatasetGetActiveTlvs(otInstance *ot, otOperationalDatasetTlvs *out)
{
    dataset_reads++;
    if (fail_dataset_read) {
        fail_dataset_read = false;
        return OT_ERROR_FAILED;
    }
    if (disconnect_on_read) {
        disconnect_on_read = false;
        infra_disconnect();
    }
    *out = dataset;
    return OT_ERROR_NONE;
}
otError otThreadGetNextNeighborInfo(otInstance *ot, otNeighborInfoIterator *it, otNeighborInfo *info)
{
    if (!neighbor || *it > (alternate_router ? 1 : 0)) return OT_ERROR_NOT_FOUND;
    if ((*it)++ == 0)
        *info = (otNeighborInfo){ .mIsChild = child, .mRloc16 = child ? 1 : 1024 };
    else
        *info = (otNeighborInfo){ .mRloc16 = 2048 };
    return OT_ERROR_NONE;
}
otError otThreadGetRouterInfo(otInstance *ot, uint16_t rloc, otRouterInfo *info)
{
    assert(locked && ot && (rloc == 1024 || (alternate_router && rloc == 2048)));
    if (rloc == 1024 && router_status == ROUTER_LOOKUP_FAILED) return OT_ERROR_NOT_FOUND;
    *info = (otRouterInfo){
        .mRloc16 = rloc,
        .mLinkEstablished = rloc == 2048 || router_status != ROUTER_UNLINKED,
        .mLinkQualityIn = rloc == 1024 && router_status == ROUTER_NO_INBOUND ? 0 : 3,
        .mLinkQualityOut = rloc == 1024 && router_status == ROUTER_NO_OUTBOUND ? 0 : 1,
    };
    return OT_ERROR_NONE;
}
otError otThreadGetNextCacheEntry(otInstance *ot, otCacheEntryInfo *entry, otCacheEntryIterator *it)
{
    if (it->mData[1]) return OT_ERROR_NOT_FOUND;
    *entry = (otCacheEntryInfo){ .mState = OT_CACHE_ENTRY_STATE_QUERY, .mTimeout = 1 };
    memcpy(entry->mTarget.mFields.m8, thread_prefix, 8);
    if (it->mData[0]) {
        if (foreign) entry->mTarget.mFields.m8[0] = 0;
        it->mData[1] = it;
    }
    it->mData[0] = it;
    return OT_ERROR_NONE;
}
void lab_restart_queries(otInstance *ot) { assert(locked); retries++; }
void otIp6PrefixToString(const otIp6Prefix *p, char *out, uint16_t len) { out[0] = 0; }
otError otBorderRouterAddOnMeshPrefix(otInstance *ot, const otBorderRouterConfig *c)
{
    assert(!memcmp(c->mPrefix.mPrefix.mFields.m8, thread_prefix, 8));
    mesh_added = true;
    return OT_ERROR_NONE;
}
otError otBorderRouterAddRoute(otInstance *ot, const otExternalRouteConfig *c)
{
    if (fail_route) return OT_ERROR_NO_BUFS;
    route_added = true;
    return OT_ERROR_NONE;
}
otError otBorderRouterRemoveOnMeshPrefix(otInstance *ot, const otIp6Prefix *p)
{
    assert(!memcmp(p->mPrefix.mFields.m8, thread_prefix, 8));
    if (!mesh_added) return OT_ERROR_NOT_FOUND;
    mesh_added = false;
    return OT_ERROR_NONE;
}
otError otBorderRouterRemoveRoute(otInstance *ot, const otIp6Prefix *p)
{
    assert(!memcmp(p->mPrefix.mFields.m8, ethernet_router, 8));
    if (!route_added) return OT_ERROR_NOT_FOUND;
    route_added = false;
    return OT_ERROR_NONE;
}
otError otBorderRouterRegister(otInstance *ot)
{
    registrations++;
    return fail_register ? OT_ERROR_FAILED : OT_ERROR_NONE;
}
otBorderRoutingState otBorderRoutingGetState(otInstance *ot) { return state; }
otError otBorderRoutingGetInfraIfInfo(otInstance *ot, uint32_t *idx, bool *running)
{
    assert(locked && idx);
    if (state == OT_BORDER_ROUTING_STATE_UNINITIALIZED) return OT_ERROR_INVALID_STATE;
    *idx = manager_index;
    if (running) *running = infra_running;
    return OT_ERROR_NONE;
}
otError otBorderRoutingInit(otInstance *ot, uint32_t idx, bool up)
{
#ifdef LAB_SRP_MDNS
    if (fail_init) return OT_ERROR_FAILED;
#endif
    manager_index = idx;
    infra_running = up;
    state = OT_BORDER_ROUTING_STATE_DISABLED;
    return OT_ERROR_NONE;
}
otError otBorderRoutingSetEnabled(otInstance *ot, bool on)
{
    assert(locked);
    if (on && fail_enable) return OT_ERROR_FAILED;
    if (!on && fail_disable) return OT_ERROR_FAILED;
#ifdef LAB_BTMF
    // Match boards/first_ra.cmake before the manager's final withdrawal.
    if (!on && state == OT_BORDER_ROUTING_STATE_RUNNING) lab_initial_ra_reset(ot);
#endif
    if (!on && emit_ra && state == OT_BORDER_ROUTING_STATE_RUNNING && !skip_ra) {
        // The pinned Stop() sends a single multicast invalidation, then
        // disables the manager even if the platform rejected the send.
        otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
        uint8_t ra[56] = {134, [16] = 1, 1, [24] = 24, 2, 64};
        memcpy(ra + 32, thread_prefix, 8);
        unsigned len = 40;
        switch (final_ra) {
        case FINAL_POSITIVE: ra[31] = 60; break;
        case FINAL_DEFAULT: // minimum-size positive RIO, no /64 observation
            ra[25] = 1;
            ra[26] = 0;
            ra[31] = 60;
            len = 32;
            break;
        case FINAL_MIXED:
            // Extra RA options can follow the manager's valid zero RIO.
            memcpy(ra + 40, ra + 24, 16);
            ra[47] = 60;
            len += 16;
            break;
        case FINAL_MULTIPLE:
            memcpy(ra + 40, ra + 24, 16);
            len += 16;
            ra[27] = 0x18; // deprecating prefix, low preference
            ra[39]++;
            break;
        case FINAL_WRONG:
        case FINAL_RENUMBER: ra[39]++; break;
        case FINAL_RESERVED: ra[27] = 0x10; break;
        case FINAL_SHORT: ra[26] = 63; break;
        case FINAL_BAD_TAIL: ra[40] = 24; ra[41] = 2; len++; break;
        case FINAL_WRONG_DEST: dest.mFields.m8[15] = 2; break;
        default: break;
        }
        otError result = otPlatInfraIfSendIcmp6Nd(ot, manager_index, &dest, ra, len);
        bool reject = expect_stale_ra || final_ra == FINAL_POSITIVE || final_ra == FINAL_MIXED ||
                      final_ra == FINAL_DEFAULT;
        assert(result == (reject ? OT_ERROR_FAILED : fail_enqueue ? OT_ERROR_NO_BUFS : OT_ERROR_NONE));
    }
    state = on ? OT_BORDER_ROUTING_STATE_RUNNING : OT_BORDER_ROUTING_STATE_DISABLED;
    return OT_ERROR_NONE;
}
otError otPlatInfraIfStateChanged(otInstance *ot, uint32_t idx, bool up)
{
    assert(locked);
    if (idx != manager_index) return OT_ERROR_INVALID_ARGS;
    if (!up && fail_down) return OT_ERROR_FAILED;
    if (up && fail_state) return OT_ERROR_FAILED;
    if (up && disconnect_during_up) {
        disconnect_during_up = false;
        infra_disconnect(); // Ethernet task does not need the OT lock
    }
#ifdef LAB_SRP_MDNS
    if (discovery_index) {
        assert(idx == discovery_index && idx == manager_index);
        assert(state == OT_BORDER_ROUTING_STATE_DISABLED && !infra_configured());
        if (up) {
            assert(mdns_active);
            discovery_starts++;
        }
        discovery_up = up;
    }
#endif
    infra_running = up;
    if (!up) downs++;
    return OT_ERROR_NONE;
}
void otPlatInfraIfRecvIcmp6Nd(otInstance *ot, uint32_t idx, const otIp6Address *src,
                             const uint8_t *buf, uint16_t len) { assert(locked); }
otError otBorderRoutingGetOnLinkPrefix(otInstance *ot, otIp6Prefix *p)
{
    *p = (otIp6Prefix){ .mLength = 64 };
    p->mPrefix.mFields.m8[0] = stale ? 0 : 0xfd;
    return OT_ERROR_NONE;
}
otError otBorderRoutingGetFavoredOnLinkPrefix(otInstance *ot, otIp6Prefix *p)
{
    if (no_favored_link) {
        *p = (otIp6Prefix){0};
        return OT_ERROR_NONE;
    }
    otError result = otBorderRoutingGetOnLinkPrefix(ot, p);
#ifdef LAB_SRP_MDNS
    if (replace_lan) p->mPrefix.mFields.m8[7]++;
#endif
    return result;
}
otError otBorderRoutingGetFavoredOmrPrefix(otInstance *ot, otIp6Prefix *p, otRoutePreference *pref)
{
    if (final_ra == FINAL_NO_LOOKUP) return OT_ERROR_FAILED;
    p->mLength = no_omr ? 0 : 64;
    memcpy(p->mPrefix.mFields.m8, thread_prefix, 8);
    if (final_ra == FINAL_RENUMBER) p->mPrefix.mFields.m8[7]++;
#ifdef LAB_SRP_MDNS
    if (replace_omr) p->mPrefix.mFields.m8[7]++;
#endif
    return OT_ERROR_NONE;
}

static bool start(void) { assert(!locked); return true; }
static bool change_identity(void) { dataset.mTlvs[0]++; return start(); }
static otDeviceRole role_after_start;
static bool change_role(void) { role = role_after_start; return start(); }
static bool change_both(void) { dataset.mTlvs[0]++; return change_role(); }
static unsigned step(int64_t ms)
{
    now = ms;
    unsigned poll = 500;
    struct pending_nd item = {0};
    xQueueReceive(rx, &item, 0);
    worker_step(item, &poll);
    assert(!locked);
    return poll;
}

static void missed_ethernet_up(bool automatic, int64_t ms)
{
    const unsigned before = linklocal_attempts;
    const unsigned warnings = linklocal_warnings;
    assert(netif_ip6_addr_state(&net, 0) == IP6_ADDR_INVALID);
    assert(infra_configured() == automatic);
    net.flags = NETIF_FLAG_UP | NETIF_FLAG_LINK_UP;
    // A previously detected conflict stays latched until lwIP clears the slot.
    net.ip6_addr_state[0] = IP6_ADDR_DUPLICATED;
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK);
    assert(linklocal_warnings == warnings);
    step(ms);
    assert(linklocal_warnings == warnings + 1);
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK);
    step(ms);
    assert(linklocal_warnings == warnings + 1);
    assert(linklocal_attempts == before && net.ip6_addr_state[0] == IP6_ADDR_DUPLICATED);
    assert(automatic ? !lab_auto_ready() : !assigned && !manual_ready_session);

    // A down sample ends this warning episode even if slot zero still
    // reports the previous duplicate. Exercise admin and carrier separately.
    net.flags = automatic ? NETIF_FLAG_UP : NETIF_FLAG_LINK_UP;
    step(ms);
    step(ms);
    assert(linklocal_warnings == warnings + 1);
    net.flags = NETIF_FLAG_UP | NETIF_FLAG_LINK_UP;
    step(ms);
    step(ms);
    assert(linklocal_warnings == warnings + 2);

    // A fresh DAD attempt can discover a new conflict without a down sample.
    net.ip6_addr_state[0] = IP6_ADDR_TENTATIVE;
    step(ms);
    assert(linklocal_warnings == warnings + 2);
    net.ip6_addr_state[0] = IP6_ADDR_DUPLICATED;
    step(ms);
    step(ms);
    assert(linklocal_warnings == warnings + 3 && linklocal_attempts == before);
    assert(automatic ? !lab_auto_ready() : !assigned && !manual_ready_session);

    // A short cable cycle can finish between samples.
    infra_disconnect();
    assert(linklocal_warnings == warnings + 3);
    step(ms);
    step(ms);
    assert(linklocal_warnings == warnings + 4 && linklocal_attempts == before);

    // Start a clean connection with no successful IPv6 setup callback.
    net.ip6_addr_state[0] = IP6_ADDR_INVALID;
    fail_callback = true;
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_MEM);
    fail_callback = false;
    assert(linklocal_attempts == before);
    step(ms);
    assert(linklocal_attempts == before + 1 && net.ip6_addr_state[0] == IP6_ADDR_TENTATIVE);
    const u8_t waiting[] = {IP6_ADDR_TENTATIVE, IP6_ADDR_TENTATIVE_1};
    for (size_t i = 0; i < sizeof(waiting) / sizeof(waiting[0]); ++i) {
        net.ip6_addr_state[0] = waiting[i];
        step(ms);
        assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK);
        step(ms);
        assert(linklocal_attempts == before + 1 && net.ip6_addr_state[0] == waiting[i]);
        if (automatic) {
            assert(!current.up && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
        } else {
            assert(!assigned && !manual_ready_session && !infra_reverse_on(NULL));
            assert(!infra_service_on(NULL, SERVICE_UDP, 5683));
        }
    }
    net.ip6_addr_state[0] = IP6_ADDR_PREFERRED;
    step(ms);
    assert(automatic ? lab_auto_ready() : assigned && manual_ready_session);
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK);
    step(ms);
    assert(linklocal_attempts == before + 1 && net.ip6_addr_state[0] == IP6_ADDR_PREFERRED);
    assert(linklocal_warnings == warnings + 4);
    if (automatic) {
        assert(current.up && lab_auto_ready() && lab_route(thread_prefix) == THREAD);
    } else {
        assert(assigned && manual_ready_session == lab_generation() + 1);
    }
}

static unsigned manual_starts, manual_stops;
static bool change_on_start, fail_manual_start;

static void manual_start_tests(void)
{
    atomic_int mode = IDLE;
    restore_bind(&net, &net);
    role = OT_DEVICE_ROLE_ROUTER;
    assert(start_manual_routing(&mode) == OT_ERROR_INVALID_STATE && mode == IDLE);
    role = OT_DEVICE_ROLE_LEADER;
    fail_lock_in = 1;
    assert(start_manual_routing(&mode) == OT_ERROR_FAILED && mode == IDLE && !manual_starts);
    fail_manual_start = true;
    assert(start_manual_routing(&mode) == OT_ERROR_FAILED && mode == IDLE);
    fail_manual_start = false;
    fail_lock_in = 2;
    assert(start_manual_routing(&mode) == OT_ERROR_FAILED && mode == IDLE);
    lose_instance_in = 2;
    assert(start_manual_routing(&mode) == OT_ERROR_INVALID_STATE && mode == IDLE);
    change_on_start = true;
    assert(start_manual_routing(&mode) == OT_ERROR_INVALID_STATE && mode == IDLE);
    change_on_start = false;
    dataset.mTlvs[0]--;
    assert(!started && !locked && manual_starts == 4 && manual_stops == 4);
    assert(!enabled && !mesh_added && !route_added && !registrations && !rx);
    puts("PASS  manual driver, lock, instance and identity failures before publication leave no routes");
}

static void manual_tests(void)
{
#ifdef LAB_SRP
    extern void test_srp(otInstance *);
    otInstance *instance = (otInstance *)&net; // opaque token for the fake OT API
    test_srp(instance);
    assert(!infra_srp_on(instance));
#endif
    assert(!infra_reverse_on(NULL));
    infra_disconnect(); // no worker or queue yet
    manual_start_tests();
    fail_queue_create = true;
    assert(infra_publish(NULL) == OT_ERROR_NO_BUFS && !rx && !enabled);
    fail_queue_create = false;
    fail_task_create = true;
    assert(infra_publish(NULL) == OT_ERROR_NO_BUFS && rx && !enabled);
    fail_task_create = false;
    assert(!mesh_added && !route_added && !registrations);
    atomic_int mode = IDLE;
    fail_register = true;
    assert(start_manual_routing(&mode) == OT_ERROR_FAILED && mode == IDLE);
    assert(!started && !enabled && !mesh_added && !route_added && withdrawal_pending);
    assert(manual_starts == 5 && manual_stops == 5);
    fail_register = false;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!withdrawal_pending && registrations == 3);
    registrations = 0;
    assert(start_manual_routing(&mode) == OT_ERROR_NONE && mode == MANUAL);
    fail_lock_in = 1;
    assert(start_manual_routing(&mode) == OT_ERROR_FAILED && mode == MANUAL);
    assert(start_manual_routing(&mode) == OT_ERROR_NONE && mode == MANUAL);
    assert(started && manual_starts == 6 && manual_stops == 5);
    puts("PASS  manual register failure rolls back and retries withdrawal, repeat publish keeps driver");
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
    assert(enabled && mesh_added && route_added && registrations == 1);
    assert(!infra_reverse_on(NULL));
    assert(!infra_service_on(NULL, SERVICE_UDP, 5683));
    assert(!infra_service_reports_on(NULL) && !lab_service_reports_enabled());
    net.flags = NETIF_FLAG_LINK_UP; // Admin down, even with physical carrier.
    net.ip6_addr_state[0] = IP6_ADDR_INVALID;
    step(0);
    assert(!assigned && net.ip6_addr_state[0] == IP6_ADDR_INVALID);
    missed_ethernet_up(false, 0);
    puts("PASS  manual worker repairs missed link-local setup and gates grants on DAD");
    unsigned generation = lab_generation();
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    assert(assigned && enabled && registrations == 1 && !rx->count);
    assert(lab_generation() == generation);

    uint8_t proto;
    uint16_t port;
    assert(infra_service_reports_on(NULL) && lab_service_reports_enabled());
    assert(lab_service_enabled(&proto, &port) && proto == SERVICE_UDP && port == 5540);
    assert(infra_service_on(NULL, SERVICE_UDP, 5540) && !lab_service_reports_enabled());
    assert(infra_service_reports_on(NULL));
    lab_service_off();
    assert(!lab_service_reports_enabled() && !lab_service_enabled(NULL, NULL));
    assert(infra_service_on(NULL, SERVICE_UDP, 5683) && !lab_reverse_enabled());
    assert(infra_reverse_on(NULL) && lab_reverse_enabled());
    assert(lab_service_enabled(NULL, NULL));
#ifdef LAB_SRP
    assert(infra_srp_on(instance));
#endif
    dataset.mTlvs[0]++;
    assert(!infra_service_on(NULL, SERVICE_TCP, 8080));
    assert(!lab_service_enabled(NULL, NULL) && !lab_reverse_enabled());
    assert(!infra_service_reports_on(NULL) && !lab_service_reports_enabled());
    assert(!infra_reverse_on(NULL) && !lab_reverse_enabled());
#ifdef LAB_SRP
    assert(!infra_srp_on(instance)); // changed dataset before callback
    assert(otSrpServerGetState(instance) == OT_SRP_SERVER_STATE_DISABLED);
#endif
    dataset.mTlvs[0]--;
    assert(infra_reverse_on(NULL));
    lab_reverse_off();
    assert(!lab_reverse_enabled());
    assert(infra_reverse_on(NULL));
    // Disconnect between authorization and the final grant, then fail a
    // reconciliation callback. A stale grant must not survive either.
    disconnect_on_read = true;
    assert(!infra_reverse_on(NULL));
    assert(!infra_reverse_on(NULL));
    assert(!lab_reverse_enabled());
    assert(rx->count == 1 && manual_link_lost);
    fail_callback = true;
    step(10);
    assert(manual_link_lost && assigned);
    fail_callback = false;
    step(20);
    assert(!manual_link_lost && assigned && manual_adds == 2 && manual_removes == 1);
    assert(!lab_reverse_enabled());

    net.flags &= ~NETIF_FLAG_LINK_UP;
    infra_disconnect();
    step(30);
    assert(!assigned && enabled && manual_removes == 2);
    net.flags |= NETIF_FLAG_LINK_UP;
    fail_manual_add = true;
    step(40);
    step(50);
    assert(!assigned && manual.owned == -1);
    fail_manual_add = false;
    step(60);
    assert(assigned && manual_adds == 3 && registrations == 1);
    // No event. A failed inspection must revoke both permissions even
    // when the carrier is back before the next successful callback.
    assert(infra_reverse_on(NULL) && infra_service_on(NULL, SERVICE_UDP, 5683));
    net.flags &= ~NETIF_FLAG_LINK_UP;
    fail_callback = true;
    step(61);
    assert(!lab_reverse_enabled() && !lab_service_enabled(NULL, NULL));
    assert(manual_link_lost && assigned && !infra_reverse_on(NULL));
    net.flags |= NETIF_FLAG_LINK_UP;
    step(62);
    assert(!infra_service_on(NULL, SERVICE_TCP, 8080));
    fail_callback = false;
    step(63);
    assert(!manual_link_lost && assigned && manual_adds == 4 && manual_removes == 3);
    assert(infra_reverse_on(NULL) && infra_service_reports_on(NULL));
    net.flags &= ~NETIF_FLAG_LINK_UP;
    step(64);
    assert(!assigned && !lab_reverse_enabled() && !lab_service_reports_enabled());
    net.flags |= NETIF_FLAG_LINK_UP;
    step(65);
    assert(!lab_service_reports_enabled() && !lab_service_enabled(NULL, NULL));
    // An owned address can become tentative while carrier stays up.
    assert(infra_reverse_on(NULL) && infra_service_on(NULL, SERVICE_UDP, 5683));
    fail_address = true;
    step(66);
    assert(assigned && !lab_reverse_enabled() && !lab_service_enabled(NULL, NULL));
    net.flags &= ~NETIF_FLAG_LINK_UP;
    step(67);
    net.flags |= NETIF_FLAG_LINK_UP;
    fail_address = false;
    step(68);
    assert(!lab_service_enabled(NULL, NULL));
    assert(assigned && !lab_reverse_enabled());
    assert(infra_reverse_on(NULL));
#ifdef LAB_SRP
    assert(infra_srp_on(instance));
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, instance);
    assert(otSrpServerGetState(instance) == OT_SRP_SERVER_STATE_DISABLED);
#else
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
#endif
    assert(!lab_reverse_enabled());
    assert(!enabled && !mesh_added && !route_added && registrations == 2);
    fail_callback = true;
    step(0);
    fail_callback = false;
    step(500);
    assert(!assigned);
    role = OT_DEVICE_ROLE_LEADER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!enabled);
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    dataset.mTlvs[0]++;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
    assert(!enabled && !mesh_added && !route_added);
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    cancel_during_add = true;
    step(0);
    cancel_during_add = false;
    assert(!assigned && !enabled && !mesh_added && !route_added);
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    mesh_added = route_added = false; // already absent
    infra_thread_changed(OT_CHANGED_THREAD_EXT_PANID, NULL);
    assert(!enabled && !withdrawal_pending);
    const otDeviceRole restored[] = {OT_DEVICE_ROLE_LEADER, OT_DEVICE_ROLE_ROUTER, OT_DEVICE_ROLE_CHILD};
    for (unsigned i = 0; i < sizeof(restored) / sizeof(restored[0]); i++) {
        assert(infra_publish(NULL) == OT_ERROR_NONE);
        unsigned before = registrations;
        role = i ? OT_DEVICE_ROLE_DISABLED : OT_DEVICE_ROLE_DETACHED;
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
        assert(!enabled && !mesh_added && !route_added && withdrawal_pending);
        assert(registrations == before);
        role = restored[i];
        fail_register = true;
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
        assert(!enabled && withdrawal_pending && registrations == before + 1);
        fail_register = false;
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
        assert(!enabled && !withdrawal_pending && registrations == before + 2);
        role = OT_DEVICE_ROLE_LEADER;
    }
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    fail_register = true;
    infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
    assert(!enabled && withdrawal_pending && !mesh_added && !route_added);
    fail_register = false;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!enabled && !withdrawal_pending);
    fail_route = true;
    assert(infra_publish(NULL) == OT_ERROR_NO_BUFS);
    fail_route = false;
    assert(!enabled && !mesh_added && !route_added);

    assert(infra_publish(NULL) == OT_ERROR_NONE);
    duplicate_gateway = true;
    step(1000);
    assert(!enabled && !assigned && !mesh_added && !route_added);
    unsigned cancelled = registrations;
    step(1500);
    assert(registrations == cancelled);
    duplicate_gateway = false;
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    step(2000);
    assert(enabled && assigned && mesh_added && route_added);

    // A stale DAD result must not cancel a newer publication.
    duplicate_gateway = replace_after_duplicate = true;
    step(2500);
    duplicate_gateway = replace_after_duplicate = false;
    step(3000);
    assert(enabled && assigned && mesh_added && route_added);
    dataset.mTlvs[0]++;
    assert(infra_publish(NULL) == OT_ERROR_INVALID_STATE);
    step(3500);
    assert(!enabled && !assigned && !mesh_added && !route_added);
    puts("PASS  repeated publish, duplicate cancellation, recovery and stale DAD result");
    for (int i = 0; i < 2; i++) {
        assert(infra_publish(NULL) == OT_ERROR_NONE);
        step(3501);
        unsigned failures = atomic_load(&apply_failures);
        assert(infra_reverse_on(NULL) && infra_service_on(NULL, SERVICE_UDP, 5683));
        duplicate_gateway = true;
        if (i) lose_instance_in = 1;
        else fail_lock_in = 1;
        step(3502);
        duplicate_gateway = false;
        assert(!locked && !fail_lock_in && !lose_instance_in);
        assert(enabled && !assigned && !lab_reverse_enabled() && !lab_service_enabled(NULL, NULL));
        assert(lab_route(thread_prefix) == OTHER && lab_route(ethernet_host) == OTHER);
        fail_lock_in = 1;
        step(3503);
        assert(!fail_lock_in && enabled && !assigned && !infra_reverse_on(NULL));
        assert(lab_route(thread_prefix) == OTHER && lab_route(ethernet_host) == OTHER);
        assert(atomic_load(&apply_failures) == failures + 2);
        step(3504);
        assert(!enabled && !assigned && !mesh_added && !route_added);
        step(3505);
    }
    // If a role change cancels the old publication while access is
    // unavailable, do not apply the pending result to its replacement.
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    duplicate_gateway = true;
    fail_lock_in = 1;
    step(3506);
    duplicate_gateway = false;
    assert(enabled && !assigned);
    infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
    assert(!enabled && infra_publish(NULL) == OT_ERROR_NONE);
    assert(lab_route(thread_prefix) == OTHER);
    fail_address = true;
    step(3506);
    assert(enabled && assigned && lab_route(thread_prefix) == OTHER);
    fail_address = false;
    step(3507);
    assert(enabled && assigned && infra_reverse_on(NULL));
    assert(lab_route(thread_prefix) == THREAD && lab_route(ethernet_host) == ETHERNET);
    fail_callback = true;
    fail_lock_in = 1;
    step(3508);
    assert(!lab_reverse_enabled() && !infra_reverse_on(NULL) && manual_link_lost);
    fail_callback = false;
    step(3509);
    assert(!manual_link_lost && assigned && !lab_reverse_enabled());
    infra_thread_changed(OT_CHANGED_THREAD_NETWORK_NAME, NULL);
    step(3510);
    assert(!enabled && !assigned);
    // A replacement before the callback owns the duplicate it reports.
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    duplicate_gateway = replace_before_duplicate = true;
    step(3511);
    duplicate_gateway = replace_before_duplicate = false;
    assert(!enabled && !assigned && !mesh_added && !route_added);
    step(3512);
    puts("PASS  manual worker survives missing lock or instance during duplicate cancellation");
#ifdef LAB_SRP_MDNS
    assert(!start_discovery(instance));
    assert(infra_publish(instance) == OT_ERROR_NONE);
#ifdef LAB_BTMF
    assert(!start_btmf(instance)); // no Ethernet address yet
    unsigned reads = dataset_reads;
    step(3600);
    assert(dataset_reads == reads + 1);
    assert(!lab_srp_owned(instance) && start_btmf(instance));
    reads = dataset_reads;
    unsigned drains = group_drains;
    unsigned manual_checks = btmf_checks;
    assert(step(3700) <= 100 && btmf_active && group_drains == drains + 1);
    assert(btmf_checks == manual_checks + 1 && !pinned_starts);
    assert(membership_checks == btmf_checks);
    assert(dataset_reads == reads + 1);
    fail_dataset_read = true;
    step(3710);
    assert(!fail_dataset_read && !btmf_active && btmf_closing);
    step(3720);
    assert(!lab_btmf_busy() && start_btmf(instance));
    fail_manual_add = true;
    step(3800);
    assert(!btmf_active && !start_btmf(instance));
    fail_manual_add = false;
#endif
    assert(!start_discovery(instance)); // SRP is opt-in
    assert(infra_srp_on(instance) && !start_discovery(instance)); // gateway pending
    unsigned polls = mdns_polls;
    assert(step(4000) == 100 && mdns_polls == polls + 1);
#ifdef LAB_BTMF
    assert(!lab_btmf_busy() && btmf_starts == 2);
    puts("PASS  manual BTMF requires a ready gateway and does not restart on address recovery");
#endif
    fail_init = true;
    assert(!start_discovery(instance) && !mdns_active && !discovery_index);
    fail_init = false;
    fail_state = true;
    assert(!start_discovery(instance) && !mdns_active && !discovery_index);
    fail_state = false;
    assert(start_discovery(instance) && mdns_active && discovery_up);
    unsigned checks = socket_checks;
    assert(step(4001) == 100 && socket_checks == checks + 1 && mdns_active);
    assert(start_discovery(instance) && discovery_starts == 1);
    assert(!request_discovery(instance, true) && mdns_active && lab_srp_owned(instance));
    fail_socket = true;
    assert(!start_discovery(instance) && !mdns_active && !discovery_up);
    step(4010);
    assert(!mdns_active && !discovery_up && !discovery_index);
    fail_socket = false;
    assert(start_discovery(instance));
    net.num++;
    step(4020);
    assert(!mdns_active && !discovery_up);
    assert(start_discovery(instance) && discovery_index == netif_get_index(&net));
    esp_openthread_lock_acquire(portMAX_DELAY);
    infra_mdns_off(instance);
    esp_openthread_lock_release();
    assert(!mdns_active && !discovery_up && lab_srp_owned(instance));
    assert(start_discovery(instance) && discovery_up);
    puts("PASS  manual discovery binds the live interface without enabling automatic routing");
    assert(infra_reverse_on(instance) && infra_service_on(instance, SERVICE_UDP, 5683));
    polls = mdns_polls;
    fail_lock_in = 1;
    step(4030);
    assert(!fail_lock_in && mdns_polls == polls && !lab_reverse_enabled() && !lab_service_enabled(NULL, NULL));
    lose_instance_in = 1;
    step(4040);
    assert(!lose_instance_in && mdns_polls == polls && !infra_reverse_on(instance));
    step(4050);
    assert(!mdns_active && !discovery_up && lab_srp_owned(instance));
    assert(start_discovery(instance) && discovery_up);
    puts("PASS  manual worker retires missed discovery on the next valid sample");
    assert(infra_reverse_on(instance) && infra_service_on(instance, SERVICE_UDP, 5683));
    fail_manual_add = true;
    step(4100);
    assert(!lab_reverse_enabled() && !lab_service_enabled(NULL, NULL));
    assert(!mdns_active && !discovery_up && lab_srp_owned(instance));
    fail_manual_add = false;
    step(4200);
    assert(!mdns_active); // address recovery never grants permission
    lose_on_bind = true;
    assert(!start_discovery(instance) && !mdns_active);
    lose_on_bind = false;
    step(4300);
    assert(start_discovery(instance));
    dataset.mTlvs[0]++;
    step(4400); // identity check before notification
    assert(!mdns_active);
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, instance);
    assert(!enabled && !lab_srp_owned(instance));
    step(4500);
    puts("PASS  mDNS worker checks gateway readiness, disconnect during bind and dataset replacement");
#endif
}
static otError reject_restore(otInstance *ot)
{
    assert(locked && !armed && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    return OT_ERROR_INVALID_STATE;
}

#ifdef LAB_SRP_MDNS
#ifdef LAB_SRP_INTERPOSE
// The host fake exports __real_ symbols. Exercise the CLI wrappers directly.
void __wrap_otSrpServerSetEnabled(otInstance *, bool);
void __wrap_otSrpServerSetAutoEnableMode(otInstance *, bool);
#endif

static void begin_follow(otInstance *ot, int64_t at)
{
    esp_openthread_lock_acquire(portMAX_DELAY);
    assert(infra_srp_on(ot) && infra_mdns_follow(ot));
    esp_openthread_lock_release();
    assert(mdns_active && infra_mdns_required(ot) && follow.state == FOLLOW_ACTIVE);
    replace_omr = !replace_omr;
    step(at);
    assert(!mdns_active && !lab_srp_owned(ot) && lab_auto_ready());
    assert(follow.state == FOLLOW_PENDING);
}

static void follow_tests(otInstance *ot)
{
    begin_follow(ot, 4000);
#ifdef LAB_SRP_INTERPOSE
    // Idle no-ops and another instance's activity preserve this grant.
    esp_openthread_lock_acquire(portMAX_DELAY);
    otInstance *other = (otInstance *)&other;
    __wrap_otSrpServerSetEnabled(other, true);
    __wrap_otSrpServerSetEnabled(other, false);
    __wrap_otSrpServerSetAutoEnableMode(ot, false);
    esp_openthread_lock_release();
#endif
    close_pending = true;
    for (int t = 4500; t < 7000; t += 500) step(t);
    close_pending = false;
    step(6999);
    assert(!mdns_active && !lab_srp_owned(ot));
    step(7000);
    assert(mdns_active && lab_srp_owned(ot) && infra_mdns_required(ot) && follow.state == FOLLOW_ACTIVE);
    assert(lab_route(thread_prefix) == OTHER);
    // The new server can still be waiting on Network Data. A second
    // start while STOPPED must not tear down its publishing session.
    esp_openthread_lock_acquire(portMAX_DELAY);
    assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_STOPPED);
    assert(lab_srp_start(ot) && mdns_active);
    // External disable and immediate SRP-only retry before the worker
    // observes the interruption must not carry the old publisher over.
#ifdef LAB_SRP_INTERPOSE
    __wrap_otSrpServerSetEnabled(ot, false);
#else
    otSrpServerSetEnabled(ot, false);
#endif
    assert(infra_srp_on(ot) && lab_srp_owned(ot));
    assert(!mdns_active && !infra_mdns_required(ot) && follow.state == FOLLOW_OFF);
    esp_openthread_lock_release();
    step(7050);
    assert(!mdns_active && lab_srp_owned(ot));
    esp_openthread_lock_acquire(portMAX_DELAY);
    assert(infra_mdns_follow(ot));
    esp_openthread_lock_release();
    // An armed follow can cover a later independent change, but a second
    // switch while pending must not restart the old service.
    replace_omr = false;
    step(7100);
    assert(follow.state == FOLLOW_PENDING);
    replace_omr = true;
    step(7200);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    for (int t = 7700; t <= 10700; t += 500) step(t);
    assert(!mdns_active && !lab_srp_owned(ot));

    begin_follow(ot, 11000);
    step(12001); // missed observations
    assert(follow.state == FOLLOW_OFF);
    begin_follow(ot, 13000);
    no_omr = true;
    step(13100);
    no_omr = false;
    step(13200);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    begin_follow(ot, 14000);
    esp_openthread_lock_acquire(portMAX_DELAY);
    infra_mdns_off(ot);
    esp_openthread_lock_release();
    for (int t = 14500; t <= 17500; t += 500) step(t);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot));

    begin_follow(ot, 18000);
    refuse_bind = true;
    for (int t = 18500; t <= 21000; t += 500) step(t);
    refuse_bind = false;
    step(21100);
    assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
    begin_follow(ot, 22000);
    for (int t = 22500; t <= 24500; t += 500) step(t);
    fail_socket = true;
    step(25000); // asynchronous failure during restart
    fail_socket = false;
    step(25100);
    assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
    assert(infra_srp_on(ot) && infra_mdns_follow(ot));
    fail_socket = true;
    replace_omr = !replace_omr;
    step(26000); // no recovery from an unconfirmed old socket
    fail_socket = false;
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    replace_omr = false;
    step(26100);
    extern void test_srp_set_state(otSrpServerState);
    begin_follow(ot, 27000);
    test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
    step(27100);
    assert(follow.state == FOLLOW_OFF && otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING);
    test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
    begin_follow(ot, 28000);
    external_mdns = true;
    step(28100);
    external_mdns = false;
    for (int t = 28500; t <= 31500; t += 500) step(t);
    assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
    begin_follow(ot, 32000);
    for (int t = 32500; t <= 34500; t += 500) step(t);
    change_omr_after_apply = true;
    step(35000);
    assert(!change_omr_after_apply && follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    step(35100);
    assert(lab_route(thread_prefix) == THREAD);

    begin_follow(ot, 36000);
    neighbor = false;
    step(36100);
    neighbor = true;
    step(36200);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot) && lab_auto_ready());
    // Restore the original OMR before the independent supersession case.
    // A silent dataset change while pending now cancels the entire session.
    replace_omr = false;
    step(37000);
    assert(infra_srp_on(ot) && infra_mdns_follow(ot));
    assert(request_discovery(ot, true) && follow.state == FOLLOW_OFF);
    replace_omr = true;
    step(38000);
    assert(!mdns_active && !lab_srp_owned(ot));
    replace_omr = false;
    step(38100);
    // An Ethernet prefix change must never be classified as a
    // Thread-only replacement, even with the same netif and link epoch.
    assert(infra_srp_on(ot) && infra_mdns_follow(ot));
    replace_lan = replace_omr = true;
    step(39000);
    assert(lab_auto_ready() && follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    replace_lan = replace_omr = false;
    step(39100);
    assert(!mdns_active && lab_route(thread_prefix) == THREAD);

    // A second prefix change can be visible only after applying a route,
    // then reversed before the next worker iteration.
    begin_follow(ot, 40000);
    change_omr_after_apply = true;
    step(40500);
    assert(!change_omr_after_apply && !replace_omr);
    replace_omr = true;
    for (int t = 41000; t <= 43000; t += 500) step(t);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot) && !mdns_active && lab_auto_ready());

    begin_follow(ot, 44000);
    for (int t = 44500; t < 47000; t += 500) step(t);
    lose_neighbor_after_apply = true;
    step(47000);
    assert(!lose_neighbor_after_apply && !neighbor);
    neighbor = true;
    step(47100);
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(ot) && !mdns_active && lab_auto_ready());
    puts("PASS  pending discovery rejects a stale prefix sample and last-neighbor loss during restart");
    // A late release cannot revive a consumed follow request.
    begin_follow(ot, 48000);
    close_pending = true;
    for (int t = 48500; t <= 51000; t += 500) step(t);
    assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
    close_pending = false;
    step(51500);
    assert(!mdns_active && !lab_srp_owned(ot));
    replace_omr = false;
    step(52000);
    puts("PASS  automatic discovery requires socket release before rearm");
#ifdef LAB_SRP_INTERPOSE
    // Another controller can take and release SRP entirely between polls.
    // Both services look idle again, but the old follow grant must expire.
    for (int mode = 0; mode < 2; ++mode) {
        int at = 53000 + mode * 4000;
        begin_follow(ot, at);
        esp_openthread_lock_acquire(portMAX_DELAY);
        if (mode == 0) {
            __wrap_otSrpServerSetEnabled(ot, true);
            assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_STOPPED);
            __wrap_otSrpServerSetEnabled(ot, false);
        } else {
            __wrap_otSrpServerSetAutoEnableMode(ot, true);
            assert(otSrpServerIsAutoEnableMode(ot));
            __wrap_otSrpServerSetAutoEnableMode(ot, false);
        }
        assert(lab_srp_idle(ot) && lab_srp_mdns_idle(ot));
        esp_openthread_lock_release();
        for (int t = at + 500; t <= at + 3500; t += 500) {
            step(t);
            assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot) && lab_auto_ready());
        }
    }
#endif
    // A preferred link-local address can change without a carrier edge
    // while the old socket is closed. Even one changed sample cancels follow.
    uint8_t *slot = (uint8_t *)ip_2_ip6(&net.ip6_addr[0])->addr;
    uint8_t saved[16];
    memcpy(saved, slot, sizeof(saved));
    memcpy(slot, (uint8_t[16]){0xfe, 0x80, [15] = 1}, 16);
    step(61000);
    for (int at = 62000; at <= 66000; at += 4000) {
        int changed = at == 62000 ? 500 : 3000; // First poll, then the restart deadline.
        begin_follow(ot, at);
        unsigned link = lab_link_epoch();
        for (int elapsed = 500; elapsed <= 3500; elapsed += 500) {
            slot[15] = elapsed == changed ? 2 : 1;
            step(at + elapsed);
            assert(lab_auto_ready() && lab_link_epoch() == link && current.addr[0].mFields.m8[15] == slot[15]);
            assert(follow.state == (elapsed < changed ? FOLLOW_PENDING : FOLLOW_OFF));
            assert(!mdns_active && !lab_srp_owned(ot));
        }
    }
    begin_follow(ot, 70000);
    for (int elapsed = 500; elapsed < 3000; elapsed += 500) step(70000 + elapsed);
    replace_slot_after_apply = true;
    step(73000);
    assert(!replace_slot_after_apply && slot[15] == 2 && current.addr[0].mFields.m8[15] == 1);
    assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
    step(73500);
    assert(!mdns_active && !lab_srp_owned(ot));
    replace_omr = !replace_omr;
    memcpy(slot, saved, sizeof(saved));
    step(74000);
    puts("PASS  pending discovery rejects Ethernet link-local replacement without a carrier edge");

    // A console can start a new session on the installed replacement
    // before the worker reacquires the OT lock to process that swap.
    esp_openthread_lock_acquire(portMAX_DELAY);
    assert(infra_srp_on(ot) && infra_mdns_follow(ot));
    esp_openthread_lock_release();
    rearm_follow_after_apply = true;
    replace_omr = !replace_omr;
    step(74500);
    assert(!rearm_follow_after_apply && mdns_active && follow.state == FOLLOW_ACTIVE);
    replace_omr = !replace_omr;
    step(75000);
    assert(follow.state == FOLLOW_PENDING && !mdns_active && !lab_srp_owned(ot));
    for (int t = 75500; t <= 78000; t += 500) step(t);
    assert(mdns_active && follow.state == FOLLOW_ACTIVE && infra_mdns_required(ot));
    esp_openthread_lock_acquire(portMAX_DELAY);
    infra_mdns_off(ot);
    lab_srp_stop(ot);
    esp_openthread_lock_release();
    puts("PASS  fresh discovery follow survives the preceding OMR swap");
    puts("PASS  explicit discovery follow waits for stable OMR and cancels on loss or supersession");
}

static void auto_discovery_tests(otInstance *instance)
{
    unsigned before = downs, starts = discovery_starts, polls = mdns_polls;
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING && installed.valid && current.up);
    assert(!start_discovery(instance));
    assert(infra_srp_on(instance) && start_discovery(instance) && mdns_active);
    unsigned checks = socket_checks;
    assert(step(3004) == 100 && mdns_polls == polls + 1 && mdns_active);
    assert(socket_checks == checks + 2);
    esp_openthread_lock_acquire(portMAX_DELAY);
    infra_mdns_off(instance);
    esp_openthread_lock_release();
    assert(!mdns_active && lab_srp_owned(instance) && downs == before);
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING && current.up && lab_route(thread_prefix) == THREAD);

    assert(start_discovery(instance));
    fail_socket = true;
    step(3005);
    fail_socket = false;
    assert(!mdns_active && lab_srp_owned(instance) && downs == before);
    assert(request_discovery(instance, true) && infra_mdns_required(instance));
    assert(infra_srp_on(instance) && infra_mdns_required(instance));
    fail_socket = true;
    step(3005);
    fail_socket = false;
    assert(!mdns_active && !lab_srp_owned(instance) && !infra_mdns_required(instance));
    assert(!start_discovery(instance) && lab_auto_ready() && downs == before);
    assert(infra_srp_on(instance) && !infra_mdns_required(instance));
    refuse_bind = true;
    assert(!request_discovery(instance, true) && !lab_srp_owned(instance));
    refuse_bind = false;
    assert(infra_srp_on(instance) && request_discovery(instance, true));
    esp_openthread_lock_acquire(portMAX_DELAY);
    infra_mdns_off(instance);
    esp_openthread_lock_release();
    step(3005);
    assert(!mdns_active && lab_srp_owned(instance) && !infra_mdns_required(instance));
    assert(request_discovery(instance, true) && start_discovery(instance));
    assert(!infra_mdns_required(instance) && lab_srp_owned(instance));
    puts("PASS  required mDNS withdraws automatic SRP on socket failure without disabling routes");
    assert(request_discovery(instance, true));
    no_omr = true;
    step(3006);
    assert(!installed.valid && !mdns_active && !lab_srp_owned(instance));
    assert(!infra_srp_on(instance) && !start_discovery(instance));
    no_omr = false;
    step(3007);
    assert(installed.valid && !mdns_active && !lab_srp_owned(instance));
    assert(!start_discovery(instance));
    assert(infra_srp_on(instance) && start_discovery(instance));
    assert(discovery_starts == starts && downs == before && state == OT_BORDER_ROUTING_STATE_RUNNING);

    // Change the favored OMR with no invalid gap, netif change or link event.
    unsigned link = lab_link_epoch(), generation = lab_generation(), epoch = lab_discovery_epoch();
    replace_omr = true;
    step(3007);
    assert(lab_link_epoch() == link && lab_generation() == generation && epoch != lab_discovery_epoch());
    assert(lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    assert(!mdns_active && !lab_srp_owned(instance));
    replace_omr = false;
    step(3007);
    assert(!start_discovery(instance) && lab_route(thread_prefix) == THREAD);
    assert(infra_srp_on(instance) && start_discovery(instance));
    assert(current.up && downs == before && state == OT_BORDER_ROUTING_STATE_RUNNING);
    puts("PASS  live OMR replacement revokes discovery without bouncing automatic routing");

    net.num++;
    step(3008);
    assert(!mdns_active && !start_discovery(instance));
    net.num--;
    assert(infra_srp_on(instance) && start_discovery(instance));
    id++; // OT identity changed before the partition callback was dispatched.
    assert(!start_discovery(instance) && !lab_srp_owned(instance) && !mdns_active);
    assert(!infra_srp_on(instance));
    id--;
    step(3009);
    assert(!mdns_active && lab_route(thread_prefix) == THREAD);
    puts("PASS  automatic discovery shares the running manager and stops on socket, route or index loss");
}

static void delayed_socket_failure_tests(otInstance *ot)
{
    extern void test_srp_set_state(otSrpServerState);
    unsigned before = downs, generation = lab_generation();
    for (int mode = 0; mode < 3; ++mode) {
        bool required = mode != 0, following = mode == 2;
        int64_t at = 3010 + mode * 300;
        assert(lab_srp_idle(ot) && lab_auto_ready());
        esp_openthread_lock_acquire(portMAX_DELAY);
        assert(infra_srp_on(ot));
        test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
        assert(following ? infra_mdns_follow(ot) : infra_mdns_on(ot, required));
        esp_openthread_lock_release();
        assert(step(at) == 100 && mdns_active && lab_srp_owned(ot));
        assert(infra_mdns_required(ot) == required && (follow.state == FOLLOW_ACTIVE) == following);

        // Setup was accepted. Only the next backend poll reports the
        // forced stop. Neither the prefix nor the Ethernet link changed.
        fail_socket = true;
        step(at + 100);
        fail_socket = false;
        assert(!mdns_active && !mdns_required && follow.state == FOLLOW_OFF);
        assert(otSrpServerGetState(ot) == (required ? OT_SRP_SERVER_STATE_DISABLED : OT_SRP_SERVER_STATE_RUNNING));
        assert(lab_srp_owned(ot) == !required);
        step(at + 200);
        assert(!mdns_active && lab_srp_owned(ot) == !required);
        assert(lab_generation() == generation && downs == before && lab_route(thread_prefix) == THREAD);

        // A required publisher cannot simply resume on a server it no
        // longer owns. A fresh SRP start must not inherit its old mode.
        if (required) {
            assert(lab_srp_idle(ot) && !start_discovery(ot));
            test_srp_set_state(OT_SRP_SERVER_STATE_RUNNING);
            assert(!infra_srp_on(ot) && !lab_srp_owned(ot));
            assert(otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_RUNNING);
            test_srp_set_state(OT_SRP_SERVER_STATE_DISABLED);
            assert(infra_srp_on(ot) && !mdns_active && !infra_mdns_required(ot));
        }
        assert(start_discovery(ot) && mdns_active && !infra_mdns_required(ot));
        esp_openthread_lock_acquire(portMAX_DELAY);
        lab_srp_stop(ot);
        esp_openthread_lock_release();
        assert(!mdns_active && lab_srp_idle(ot));
    }
    puts("PASS  delayed mDNS stop withdraws required and follow servers only, without inheriting ownership");
}
#endif

#ifdef LAB_BTMF
static void auto_btmf_tests(otInstance *instance)
{
    assert(!lab_srp_owned(instance) && !mdns_active && lab_auto_ready());
    unsigned checks = btmf_checks, pinned = pinned_starts;
    assert(start_btmf(instance));
    assert(pinned_starts == pinned + 1);
    unsigned starts = btmf_starts, drains = group_drains;
    assert(step(3009) <= 100 && btmf_active && group_drains == drains + 1);
    assert(btmf_checks == checks + 2);
    assert(membership_checks == btmf_checks);
    assert(!lab_srp_owned(instance) && !mdns_active);

    // A live OMR replacement keeps the manager, generation and link intact.
    unsigned epoch = lab_discovery_epoch(), generation = lab_generation(), link = lab_link_epoch();
    replace_omr = true;
    assert(step(3009) <= 100 && !btmf_active && btmf_closing);
    assert(lab_discovery_epoch() != epoch && generation == lab_generation() && link == lab_link_epoch());
    assert(lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_RUNNING);
    replace_omr = false;
    step(3009);
    assert(!lab_btmf_busy() && btmf_starts == starts && lab_auto_ready());

    assert(start_btmf(instance));
    no_omr = true;
    step(3009);
    assert(!btmf_active && !lab_auto_ready() && !start_btmf(instance));
    no_omr = false;
    step(3009);
    assert(!lab_btmf_busy() && btmf_starts == starts + 1 && lab_auto_ready());

    // Invalidate after the initial readiness check but before start returns.
    invalidate_on_btmf_start = true;
    assert(!start_btmf(instance) && !btmf_active && btmf_closing);
    invalidate_on_btmf_start = false;
    step(3009);
    assert(!lab_btmf_busy() && btmf_starts == starts + 2 && lab_auto_ready());
    assert(group_drains == btmf_polls);
    puts("PASS  automatic BTMF polls without SRP and closes on OMR replacement or withdrawal");
}
#endif

// Exercise the real restore task and manager together. Drop the role
// once during driver startup and once during the TCP/IP callback.
static atomic_int restore_state;
static unsigned driver_starts, restore_waits, profile_checks, profile_applies, task_exits;
static otOperationalDatasetTlvs boot_dataset;

bool boot_matches(otInstance *ot)
{
    assert(locked && ot == (otInstance *)&net);
    profile_checks++;
    return lab_same_dataset(&dataset, &boot_dataset);
}

otError boot_apply(otInstance *ot)
{
    assert(locked && restore_state == APPLYING && !armed && !enabled);
    assert(ot == (otInstance *)&net && role == OT_DEVICE_ROLE_ROUTER);
    assert(lab_same_dataset(&dataset, &boot_dataset));
    profile_applies++;
    return OT_ERROR_NONE;
}

int esp_eth_start(esp_eth_handle_t handle)
{
    assert(handle == &net && !locked);
    if (restore_state != STARTING) {
        assert(!enabled && !mesh_added && !route_added);
        manual_starts++;
        if (change_on_start) dataset.mTlvs[0]++;
        return fail_manual_start ? ESP_FAIL : ESP_OK;
    }
    driver_starts++;
    role = OT_DEVICE_ROLE_CHILD;
    return ESP_OK;
}

int esp_eth_stop(esp_eth_handle_t handle)
{
    assert(!locked && handle == &net && restore_state == IDLE);
    manual_stops++;
    restore_driver_stopped(handle);
    return ESP_OK;
}
bool esp_netif_is_netif_up(esp_netif_t *n) { assert(n == &net); return true; }

void vTaskDelay(unsigned ticks)
{
    assert(!locked && ticks == pdMS_TO_TICKS(1000) && restore_state == WAITING);
    assert(!armed && !enabled && !profile_applies && !infra_configured());
    assert(restore_waits < 2);
    assert(role == (restore_waits ? OT_DEVICE_ROLE_DETACHED : OT_DEVICE_ROLE_CHILD));
    restore_waits++;
    role = OT_DEVICE_ROLE_ROUTER;
}

void vTaskDelete(TaskHandle_t task) { assert(!task && !locked); task_exits++; }

static void auto_tests(void)
{
    unsigned baseline_failures = atomic_load(&apply_failures);
    role = OT_DEVICE_ROLE_ROUTER;
    assert(infra_start(change_identity) == OT_ERROR_INVALID_STATE);
    stale = true;
    assert(infra_start(start) == OT_ERROR_INVALID_STATE);
    stale = false;
    bool wait_for_role = true;
    assert(infra_start_with(start, reject_restore, &wait_for_role) == OT_ERROR_INVALID_STATE);
    assert(!wait_for_role);
    const otDeviceRole roles[] = {OT_DEVICE_ROLE_CHILD, OT_DEVICE_ROLE_DETACHED, OT_DEVICE_ROLE_DISABLED};
    for (unsigned i = 0; i < sizeof(roles) / sizeof(roles[0]); ++i) {
        role_after_start = roles[i];
        role = OT_DEVICE_ROLE_ROUTER;
        assert(infra_start_with(change_role, reject_restore, &wait_for_role) == OT_ERROR_INVALID_STATE);
        assert(wait_for_role == (role != OT_DEVICE_ROLE_DISABLED));
        assert(infra_start_with(start, reject_restore, &wait_for_role) == OT_ERROR_INVALID_STATE);
        assert(wait_for_role == (role != OT_DEVICE_ROLE_DISABLED));
        assert(!armed && !enabled && !infra_configured() && !locked);
    }
    role_after_start = OT_DEVICE_ROLE_CHILD;
    role = OT_DEVICE_ROLE_ROUTER;
    assert(infra_start_with(change_both, reject_restore, &wait_for_role) == OT_ERROR_INVALID_STATE);
    assert(!wait_for_role);
    dataset.mTlvs[0]--;
    role = OT_DEVICE_ROLE_ROUTER;
    stale = true;
    assert(infra_start_with(change_role, reject_restore, &wait_for_role) == OT_ERROR_INVALID_STATE);
    assert(!wait_for_role);
    stale = false;
    role = OT_DEVICE_ROLE_ROUTER;
    puts("PASS  startup defers only transient roles and never masks stale prefixes or dataset changes");
    assert(!armed && !enabled && !infra_configured());
    for (unsigned stage = 1; stage <= 3; stage++) {
        fail_lock_in = stage;
        assert(infra_start(start) == OT_ERROR_FAILED);
        assert(!fail_lock_in && !locked && !armed && !enabled && !infra_configured());
        lose_instance_in = stage;
        assert(infra_start(start) == OT_ERROR_INVALID_STATE);
        assert(!lose_instance_in && !locked && !armed && !enabled && !infra_configured());
    }
    puts("PASS  automatic routing stays disabled at every startup lock failure");
    // A disabled manager can be rebound independently of the cached LAN
    // index, including between a failed restore and the next attempt.
    assert(index_lan == netif_get_index(&net));
    manager_index++;
    assert(infra_start_with(start, reject_restore, NULL) == OT_ERROR_INVALID_STATE);
    assert(manager_index == index_lan && !enabled && !armed);
    rebind_in_prepare = true;
    assert(infra_start(start) == OT_ERROR_INVALID_STATE);
    assert(!rebind_in_prepare && !enabled && !armed);
    up_in_prepare = true;
    assert(infra_start(start) == OT_ERROR_INVALID_STATE);
    assert(!up_in_prepare && infra_running && !enabled && !armed);
    renumber_in_prepare = true;
    assert(infra_start(start) == OT_ERROR_INVALID_STATE);
    assert(!renumber_in_prepare && !enabled && !armed);
    net.num--;
    fail_down = true;
    assert(infra_start(start) == OT_ERROR_FAILED);
    fail_down = false;
    assert(!enabled && !armed && !locked && !infra_configured());
    puts("PASS  startup rechecks Ethernet and OpenThread interface binding before activation");
    net.num++; // Ethernet stopped after failed restore, then restarted.
    assert(manager_index != netif_get_index(&net));
#ifdef LAB_SRP_MDNS
    fail_init = true;
    assert(infra_start(start) == OT_ERROR_FAILED);
    assert(index_lan == manager_index && !armed && !enabled);
    fail_init = false;
#endif
    boot_dataset = dataset;
    restore_state = WAITING;
    detach_in_prepare = true;
    restore_bind(&net, &net);
    restore_routing(&restore_state);
    assert(restore_state == AUTO && task_exits == 1 && enabled && armed);
    assert(profile_checks == 3 && profile_applies == 1 && driver_starts == 1 && restore_waits == 2);
    assert(!detach_in_prepare && !partition.stable && lab_route(thread_prefix) == OTHER);
    puts("PASS  restore worker survives demotion at Ethernet start and detachment during route preparation");
    assert(manager_index == netif_get_index(&net) && manager_index == index_lan);
    neighbor = true;
    step(0);
    step(2999);
#ifdef LAB_SRP_MDNS
    otInstance *instance = esp_openthread_get_instance();
    assert(!infra_srp_on(instance) && !start_discovery(instance));
#ifdef LAB_BTMF
    assert(!start_btmf(instance)); // partition still qualifying
#endif
#endif
    assert(weight == 65);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED);
    fail_enable = true;
    step(3000);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && lab_route(thread_prefix) == OTHER);
    assert(!partition.qualified_router);
    fail_enable = false;
    fail_state = true;
    step(3000);
    assert(!current.up && !partition.qualified_router && lab_route(thread_prefix) == OTHER);
    fail_state = false;
    fail_address = true;
    step(3000);
    assert(lab_route(thread_prefix) == OTHER);
    assert(!lab_auto_ready() && !partition.qualified_router && weight == 65);
#ifdef LAB_SRP_MDNS
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING);
    assert(!infra_srp_on(instance) && !start_discovery(instance));
#ifdef LAB_BTMF
    assert(!start_btmf(instance)); // running manager alone is insufficient
#endif
#endif
    fail_address = false;
    // First-install lock and instance failures have their own recovery
    // timeline in missed_post_apply_tests().
    assert(step(3000) == 500);
    assert(lab_route(thread_prefix) == THREAD && partition.qualified_router);
    assert(weight == 66);
    check_refresh = true;
    step(3001);
    assert(!check_refresh && weight == 66);
    weight = 68; // operator override
    no_omr = true;
    step(3002);
    assert(!partition.qualified_router && !lab_auto_ready() && weight == 68);
    no_omr = false;
    step(3002);
    assert(partition.qualified_router && lab_auto_ready() && weight == 68);
    weight = 65;
    step(3003);
    assert(weight == 66);
#ifdef LAB_SRP_MDNS
    auto_discovery_tests(instance);
    delayed_socket_failure_tests(instance);
    follow_tests(instance);
#endif
#ifdef LAB_BTMF
    auto_btmf_tests(instance);
#endif
    // A lost withdrawal must close the old forwarding policy immediately.
    unsigned old_session = lab_generation();
    fail_apply = fail_state = true;
    step(3010);
    assert(weight == 65);
    assert(!current.up && lab_route(thread_prefix) == OTHER);
    assert(lab_generation() != old_session);
    fail_apply = fail_state = false;
    step(3020);
    assert(lab_route(thread_prefix) == THREAD && partition.qualified_router);
    fail_callback = true;
    step(3030);
    assert(lab_route(thread_prefix) == OTHER);
    fail_callback = false;
    step(3040);
    assert(atomic_load(&apply_failures) == baseline_failures + 2);
    assert(lab_route(thread_prefix) == THREAD);
#ifdef LAB_SRP_MDNS
    assert(infra_srp_on(instance) && start_discovery(instance) && mdns_active);
#endif
    fail_apply = true;
    for (int i = 0; i < 5; i++) {
        step(3050 + i);
        assert(lab_route(thread_prefix) == OTHER);
        assert(!partition.qualified_router && weight == 65);
#ifdef LAB_SRP_MDNS
        assert(!mdns_active && !lab_srp_owned(instance));
#endif
        if (i >= 2) assert(state == OT_BORDER_ROUTING_STATE_DISABLED);
    }
    fail_apply = false;
    invalidate_on_apply = true;
    step(3059); // Successful dispatch but obsolete snapshot.
    invalidate_on_apply = false;
    step(3060);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && lab_route(thread_prefix) == OTHER);
    step(3070);
    assert(lab_route(thread_prefix) == THREAD && partition.qualified_router);
#ifdef LAB_SRP_MDNS
    assert(!mdns_active && !lab_srp_owned(instance));
#endif
    puts("PASS  repeated apply failures suspend the manager until lwIP recovers");
    puts("PASS  missed route updates invalidate stale policy until fresh installation");
    assert(otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
    assert(!otPlatInfraIfHasAddress(NULL, index_lan + 1, &current.addr[0]));
    otIp6Address dst = {0};
    uint8_t packet[8] = {0};
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan + 1, &dst, packet, 8) == OT_ERROR_INVALID_ARGS);
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 7) == OT_ERROR_INVALID_ARGS);
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == 1);
    unsigned poll = 500;
    struct pending_nd item = {lab_generation() - 1, nd_receive(&net, NULL)};
    worker_step(item, &poll);
    assert(!atomic_load(&received));
    item = (struct pending_nd){lab_generation(), nd_receive(&net, NULL)};
    worker_step(item, &poll);
    assert(atomic_load(&received) == 1);
#ifdef LAB_BTMF
    assert(start_btmf(instance));
    unsigned starts_before_election = btmf_starts;
#endif
    role = OT_DEVICE_ROLE_LEADER;
    id++;
    child = true;
    unsigned promotion_reads = dataset_reads;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID |
                         OT_CHANGED_ACTIVE_DATASET, NULL);
    assert(dataset_reads == promotion_reads + 1);
    assert(!partition.qualified_router && weight == 65 && lab_auto_ready());
    assert(rx->count == 1);
    assert(!neighbor_ready(NULL, false, 4569));
    assert(neighbor_ready(NULL, false, 4570));
    assert(step(3100) == 100);
    assert(!retries && token != handled && partition.election_until_ms);
    int64_t deadline = partition.election_until_ms;
    unsigned hold = token;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, esp_openthread_get_instance());
    assert(partition.election_until_ms == deadline && token == hold && token != handled);
#ifdef LAB_BTMF
    assert(!btmf_active && !start_btmf(instance));
#endif
    no_omr = true;
    step(3150);
    assert(lab_route(thread_prefix) == OTHER && token != handled);
    child = false;
    step(3175);
    assert(!partition.election_until_ms && token != handled && !retries);
    // The first usable neighbor disappears while Network Data is
    // returning. Keep routing through the debounce but do not inject
    // into a one-way link, even with both prefixes installed again.
    no_omr = false;
    neighbor = false;
    step(3180);
    assert(lab_auto_ready() && partition.missing_until_ms && token != handled && !delivered);
    neighbor = true;
    // A transient router must not shorten the retained-child guard.
    child = true;
    step(3185);
    assert(partition.missing_until_ms && token != handled && !delivered && !retries);
    assert(!neighbor_ready(NULL, false, 4569) && neighbor_ready(NULL, false, 4570));
    child = false;
    router_status = ROUTER_NO_OUTBOUND;
    step(3190);
    assert(token != handled && !delivered && !retries && partition.retry_until_ms == deadline);
    router_status = ROUTER_OK;
    foreign = true;
    step(3200);
    assert(token == handled && delivered == 1 && retries == 0);
    puts("PASS  election release requires simultaneous neighbor and route recovery");
    foreign = false;
    assert(step(3300) == 500);
#ifdef LAB_BTMF
    assert(!lab_btmf_busy() && btmf_starts == starts_before_election);
    puts("PASS  BTMF remains off after partition promotion and route recovery");
#endif
    // An early wake followed by a slow apply crosses the retry time.
    // Resample once, then back off if a foreign query blocks the batch.
    apply_delay_ms = 2;
    assert(step(4049) == 0 && now == 4051);
    assert(retries == 1);
    foreign = true;
    assert(step(now) == 100 && retries == 1);
    foreign = false;
    assert(step(now + 100) == 500);
    step(5000);
    assert(retries == 2);
    unsigned before = downs;
    item = (struct pending_nd){lab_generation(), nd_receive(&net, NULL)};
    assert(xQueueSend(rx, &item, 0));
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    defer_transmit = false;
    infra_disconnect();
    assert(rx->count == 2);
    // An Ethernet frame already waiting in lwIP can hit the input hook
    // after the event task advanced the generation. Carrier has returned,
    // but the down wake has not yet reached the worker.
    assert(netif_is_link_up(&net) && atomic_load(&link_lost));
    receive(NULL);
    assert(rx->count == 2);
    assert(delayed_tx);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == 1);
    // Carrier already returned, but the worker has not retired its old
    // snapshot yet. A late RA from that snapshot must not cross links.
    assert(current.up);
    assert(!otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_FAILED);
    assert(atomic_load(&sent) == 1);
    assert(lab_route(thread_prefix) == OTHER);
    step(5100);
    assert(downs > before && state == OT_BORDER_ROUTING_STATE_RUNNING);
    assert(rx->count == 1 && !current.up);
    step(5600);
    assert(lab_route(thread_prefix) == THREAD);
    before = downs;
    neighbor = false;
    step(6100);
    neighbor = true;
    step(6600);
    assert(downs == before && state == OT_BORDER_ROUTING_STATE_RUNNING);
    assert(atomic_load(&received) == 1 && !rx->count);
    assert(otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == 2);
    assert(lab_route(thread_prefix) == THREAD);
    // Poll sees carrier loss before any Ethernet disconnect event. A queued
    // advertisement and inbound ND must not survive a fast carrier return.
    before = downs;
    unsigned old_epoch = lab_link_epoch();
    // A pending input may run before even the polling fallback notices.
    net.flags &= ~NETIF_FLAG_UP;
    receive(NULL);
    net.flags |= NETIF_FLAG_UP;
    assert(!rx->count);
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    defer_transmit = false;
    for (int i = 0; i < 4; i++) receive(NULL);
    net.flags &= ~NETIF_FLAG_LINK_UP;
    receive(NULL);
    assert(rx->count == 4);
    fail_down = true;
    assert(step(6700) == 0); // immediately resample after polling invalidated the session
    assert(lab_link_epoch() != old_epoch && lab_route(thread_prefix) == OTHER);
    net.flags |= NETIF_FLAG_LINK_UP;
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == 2);
    step(6800);
    assert(!current.up && !partition.qualified_router && lab_route(thread_prefix) == OTHER);
    assert(downs == before);
    fail_down = false;
    step(6900);
    assert(downs == before + 1 && !current.up && lab_route(thread_prefix) == OTHER);
    step(7000);
    assert(!rx->count && atomic_load(&received) == 1);
    assert(current.up && role == OT_DEVICE_ROLE_LEADER && lab_route(thread_prefix) == THREAD);
#ifdef LAB_SRP_MDNS
    begin_follow(instance, 7050);
    replace_omr = false;
#endif
    // Event first, with carrier already back and no queued traffic.
    infra_disconnect();
    fail_down = true;
    step(7100);
    assert(!current.up && atomic_load(&link_lost) && lab_route(thread_prefix) == OTHER);
    // Inspection saw the new link, but OT still owes a down transition.
    receive(NULL);
    assert(!rx->count);
    fail_down = false;
    step(7600);
    assert(!current.up && !atomic_load(&link_lost) && lab_route(thread_prefix) == OTHER);
    // A fresh RA may be needed to acquire routes in the first place.
    receive(NULL);
    assert(rx->count == 1);
    step(8100);
    assert(current.up && lab_route(thread_prefix) == THREAD && atomic_load(&received) == 2);
#ifdef LAB_SRP_MDNS
    assert(follow.state == FOLLOW_OFF && !lab_srp_owned(instance) && !mdns_active);
#endif
    puts("PASS  polled carrier loss fences queued ND and retries a failed down edge");
    old_epoch = lab_link_epoch();
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    defer_transmit = false;
    net.flags &= ~NETIF_FLAG_LINK_UP;
    fail_inspect = true;
    step(8110);
    assert(!current.up && lab_route(thread_prefix) == OTHER && lab_link_epoch() != old_epoch);
    net.flags |= NETIF_FLAG_LINK_UP;
    // A failed inspection never established a TCP/IP barrier. Even after
    // OT acknowledged down, delayed Ethernet input may precede inspection.
    assert(!atomic_load(&link_lost));
    receive(NULL);
    assert(!rx->count);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == 2);
    fail_inspect = false;
    step(8120);
    assert(current.up && lab_route(thread_prefix) == THREAD);
    puts("PASS  stale Ethernet input cannot enter the ND queue during link requalification");
    // Pause disables forwarding before the manager can report down.
    // Carrier polling must still invalidate an already queued advertisement.
    old_epoch = lab_link_epoch();
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    defer_transmit = false;
    fail_down = true;
    role = OT_DEVICE_ROLE_DETACHED;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!enabled && armed && weight == 65);
    net.flags &= ~NETIF_FLAG_LINK_UP;
    step(8190);
    net.flags |= NETIF_FLAG_LINK_UP;
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == 2 && lab_link_epoch() != old_epoch);
    step(8200);
    assert(atomic_load(&link_lost));
    before = downs;
    assert(!enabled && armed && lab_route(thread_prefix) == OTHER);
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(8300);
    step(11300);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && atomic_load(&link_lost));
    fail_down = false;
    step(11310);
    assert(downs > before && !atomic_load(&link_lost) && !current.up);
    step(11320);
    assert(enabled && lab_route(thread_prefix) == THREAD);
    assert(infra_matches_session(NULL, &dataset));
    xpan.m8[0]++;
    assert(!infra_matches_session(NULL, &dataset));
    xpan.m8[0]--;
#ifdef LAB_SRP_MDNS
    assert(infra_srp_on(instance) && start_discovery(instance) && mdns_active);
#endif
    // A rejected manager shutdown is not proof that Ethernet went
    // down. A later physical outage must invalidate queued traffic too.
    old_epoch = lab_link_epoch();
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    defer_transmit = false;
    dataset.mTlvs[0]++;
    assert(!infra_matches_session(NULL, &dataset));
#ifdef LAB_SRP_MDNS
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, instance);
#else
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
#endif
    assert(weight == 65);
    fail_down = true;
    step(11400);
#ifdef LAB_SRP_MDNS
    assert(!mdns_active && !lab_srp_owned(instance));
    assert(!infra_srp_on(instance) && !start_discovery(instance));
    puts("PASS  automatic discovery loses both grants on apply failure and dataset replacement");
#endif
    assert(atomic_load(&link_lost) && lab_link_epoch() == old_epoch);
    net.flags &= ~NETIF_FLAG_LINK_UP;
    step(11410);
    net.flags |= NETIF_FLAG_LINK_UP;
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == 2 && lab_link_epoch() != old_epoch);
    fail_down = false;
    step(11420);
    assert(!atomic_load(&link_lost));
    assert(!armed && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    assert(infra_start(start) == OT_ERROR_NONE);
    step(12000);
    step(15000);
    // OpenThread samples the local weight when it forms the partition,
    // before our role notification and the next worker iteration.
    assert(weight == 66);
    role = OT_DEVICE_ROLE_LEADER;
    neighbor = false;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(step(19999) == 100 && token != handled);
    assert(weight == 65);
    assert(step(20000) == 500 && token == handled && delivered == 1);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && lab_route(thread_prefix) == OTHER);
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(21000);
    step(24000);
    assert(partition.qualified_router);
    // Immediately after a 500 ms worker poll, the leader already sees
    // a neighbor. The promotion callback must wake the idle queue.
    assert(!rx->count && neighbor);
    now = 24001;
    role = OT_DEVICE_ROLE_LEADER;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(rx->count == 1 && token != handled);
    assert(step(24001) == 500 && token == handled && !rx->count);
    assert(delivered == 2 && retries == 3);
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(24002);
    assert(partition.qualified_router);
    auto_duplicate = true;
    step(24003);
    assert(installed.dad_retry_ms && onlink.owned == -1 && lab_route(thread_prefix) == OTHER);
    assert(!lab_auto_ready() && !partition.qualified_router && weight == 65);
    infra_status();
    auto_duplicate = false;
    step(34002);
    assert(onlink.owned == -1);
    assert(!lab_auto_ready() && !partition.qualified_router && weight == 65);
    step(34003);
    assert(onlink.owned == 1 && lab_route(thread_prefix) == THREAD);
    assert(lab_auto_ready() && partition.qualified_router && weight == 66);
    puts("PASS  neighbor debounce, link recovery, promotion wake, retained child, OMR gap and DAD retry");
    unsigned dropped_before = atomic_load(&dropped);
    for (int i = 0; i < 9; i++) receive(NULL);
    assert(rx->count == 8 && atomic_load(&dropped) == dropped_before + 1);
    // Promotion cannot enqueue a wake behind a full ND backlog. The
    // very first queued frame must still run the election check.
    unsigned received_before = atomic_load(&received);
    role = OT_DEVICE_ROLE_LEADER;
    neighbor = false;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(token != handled && rx->count == 8);
    assert(step(34004) == 100 && token != handled && rx->count == 7);
    assert(atomic_load(&received) == received_before + 1);
    neighbor = true;
    step(34005);
    assert(token == handled && delivered == 3 && rx->count == 6);
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(34006);
    assert(partition.qualified_router);
    for (int i = 0; i < 3; i++) receive(NULL);
    assert(rx->count == 8 && atomic_load(&dropped) == dropped_before + 1);
    infra_disconnect(); // wake cannot fit, but the down edge must survive
    role = OT_DEVICE_ROLE_LEADER;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(token == handled);
    step(34100);
    assert(!current.up && state == OT_BORDER_ROUTING_STATE_DISABLED);
    infra_stop();
    assert(weight == 65);
    assert(!rx->count);
    assert(!enabled && !armed && !installed.valid && state == OT_BORDER_ROUTING_STATE_DISABLED);
    assert(infra_publish(NULL) == OT_ERROR_INVALID_STATE && !atomic_load(&published));
}

static void router_link_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    router_status = ROUTER_LOOKUP_FAILED;
    step(35000);
    assert(!partition.tracking);
    router_status = ROUTER_UNLINKED;
    step(38000);
    assert(!partition.tracking);
    router_status = ROUTER_NO_INBOUND;
    step(39500);
    assert(!partition.tracking);
    router_status = ROUTER_NO_OUTBOUND;
    step(41000);
    assert(!partition.tracking && !lab_auto_ready());

    // An unusable first entry must not hide a healthy second router.
    alternate_router = true;
    step(42000);
    router_status = ROUTER_LOOKUP_FAILED;
    step(45000);
    assert(partition.qualified_router && lab_auto_ready());
    alternate_router = false;
    router_status = ROUTER_NO_OUTBOUND;
    step(45500);
    step(46999);
    assert(lab_auto_ready());
    step(47000);
    assert(!lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
    router_status = ROUTER_OK;
    step(47500);
    step(50499);
    assert(!lab_auto_ready());
    step(50500);
    assert(partition.qualified_router && lab_auto_ready());
    // Carrier has already returned on the same prefix. The down notification
    // succeeds, but lwIP misses the callback that would retire our address.
    assert(onlink.owned == 1);
    unsigned adds = auto_adds, removes = auto_removes;
    infra_disconnect();
    fail_apply = true;
    step(50600);
    fail_apply = false;
    assert(!current.up && !lab_auto_ready() && onlink.owned == 1 && auto_removes == removes);
    delay_auto_dad = true;
    step(50700);
    assert(auto_removes == removes + 1 && auto_adds == adds + 1);
    assert(auto_tentative && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    assert(!partition.qualified_router && weight == 65);
    step(50800);
    assert(auto_tentative && !lab_auto_ready());
    assert(!partition.qualified_router && weight == 65);
    delay_auto_dad = auto_tentative = false;
    step(50900);
    assert(auto_removes == removes + 1 && auto_adds == adds + 1);
    assert(lab_auto_ready() && lab_route(thread_prefix) == THREAD);
    assert(partition.qualified_router && weight == 66);
    puts("PASS  automatic reconnect retries missed address withdrawal and waits for fresh DAD");
    net.flags = NETIF_FLAG_UP; // No carrier and no disconnect notification.
    net.ip6_addr_state[0] = IP6_ADDR_INVALID;
    step(51000);
    assert(!partition.qualified_router && weight == 65);
    step(51500);
    assert(!current.up && !lab_auto_ready() && net.ip6_addr_state[0] == IP6_ADDR_INVALID);
    missed_ethernet_up(true, 52000);
    puts("PASS  automatic worker repairs missed link-local setup without resetting DAD");
    infra_stop();
    net.ip6_addr_state[0] = IP6_ADDR_DUPLICATED;
    step(52500);
    assert(linklocal_warnings == 8);
    net.ip6_addr_state[0] = IP6_ADDR_PREFERRED;
    puts("PASS  unusable router links, alternate neighbor, loss debounce and stable recovery");
}

static void missed_thread_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(53000);
    step(56000);
    for (int i = 0; i < 2; i++) {
        int64_t at = 56500 + i * 4000;
        assert(partition.qualified_router && lab_auto_ready() && weight == 66);
        unsigned session = lab_generation(), failures = atomic_load(&apply_failures);
        unsigned inbound = atomic_load(&received);
        receive(NULL);
        receive(NULL);
        if (i) lose_instance_in = 1;
        else fail_lock_in = 1;
        assert(step(at) == 500);
        assert(!lose_instance_in && !fail_lock_in && armed && enabled);
        assert(session != lab_generation() && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
        assert(atomic_load(&apply_failures) == failures + 1);
        assert(state == OT_BORDER_ROUTING_STATE_RUNNING && rx->count == 1);
        // Recovery may consume the next queued ND immediately, but it
        // cannot use stale traffic or retain the old qualification.
        step(at + 1);
        assert(!rx->count && atomic_load(&received) == inbound);
        assert(state == OT_BORDER_ROUTING_STATE_DISABLED && !installed.valid);
        assert(!partition.qualified_router && weight == 65);
        step(at + 3000);
        assert(!lab_auto_ready() && !partition.stable);
        step(at + 3001);
        assert(lab_auto_ready() && lab_route(thread_prefix) == THREAD && weight == 66);
    }
    infra_stop();
    puts("PASS  automatic worker fences stale routes and requalifies after missing lock or instance");
}

static void sample_preference(otRoutePreference value)
{
    preference = value;
    local_route.mPreference = value;
    step(now + 500);
}

static void route_repair_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(lab_auto_ready() && partition.qualified_router && weight == 66);
    unsigned expected = registrations;
    local_count = 1;
    local_route = (otExternalRouteConfig){
        .mPrefix = {.mPrefix.mFields.m8 = {0xfc}, .mLength = 7}, .mStable = true, .mRloc16 = 0xfffe,
    };
    learned_route = local_route;
    learned_route.mRloc16 = locator;
    learned_route.mPreference = OT_ROUTE_PREFERENCE_LOW;

    // No transition at startup. Ambiguous, unstable, or mismatched local
    // data and a child locator must not arm the worker either.
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    step(now + 1000);
    assert(registrations == expected);
    enum { AMBIGUOUS, UNSTABLE, DIFFERENT_PREF, CHILD_LOCATOR, WRONG_PREFIX };
    for (int fault = AMBIGUOUS; fault <= WRONG_PREFIX; ++fault) {
        local_count = fault == AMBIGUOUS ? 2 : 1;
        local_route.mStable = fault != UNSTABLE;
        preference = OT_ROUTE_PREFERENCE_LOW;
        local_route.mPreference = fault == DIFFERENT_PREF ? OT_ROUTE_PREFERENCE_MED : preference;
        if (fault == CHILD_LOCATOR) ++locator;
        learned_route.mRloc16 = locator;
        if (fault == WRONG_PREFIX) local_route.mPrefix.mLength = 8;
        step(now + 500);
        local_count = 1;
        local_route.mStable = true;
        local_route.mPrefix.mLength = 7;
        sample_preference(OT_ROUTE_PREFERENCE_MED);
        step(now + 1000);
        if (fault == CHILD_LOCATOR) --locator;
        assert(registrations == expected);
    }
    learned_route.mRloc16 = locator;

    // Convergence before the deadline resets the mismatch clock. A late
    // low publication still gets a fresh second, even if registration fails.
    for (int failed = 0; failed < 2; ++failed) {
        sample_preference(OT_ROUTE_PREFERENCE_LOW);
        sample_preference(OT_ROUTE_PREFERENCE_MED);
        learned_route.mPreference = OT_ROUTE_PREFERENCE_MED;
        step(now + 999);
        step(now + 1000);
        learned_route.mPreference = OT_ROUTE_PREFERENCE_LOW;
        step(now + 500);
        step(now + 999);
        assert(registrations == expected);
        fail_register = failed;
        step(now + 1);
        fail_register = false;
        ++expected;
        assert(registrations == expected && lab_auto_ready());
        step(now + 1000);
        step(now + 1000);
        assert(registrations == expected);
    }

    // The 30-second window runs from medium, not the first stale sample.
    for (int late = 0; late < 2; ++late) {
        sample_preference(OT_ROUTE_PREFERENCE_LOW);
        learned_route.mPreference = OT_ROUTE_PREFERENCE_MED;
        sample_preference(OT_ROUTE_PREFERENCE_MED);
        learned_route.mPreference = OT_ROUTE_PREFERENCE_LOW;
        step(now + 28999 + late);
        step(now + 1000);
        if (!late) ++expected;
        assert(registrations == expected);
    }

    // Debounced neighbor loss preserves forwarding but cancels repair.
    sample_preference(OT_ROUTE_PREFERENCE_LOW);
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    neighbor = false;
    step(now + 500);
    assert(partition.missing_until_ms && lab_auto_ready());
    neighbor = true;
    step(now + 500);
    step(now + 1000);
    assert(registrations == expected);

#ifdef LAB_SRP_MDNS
    // The OT lock is released around apply(). A change halfway through
    // the grace period or on the due sample can reverse by the next poll
    // without ever changing the installed epoch.
    enum change { LOSE_NEIGHBOR, CHANGE_OMR, CHANGE_LAN };
    const struct { enum change fault; unsigned delay_ms; } changes[] = {
        {LOSE_NEIGHBOR, 1000}, {CHANGE_OMR, 1000}, {CHANGE_LAN, 1000},
        {LOSE_NEIGHBOR, 500}, {CHANGE_OMR, 500}, {CHANGE_LAN, 500},
    };
    for (unsigned i = 0; i < sizeof(changes) / sizeof(changes[0]); ++i) {
        enum change fault = changes[i].fault;
        sample_preference(OT_ROUTE_PREFERENCE_LOW);
        sample_preference(OT_ROUTE_PREFERENCE_MED);
        unsigned epoch = lab_discovery_epoch();
        lose_neighbor_after_apply = fault == LOSE_NEIGHBOR;
        change_omr_after_apply = fault == CHANGE_OMR;
        change_lan_after_apply = fault == CHANGE_LAN;
        step(now + changes[i].delay_ms);
        assert(!lose_neighbor_after_apply && !change_omr_after_apply && !change_lan_after_apply);
        assert(neighbor == (fault != LOSE_NEIGHBOR));
        assert(replace_omr == (fault == CHANGE_OMR) && replace_lan == (fault == CHANGE_LAN));
        assert(lab_auto_ready() && lab_discovery_epoch() == epoch);
        assert(registrations == expected);
        neighbor = true;
        replace_omr = replace_lan = false;
        step(now + 1000);
        assert(lab_discovery_epoch() == epoch && registrations == expected);
    }
#endif

    // Even a promotion and demotion between worker samples must disarm.
    sample_preference(OT_ROUTE_PREFERENCE_LOW);
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    role = OT_DEVICE_ROLE_LEADER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, esp_openthread_get_instance());
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, esp_openthread_get_instance());
    step(now + 1000);
    step(now + 1000);
    assert(registrations == expected && lab_auto_ready());

    // A failed post-apply lock on the due sample fences the old session.
    sample_preference(OT_ROUTE_PREFERENCE_LOW);
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    fail_lock_in = 2;
    step(now + 1000);
    assert(!lab_auto_ready() && registrations == expected);
    step(now + 1);
    step(now + 3000);
    step(now + 1000);
    assert(lab_auto_ready() && registrations == expected);
    // The correct old preference on a replacement router is insufficient.
    sample_preference(OT_ROUTE_PREFERENCE_LOW);
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    locator += 1024;
    learned_route.mRloc16 = locator;
    step(now + 1000);
    step(now + 1000);
    assert(registrations == expected);
    locator -= 1024;
    learned_route.mRloc16 = locator;

    // Ethernet can invalidate a due attempt during the final iterator read.
    sample_preference(OT_ROUTE_PREFERENCE_LOW);
    sample_preference(OT_ROUTE_PREFERENCE_MED);
    disconnect_on_route_read = true;
    step(now + 1000);
    assert(!disconnect_on_route_read && !lab_auto_ready() && registrations == expected);
    step(now + 1);
    step(now + 3000);
    assert(registrations == expected);
    local_count = 0;
    infra_stop();
    puts("PASS  automatic route repair retries stale self preference once within a qualified window");
}

static void missed_post_apply_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    for (unsigned refresh = 0; refresh < 2; ++refresh) {
        for (unsigned missing = 0; missing < 2; ++missing) {
            assert(infra_start(start) == OT_ERROR_NONE);
            step(now + 1);
            step(now + 2999);
            assert(!lab_auto_ready() && !partition.qualified_router && weight == 65);
            if (refresh) {
                step(now + 1);
                assert(lab_auto_ready() && partition.qualified_router && weight == 66);
                check_refresh = true;
            }
            // The first lock and lwIP apply succeed. The worker then loses
            // either the second lock or the corresponding OT instance.
            unsigned session = lab_generation(), epoch = lab_link_epoch();
            unsigned failures = atomic_load(&apply_failures);
            if (missing) lose_instance_in = 2;
            else fail_lock_in = 2;
            assert(step(now + 1) <= 500);
            assert(!fail_lock_in && !lose_instance_in && !check_refresh);
            assert(atomic_load(&apply_failures) == failures + 1);
            assert(installed.valid && armed && enabled && state == OT_BORDER_ROUTING_STATE_RUNNING);
            assert(session != lab_generation() && epoch == lab_link_epoch());
            assert(!lab_auto_ready() && lab_route(thread_prefix) == OTHER);
            if (!refresh) assert(!partition.qualified_router && weight == 65);

            // The next locked sample must retire the old manager and
            // qualify for a full three seconds, even on a healthy link.
            step(now + 1);
            assert(!installed.valid && state == OT_BORDER_ROUTING_STATE_DISABLED);
            assert(!partition.qualified_router && weight == 65 && !lab_auto_ready());
            step(now + 2999);
            assert(!partition.stable && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
            step(now + 1);
            assert(weight == 66 && partition.qualified_router && lab_auto_ready());
            assert(lab_route(thread_prefix) == THREAD && epoch == lab_link_epoch());
            infra_stop();
        }
    }
    puts("PASS  missing post-apply lock or instance fences first installation and refresh until requalified");
}

static void missed_link_and_thread_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    for (unsigned i = 0; i < 2; i++) {
        assert(current.up && current.count && partition.qualified_router && weight == 66);
        assert(otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
        unsigned epoch = lab_link_epoch(), sent_before = atomic_load(&sent), down_before = downs;
        unsigned session = lab_generation();
        unsigned received_before = atomic_load(&received);
        // A quick cable cycle evades the event task and the down sample.
        // The same worker pass also misses the OT lock or the instance.
        receive(NULL);
        receive(NULL);
        net.flags &= ~NETIF_FLAG_LINK_UP;
        fail_inspect = true;
        if (i) {
            invalidate_on_inspect = true;
            lose_instance_in = 1;
        } else fail_lock_in = 1;
        step(now + 1);
        fail_inspect = invalidate_on_inspect = false;
        net.flags |= NETIF_FLAG_LINK_UP;
        assert(!lab_auto_ready() && !fail_lock_in && !lose_instance_in);
        assert(lab_generation() == session + 1); // Never invalidate a replacement session.
        assert(!otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
        // An old manager may still attempt a synchronous withdrawal before
        // fresh DAD. This exception to the session check needs a link fence.
        emit_ra = expect_stale_ra = true;
        fail_down = true;
        router_status = ROUTER_NO_OUTBOUND;
        step(now + 1);
        emit_ra = expect_stale_ra = false;
        assert(lab_link_epoch() != epoch && atomic_load(&sent) == sent_before);
        assert(!rx->count && atomic_load(&received) == received_before);
        assert(!current.up && atomic_load(&link_lost) && !lab_auto_ready());
        assert(!partition.tracking && weight == 65 && downs == down_before);
        fail_down = false;
        fail_lock_in = 1; // A second missed OT sample must retain the down notification.
        step(now + 1);
        assert(!fail_lock_in && atomic_load(&link_lost) && downs == down_before);
        step(now + 1);
        assert(!atomic_load(&link_lost) && downs == down_before + 1 && !current.up);
        step(now + 3000);
        assert(!lab_auto_ready() && !partition.tracking);
        router_status = ROUTER_OK;
        step(now + 1);
        step(now + 2999);
        assert(!lab_auto_ready() && !partition.qualified_router);
        delay_auto_dad = true;
        step(now + 1);
        assert(onlink.tentative && !lab_auto_ready() && weight == 65);
        delay_auto_dad = auto_tentative = false;
        step(now + 1);
        assert(lab_auto_ready() && current.up && partition.qualified_router && weight == 66);
    }
    infra_stop();
    puts("PASS  simultaneous link and Thread sample failures fence stale withdrawal and retry down");
}

static void election_dad_tests(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(65000);
    step(68000);
    assert(partition.qualified_router && installed.valid && onlink.owned >= 0);
    unsigned releases = delivered;
    // Drive the TCP/IP callback with the worker's waiting flag. The OMR
    // is already known, but a replacement Ethernet prefix needs fresh DAD.
    struct routes next = installed;
    assert(next.link_valid && next.valid);
    for (int duplicate = 0; duplicate < 2; duplicate++) {
        lab_hold_transit();
        next.hold_token = token;
        next.hold_until_ms = now + LAB_ELECTION_MS;
        next.waiting = true;
        next.link.mPrefix.mFields.m8[7]++;
        unsigned adds = auto_adds, removes = auto_removes, revision = lab_prefix_revision();
        delay_auto_dad = true;
        apply(&next);
        now += 500;
        apply(&next);
        assert(onlink.tentative && !installed.valid && !lab_auto_ready());
        assert(token != handled && delivered == releases && lab_prefix_revision() == revision);
        assert(auto_adds == adds + 1 && auto_removes == removes + 1);
        delay_auto_dad = auto_tentative = false;
        auto_duplicate = duplicate;
        now += 500;
        apply(&next);
        assert(!onlink.tentative && delivered == releases && token == next.hold_token);
        if (!duplicate) {
            assert(token != handled && installed.valid && lab_auto_ready());
            assert(lab_prefix_revision() == revision + 1 && lab_route(next.link.mPrefix.mFields.m8) == ETHERNET);
            next.waiting = false;
            apply(&next);
            apply(&next);
            releases++;
            assert(handled == token && delivered == releases);
        } else {
            assert(handled == token && !lab_auto_ready() && onlink.owned < 0);
            assert(installed.dad_retry_ms == now + 10000);
            auto_duplicate = next.waiting = false;
            now += 10000;
            apply(&next);
            assert(installed.valid && lab_auto_ready() && delivered == releases);
        }
    }
    // A qualified neighbor can return before DAD finishes. The TCP/IP
    // callback must still enforce the original deadline on completion.
    for (int offset = -1; offset <= 1; ++offset) {
        lab_hold_transit();
        next.hold_token = token;
        next.hold_until_ms = now + LAB_ELECTION_MS;
        next.waiting = false;
        next.link.mPrefix.mFields.m8[7]++;
        delay_auto_dad = true;
        apply(&next);
        assert(token != handled && onlink.tentative && !lab_auto_ready());
        delay_auto_dad = auto_tentative = false;
        now = next.hold_until_ms + offset;
        apply(&next);
        assert(last_deadline == (offset < 0 ? (uint64_t)next.hold_until_ms : 0));
        if (offset < 0) releases++;
        assert(handled == token && delivered == releases && lab_auto_ready());
        apply(&next);
        assert(delivered == releases);
    }
    infra_stop();
    puts("PASS  election hold survives tentative Ethernet renumbering and ends on duplicate");
    puts("PASS  election DAD releases only before the original deadline");
}

static void late_neighbor_retry_test(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(97000);
    step(100000);
    assert(partition.qualified_router && !rx->count);
    unsigned before = retries;
    role = OT_DEVICE_ROLE_LEADER;
    neighbor = false;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(partition.retry_until_ms == 105000);
    for (int64_t t = 100000; t < 104100; t += 100) assert(step(t) == 100);
    assert(retries == before && token != handled);
    neighbor = true;
    unsigned wait = step(104100);
    assert(retries == before + 1 && wait == 500 && token == handled);
    // No queued input to wake the worker. Account for the time spent
    // applying routes before waiting for the second attempt.
    apply_delay_ms = 40;
    wait = step(now + wait);
    assert(retries == before + 1 && wait == 210);
    assert(step(now + wait) == 500 && now == 104850 && retries == before + 2);
    assert(partition.retry_until_ms == 105000 && lab_auto_ready());
    step(105000);
    assert(retries == before + 2);
    infra_stop();
    puts("PASS  late neighbor recovery fits both OMR retries inside the original election window");
}

static void second_partition_during_election_test(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(110000);
    step(113000);
    assert(partition.qualified_router && lab_auto_ready() && !rx->count);
    unsigned held = token, releases = delivered, attempts = retries;
    role = OT_DEVICE_ROLE_LEADER;
    neighbor = false;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(step(113100) == 100 && token == held + 1 && token != handled);
    assert(partition.election_until_ms == 118000 && partition.retry_until_ms == 118000);

    // The leader changes partitions again while the first hold is live.
    // Even an immediately usable neighbor now requires fresh qualification.
    now = 113500;
    id++;
    infra_thread_changed(OT_CHANGED_THREAD_PARTITION_ID, NULL);
    assert(!partition.election_until_ms && !partition.retry_until_ms && !lab_auto_ready());
    assert(token == held + 1 && lab_route(thread_prefix) == OTHER);
    neighbor = true;
    step(now);
    assert(token == handled && !last_deadline && !lab_auto_ready());
    step(116499);
    assert(!lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    step(116500);
    assert(lab_auto_ready() && lab_route(thread_prefix) == THREAD);
    step(118000);
    assert(lab_auto_ready() && lab_route(thread_prefix) == THREAD);
    assert(token == held + 1 && delivered == releases && retries == attempts);
    infra_stop();
    puts("PASS  second partition change cancels election hold and requalifies without stale retries");
}

// Advance the worker's deterministic clock over seven days, straddling
// UINT32_MAX milliseconds. No wall-clock waits, devices or radio traffic.
static void recovery_cycles(void)
{
    enum { HOURS = 7 * 24, TICKS = 3600 * 2 };
    unsigned failures = atomic_load(&apply_failures);
    unsigned drops = atomic_load(&dropped);
    unsigned inbound = atomic_load(&received);
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    const int64_t start_ms = (int64_t)UINT32_MAX - 3600000;
    for (int hour = 0; hour < HOURS; hour++) {
        for (int tick = 0; tick < TICKS; tick++) {
            if (tick == 200) {
                // A burst fills the queue immediately before a brief outage.
                for (int i = 0; i < 9; i++) receive(NULL);
                infra_disconnect();
                assert(lab_route(thread_prefix) == OTHER);
            }
            if (tick == 300 || tick == 302) {
                role = tick == 300 ? OT_DEVICE_ROLE_DETACHED : OT_DEVICE_ROLE_ROUTER;
                infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
            }
            fail_apply = tick >= 400 && tick < 404;
            if (tick == 500) receive(NULL);
            step(start_ms + (hour * TICKS + tick) * 500LL);
            bool blocked = (!hour && tick < 6) || tick == 200 ||
                           (tick >= 300 && tick < 308) || (tick >= 400 && tick < 405);
            assert(lab_route(thread_prefix) == (blocked ? OTHER : THREAD));
        }
        assert(!rx->count && armed && enabled && current.up && partition.qualified_router);
        assert(atomic_load(&received) - inbound == (unsigned)hour + 1);
        assert(atomic_load(&dropped) - drops == (unsigned)hour + 1);
        assert(atomic_load(&apply_failures) - failures == 4u * (hour + 1));
    }
    infra_stop();
    assert(!rx->count && !enabled && lab_route(thread_prefix) == OTHER);
    puts("PASS  168 simulated hourly link, detach, overflow and callback recovery cycles");
}

static void start_for_stop(void)
{
    static int64_t t = (int64_t)UINT32_MAX + 8 * 86400000LL;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(t);
    step(t + 3000);
    t += 4000;
    assert(armed && enabled && current.up && installed.valid && lab_auto_ready());
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING && !(atomic_load(&withdrawal_ra) & RA_MASK));
    assert(atomic_load(&withdrawal_cleanup) == CLEANUP_NONE);
}

static void stop_result(unsigned ra, bool cleaned)
{
    unsigned before = intentional_stops, session = lab_generation();
    bool success = infra_stop();
    assert(intentional_stops == before + 1);
    // A clean stop must preserve the single transition required by droptrace.
    if (success) assert(lab_generation() == session + 1);
    assert(!locked && !armed && !enabled && !queued_tx && !lab_auto_ready());
    assert(lab_route(thread_prefix) == OTHER);
    assert(success == (cleaned && ra == RA_SENT));
    assert((atomic_load(&withdrawal_ra) & RA_MASK) == ra);
    assert(atomic_load(&withdrawal_cleanup) == (cleaned ? CLEANUP_OK : CLEANUP_FAILED));
    infra_status();
}

static void withdrawal_tests(void)
{
    emit_ra = true;
    start_for_stop();
    stop_result(RA_SENT, true);
    assert(ra_outputs == 1 && !installed.valid);

    unsigned drops = atomic_load(&dropped);
    start_for_stop();
    fail_enqueue = true;
    stop_result(RA_ENQUEUE_FAILED, true);
    fail_enqueue = false;
    stop_result(RA_ENQUEUE_FAILED, true); // a repeated stop cannot repair a missed RA
    assert(ra_outputs == 1 && atomic_load(&dropped) == drops + 1);

    start_for_stop();
    fail_output = true;
    stop_result(RA_OUTPUT_FAILED, true);
    fail_output = false;
    assert(ra_outputs == 2 && atomic_load(&dropped) == drops + 2);

    start_for_stop();
    skip_ra = true;
    stop_result(RA_MISSING, true);
    skip_ra = false;
    assert(ra_outputs == 2);

    start_for_stop();
    defer_transmit = true;
    stop_result(RA_QUEUED, true);
    defer_transmit = false;
    assert(delayed_tx && ra_outputs == 2);
    start_for_stop();
    transmit(delayed_tx); // never invalidate a rearmed session
    delayed_tx = NULL;
    assert(!(atomic_load(&withdrawal_ra) & RA_MASK) && ra_outputs == 2);
    assert(atomic_load(&dropped) == drops + 3);

    unsigned failures = atomic_load(&apply_failures);
    fail_apply = true;
    stop_result(RA_SENT, false);
    fail_apply = false;
    assert(atomic_load(&apply_failures) == failures + 1);
    assert(ra_outputs == 3);
    start_for_stop();
    invalidate_on_apply = true;
    stop_result(RA_SENT, false);
    invalidate_on_apply = false;
    assert(atomic_load(&apply_failures) == failures + 2);
    start_for_stop();
    fast_output = true; // completion before the enqueue call returns
    stop_result(RA_SENT, true);
    fast_output = false;
    assert(ra_outputs == 5);
    start_for_stop();
    fail_down = true;
    stop_result(RA_SENT, false);
    fail_down = false;
    start_for_stop();
    fail_disable = true;
    stop_result(RA_MISSING, false);
    fail_disable = false;
    emit_ra = false;
    assert(!infra_stop() && state == OT_BORDER_ROUTING_STATE_DISABLED);
    unsigned outputs = ra_outputs;
    emit_ra = true;
    unsigned unmatched = unmatched_outputs;
    const int rejected[] = {FINAL_WRONG, FINAL_RESERVED, FINAL_SHORT, FINAL_BAD_TAIL,
                            FINAL_WRONG_DEST, FINAL_NO_LOOKUP};
    for (unsigned i = 0; i < sizeof(rejected) / sizeof(*rejected); ++i) {
        start_for_stop();
        final_ra = rejected[i];
        stop_result(RA_MISSING, true);
        final_ra = FINAL_NORMAL;
        assert(ra_outputs == outputs && unmatched_outputs == unmatched + i + 1);
    }
    start_for_stop();
    final_ra = FINAL_WRONG;
    defer_transmit = true;
    stop_result(RA_MISSING, true);
    defer_transmit = false;
    final_ra = FINAL_NORMAL;
    assert(delayed_tx && (delayed_tx->withdrawal & RA_MASK) == RA_MISSING);
    start_for_stop();
    drops = atomic_load(&dropped);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&dropped) == drops + 1 && !(atomic_load(&withdrawal_ra) & RA_MASK));
    final_ra = FINAL_MULTIPLE;
    stop_result(RA_SENT, true);
    final_ra = FINAL_NORMAL;
    start_for_stop();
    final_ra = FINAL_RENUMBER; // manager has a newer prefix than the last worker sample
    stop_result(RA_SENT, true);
    final_ra = FINAL_NORMAL;
    start_for_stop();
    no_omr = true;
    final_ra = FINAL_WRONG; // no favored OMR, still observe a previous RIO withdrawal
    stop_result(RA_SENT, true);
    no_omr = false;
    final_ra = FINAL_NORMAL;
    assert(ra_outputs == outputs + 3);
    puts("PASS  final RA targets all nodes and withdraws the exact current OMR among previous routes");
    emit_ra = false;
    puts("PASS  explicit stop distinguishes RA enqueue, local output, stale completion and cleanup failure");
}

static void startup_rio_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    const otIp6Address all = {.mFields.m8 = {0xff, 2, [15] = 1}};
    const otIp6Address peer = {.mFields.m8 = {0xfe, 0x80, [15] = 2}};
    // Force dispatch after apply(), beyond normal FIFO ordering. A startup
    // announcement can cross DAD, but must not revive a superseded OMR.
    enum { SAME, WITHDRAW, STALE, UNICAST, REINSTALL, MIXED, RETIRING };
    for (int test = SAME; test <= RETIRING; ++test) {
        delay_auto_dad = true;
        assert(infra_start(start) == OT_ERROR_NONE);
        step(now + 1);
        step(now + 3000);
        assert(current.up && auto_tentative && !lab_auto_ready());
        uint8_t ra[48] = {134, [16] = 24, 2, 64, [23] = test == WITHDRAW ? 0 : 60};
        memcpy(ra + 24, thread_prefix, 8);
        bool extra = test == MIXED || test == RETIRING;
        if (extra) {
            memcpy(ra + 32, ra + 16, 16);
            ra[47]++; // Only a withdrawal may refer to an unrelated prefix.
            if (test == RETIRING) ra[39] = 0;
        }
        unsigned outputs = atomic_load(&sent), drops = atomic_load(&dropped);
        unsigned positive = atomic_load(&rio64_positive), zero = atomic_load(&rio64_zero);
        unsigned failures = atomic_load(&rio64_failed);
        defer_transmit = true;
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, test == UNICAST ? &peer : &all,
                                        ra, extra ? 48 : 32) == OT_ERROR_NONE);
        defer_transmit = false;
        bool renumber = test == WITHDRAW || test == STALE || test == UNICAST;
        if (renumber) final_ra = FINAL_RENUMBER;
        delay_auto_dad = auto_tentative = false;
        step(now + 1);
        assert(lab_auto_ready() && lab_route(thread_prefix) == (renumber ? OTHER : THREAD));
        if (test == REINSTALL) {
            no_omr = true;
            step(now + 1);
            assert(!lab_auto_ready() && lab_route(thread_prefix) == OTHER);
            no_omr = false;
            step(now + 1);
            assert(lab_auto_ready() && lab_route(thread_prefix) == THREAD);
        }
        assert(delayed_tx && delayed_tx->session == lab_generation() && delayed_tx->link_epoch == lab_link_epoch());
        transmit(delayed_tx);
        delayed_tx = NULL;
        bool reject = test != SAME && test != WITHDRAW && test != RETIRING;
        assert(atomic_load(&sent) == outputs + !reject && atomic_load(&dropped) == drops + reject);
        assert(atomic_load(&rio64_positive) == positive + (test == SAME || test == RETIRING));
        assert(atomic_load(&rio64_zero) == zero + (test == WITHDRAW || test == RETIRING));
        assert(atomic_load(&rio64_failed) == failures + (reject && test != UNICAST));
        infra_stop();
        final_ra = FINAL_NORMAL;
    }
    puts("PASS  delayed startup RIO preserves matching announcements and previous-prefix withdrawals");
}

static void delayed_rio_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
    memcpy(ra + 24, thread_prefix, 8);
    // An initial advertisement can precede DAD. Preserve it and
    // ordinary zero-lifetime traffic even before the first route.
    delay_auto_dad = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(current.up && auto_tentative && !lab_auto_ready());
    unsigned startup = atomic_load(&sent);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    ra[23] = 0;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == startup + 2);
    ra[23] = 60;
    delay_auto_dad = auto_tentative = false;
    step(now + 1);
    assert(lab_auto_ready());
    // Unicast output uses the same guard but never changes the
    // all-nodes counters. Dispatch while the OMR is missing.
    otIp6Address peer = {.mFields.m8 = {0xfe, 0x80, [15] = 2}};
    unsigned unicast_failed = atomic_load(&rio64_failed);
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &peer, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    no_omr = true;
    step(now + 1);
    assert(!lab_auto_ready());
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == startup + 2 && atomic_load(&rio64_failed) == unicast_failed);
    no_omr = false;
    step(now + 1);
    assert(lab_auto_ready());
    unsigned session = lab_generation(), epoch = lab_link_epoch();
    unsigned outputs = atomic_load(&sent), failures = atomic_load(&rio64_failed);
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    auto_duplicate = true;
    step(now + 1);
    assert(!lab_auto_ready() && installed.dad_retry_ms);
    auto_duplicate = false;
    step(now + 10000);
    assert(lab_auto_ready() && session == lab_generation() && epoch == lab_link_epoch());
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs && atomic_load(&rio64_failed) == failures + 1);
#ifdef LAB_SRP_MDNS
    // A direct A -> B -> A replacement keeps the session and link too.
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    replace_omr = true;
    step(now + 1);
    replace_omr = false;
    step(now + 1);
    assert(lab_auto_ready() && session == lab_generation() && epoch == lab_link_epoch());
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs && atomic_load(&rio64_failed) == failures + 2);
#endif
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == outputs + 1);
    // Hold an automatic withdrawal past a successful positive refresh.
    // Normal FIFO ordering should deliver it first.
    emit_ra = defer_transmit = true;
    neighbor = false;
    step(now + 1);
    step(now + 1500);
    assert(delayed_tx && !lab_auto_ready());
    emit_ra = defer_transmit = false;
    neighbor = true;
    step(now + 1);
    step(now + 3000);
    assert(lab_auto_ready() && delayed_tx->session == lab_generation());
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    unsigned drops = atomic_load(&dropped);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs + 2 && atomic_load(&dropped) == drops + 1);
    infra_stop();
    puts("PASS  delayed positive RIO cannot survive loss and recovery of the forwarding path");
}

static void dataset_tx_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
    memcpy(ra + 24, thread_prefix, 8);
    start_for_stop();
    uint8_t mixed[48];
    memcpy(mixed, ra, sizeof(ra));
    memcpy(mixed + 32, ra + 16, 16);
    mixed[39] = 0;
    mixed[40] ^= 1;
    bool live;
    assert(rio64_classes(mixed, sizeof(mixed), &live) == (RIO_POSITIVE | RIO_ZERO) && live);
    assert(!rio64_classes(mixed, sizeof(mixed) - 1, &live) && live);
    mixed[35] = 0x10;
    assert(rio64_classes(mixed, sizeof(mixed), &live) == RIO_POSITIVE && live);
    mixed[17] = 0;
    assert(!rio64_classes(mixed, sizeof(mixed), &live) && !live);
    unsigned positive = atomic_load(&rio64_positive), zero = atomic_load(&rio64_zero);
    unsigned rejected = atomic_load(&rio64_rejected), failed = atomic_load(&rio64_failed);
    fail_enqueue = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NO_BUFS);
    fail_enqueue = false;
    fail_output = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    fail_output = false;
    assert(atomic_load(&rio64_rejected) == rejected + 1 && atomic_load(&rio64_failed) == failed + 1);
    assert(atomic_load(&rio64_positive) == positive && atomic_load(&rio64_zero) == zero);
    unsigned epoch = lab_link_epoch(), session = lab_generation(), outputs = atomic_load(&sent);
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, ot);
    assert(armed && enabled && lab_generation() == session);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs + 1);

    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    dataset.mTlvs[0]++;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, ot);
    dataset.mTlvs[0]--;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, ot);
    assert(!armed && !enabled && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    assert(current.up && lab_link_epoch() == epoch && lab_generation() != session);
    unsigned drops = atomic_load(&dropped);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs + 1 && atomic_load(&dropped) == drops + 1);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_FAILED);

    // The manager's own final withdrawal during worker teardown must still
    // pass even though the original dataset session is already disarmed.
    emit_ra = true;
    step(now + 1);
    assert(!armed && !enabled && !current.up && state == OT_BORDER_ROUTING_STATE_DISABLED);
    assert(atomic_load(&sent) == outputs + 2 && lab_link_epoch() == epoch);
    start_for_stop();
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == outputs + 3);
    stop_result(RA_SENT, true);
    assert(atomic_load(&sent) == outputs + 4 && lab_link_epoch() == epoch);
    assert(atomic_load(&rio64_positive) == positive + 2 && atomic_load(&rio64_zero) == zero + 2);
    assert(atomic_load(&rio64_rejected) == rejected + 2 && atomic_load(&rio64_failed) == failed + 2);
    puts("PASS  multicast /64 advertisements distinguish local output, stale sessions and enqueue failures");
    emit_ra = false;
    puts("PASS  dataset A-B-A fences queued and late advertisements but preserves final withdrawals");
}

static void silent_identity_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    const enum identity_fault faults[] = { CHANGE_TLVS, CHANGE_XPAN, FAIL_DATASET_READ };
    for (unsigned i = 0; i < sizeof(faults) / sizeof(faults[0]); ++i) {
        bool transient = faults[i] == FAIL_DATASET_READ;
        for (unsigned late = 0; late < 2; ++late) {
            start_for_stop();
            unsigned epoch = lab_link_epoch(), generation = lab_generation();
            assert(partition.qualified_router && weight == 66);
#ifdef LAB_SRP_MDNS
            esp_openthread_lock_acquire(portMAX_DELAY);
            assert(infra_srp_on(ot) && infra_mdns_follow(ot));
            esp_openthread_lock_release();
#endif
            if (late) after_apply = faults[i];
            else inject_identity_fault(faults[i]);
            step(now + 1);
            assert(after_apply == IDENTITY_OK && !fail_dataset_read);
            assert(armed == transient && dataset_paused == transient);
            assert(!enabled && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
            assert(!partition.qualified_router && weight == 65);
            assert(lab_generation() != generation && lab_link_epoch() == epoch);
#ifdef LAB_SRP_MDNS
            assert(follow.state == FOLLOW_OFF && !mdns_active && !lab_srp_owned(ot));
#endif
            if (!transient) {
                // Restoring the original bytes must not resurrect the old request.
                inject_identity_fault(faults[i]);
                step(now + 1);
                assert(!armed && !enabled && !current.up && state == OT_BORDER_ROUTING_STATE_DISABLED);
            } else {
                // A transient read failure stays paused while unreadable, then
                // automatically requalifies for 3 s once the dataset reads back.
                fail_dataset_read = true;
                step(now + 1);
                assert(armed && dataset_paused && !enabled && !current.up &&
                       state == OT_BORDER_ROUTING_STATE_DISABLED);
                step(now + 1);
                assert(armed && !dataset_paused && enabled && !lab_auto_ready() &&
                       state == OT_BORDER_ROUTING_STATE_DISABLED);
                step(now + 2999);
                assert(armed && !lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
                step(now + 1);
                assert(armed && enabled && lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_RUNNING &&
                       partition.qualified_router && weight == 66);
                (void)infra_stop();
            }
        }
        // A manager send can be the first observation. Fence both a
        // previously queued RA and this send, without stopping the
        // manager from inside its own output callback.
        start_for_stop();
        otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
        uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
        memcpy(ra + 24, thread_prefix, 8);
        unsigned outputs = atomic_load(&sent);
        defer_transmit = true;
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
        defer_transmit = false;
        inject_identity_fault(faults[i]);
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_FAILED);
        assert(armed == transient && dataset_paused == transient && !enabled && !lab_auto_ready() &&
               state == OT_BORDER_ROUTING_STATE_RUNNING);
        if (!transient) inject_identity_fault(faults[i]);
        transmit(delayed_tx);
        delayed_tx = NULL;
        assert(atomic_load(&sent) == outputs);
        emit_ra = true;
        step(now + 1);
        emit_ra = false;
        assert(armed == transient && dataset_paused == transient && !enabled && !current.up &&
               state == OT_BORDER_ROUTING_STATE_DISABLED);
        assert(atomic_load(&sent) == outputs + 1 && weight == 65);
        if (transient) {
            // Recovery after a send-hook pause must still requalify fresh.
            step(now + 1);
            assert(armed && !dataset_paused && enabled && !lab_auto_ready() &&
                   state == OT_BORDER_ROUTING_STATE_DISABLED);
            step(now + 3000);
            assert(armed && enabled && lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_RUNNING &&
                   partition.qualified_router && weight == 66);
            // A real dataset change observed while paused cancels permanently.
            fail_dataset_read = true;
            step(now + 1);
            assert(armed && dataset_paused && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
            inject_identity_fault(CHANGE_TLVS);
            step(now + 1);
            assert(!armed && !dataset_paused && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
            inject_identity_fault(CHANGE_TLVS);
            step(now + 1);
            assert(!armed && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
        }
    }
#ifdef LAB_SRP_MDNS
    start_for_stop();
    begin_follow(ot, now + 1);
    inject_identity_fault(CHANGE_TLVS);
    step(now + 100);
    inject_identity_fault(CHANGE_TLVS);
    assert(!armed && !enabled && follow.state == FOLLOW_OFF && !lab_srp_owned(ot));
    replace_omr = false;
    step(now + 100);
    assert(!mdns_active && !lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
#endif
    // A transient dataset read failure on an OT_CHANGED_ACTIVE_DATASET callback
    // pauses routing and recovers after fresh qualification once readable.
    start_for_stop();
    fail_dataset_read = true;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, ot);
    assert(!fail_dataset_read && armed && dataset_paused && !enabled && !lab_auto_ready() && weight == 65);
    step(now + 1);
    assert(armed && dataset_paused && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(now + 1);
    assert(armed && !dataset_paused && enabled && !lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(now + 3000);
    assert(armed && enabled && lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_RUNNING && weight == 66);
    (void)infra_stop();

    // A second read during fallthrough must not turn an unreadable promotion
    // into an immediate takeover; it pauses, stops the manager, and only
    // recovers via fresh 3 s qualification once a subsequent read succeeds.
    start_for_stop();
    unsigned reads = dataset_reads;
    role = OT_DEVICE_ROLE_LEADER;
    id++;
    fail_dataset_read = true;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID, ot);
    assert(!fail_dataset_read && dataset_reads == reads + 1);
    assert(armed && dataset_paused && !enabled && !lab_auto_ready() && weight == 65);
    step(now + 1);
    assert(armed && dataset_paused && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(now + 1);
    assert(armed && !dataset_paused && enabled && !lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(now + 3000);
    assert(armed && enabled && lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_RUNNING);
    (void)infra_stop();
    role = OT_DEVICE_ROLE_ROUTER;
    puts("PASS  promotion pauses on a failed dataset read and requalifies once readable");
    puts("PASS  automatic worker cancels silent dataset/XPAN changes and pauses-then-recovers on transient read failures");
}

static void session_race_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
    memcpy(ra + 24, thread_prefix, 8);
    start_for_stop();
    emit_ra = true;
    unsigned epoch = lab_link_epoch(), outputs = atomic_load(&sent);
    for (unsigned i = 0; i < 2; ++i) {
        unsigned session = lab_generation();
        if (!i) {
            id++;
            infra_thread_changed(OT_CHANGED_THREAD_PARTITION_ID, ot);
        } else {
            role = OT_DEVICE_ROLE_DETACHED;
            infra_thread_changed(OT_CHANGED_THREAD_ROLE, ot);
            role = OT_DEVICE_ROLE_ROUTER;
            infra_thread_changed(OT_CHANGED_THREAD_ROLE, ot);
        }
        // Already enabled again, but the manager still sees the last snapshot.
        assert(current.up && enabled && armed && session != lab_generation() && !lab_auto_ready());
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_FAILED);
        step(now + 1);
        assert(!current.up && state == OT_BORDER_ROUTING_STATE_DISABLED);
        outputs++;
        assert(atomic_load(&sent) == outputs); // synchronous withdrawal
        step(now + 2999);
        assert(!current.up && !lab_auto_ready());
        step(now + 1);
        assert(current.up && lab_auto_ready() && lab_link_epoch() == epoch);
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
        outputs++;
        assert(atomic_load(&sent) == outputs);
    }

    unsigned inbound = atomic_load(&received);
    receive(NULL);
    disconnect_during_up = true;
    step(now + 1);
    assert(!disconnect_during_up && lab_link_epoch() != epoch && !lab_auto_ready());
    assert(atomic_load(&received) == inbound);
    step(now + 1);
    assert(!current.up && !atomic_load(&link_lost));
    receive(NULL);
    step(now + 1);
    assert(current.up && lab_auto_ready() && atomic_load(&received) == inbound + 1);
    stop_result(RA_SENT, true);
    emit_ra = false;
    puts("PASS  stale manager sends wait for requalification and disconnect fences mid-callback RX");
}

static void partition_weight_test(void)
{
    role = OT_DEVICE_ROLE_ROUTER;
    neighbor = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    for (unsigned i = 0; i < 2; i++) {
        assert(partition.qualified_router && weight == 66 && lab_auto_ready());
        if (i) weight = 68; // operator choice made since the previous worker sample
        unsigned session = lab_generation(), held = token;
        role = OT_DEVICE_ROLE_LEADER;
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, esp_openthread_get_instance());
        assert(!partition.qualified_router && weight == (i ? 68 : 65));
        assert(!partition.election_until_ms && token == held && lab_generation() == session && lab_auto_ready());
        role = OT_DEVICE_ROLE_ROUTER;
        infra_thread_changed(OT_CHANGED_THREAD_ROLE, esp_openthread_get_instance());
        assert(!partition.qualified_router);
        step(now + 1);
        assert(partition.qualified_router && weight == (i ? 68 : 66));
        id++;
        infra_thread_changed(OT_CHANGED_THREAD_PARTITION_ID, esp_openthread_get_instance());
        // A subsequent election can sample the local weight before the
        // next worker iteration. The old partition no longer qualifies.
        assert(!lab_auto_ready() && !partition.qualified_router && weight == (i ? 68 : 65));
        step(now + 1);
        step(now + 2999);
        assert(!lab_auto_ready() && weight == (i ? 68 : 65));
        step(now + 1);
        assert(lab_auto_ready() && partition.qualified_router && weight == (i ? 68 : 66));
    }
    emit_ra = true;
    stop_result(RA_SENT, true);
    emit_ra = false;
    assert(weight == 68);
    weight = 65;
    puts("PASS  partition change immediately releases only the managed election weight");
}

static void check_restart_transit(bool ready)
{
    uint8_t request[48] = {0x60, [5] = 8, 58, 64, [8] = 0xfd, [23] = 2, [39] = 3, [40] = 128};
    uint8_t reply[48] = {0x60, [5] = 8, 58, 64, [40] = 129};
    memcpy(request + 24, thread_prefix, 8);
    memcpy(reply + 8, request + 24, 16);
    memcpy(reply + 24, request + 8, 16);
    assert(echo_route(ETHERNET, request, sizeof(request)) == (ready ? THREAD : OTHER));
    assert(echo_route(THREAD, reply, sizeof(reply)) == (ready ? ETHERNET : OTHER));
    assert(lab_auto_ready() == ready && installed.valid == ready);
    assert(partition.qualified_router == ready && weight == (ready ? 66 : 65));
}

static void expect_rio(int64_t installed_ms, int64_t advertised_ms)
{
    struct rio_report r = {0};
    read_rio(&r);
    assert(r.epoch == (installed_ms ? lab_discovery_epoch() : 0));
    assert(r.installed_us == installed_ms * 1000 && r.advertised_us == advertised_ms * 1000);
    assert(r.now_us == (installed_ms ? now * 1000 : 0));
}

static void rio_report_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    const otIp6Address all = {.mFields.m8 = {0xff, 2, [15] = 1}};
    const otIp6Address peer = {.mFields.m8 = {0xfe, 0x80, [15] = 2}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
    memcpy(ra + 24, thread_prefix, 8);

    // Discovery was unfinished at the last 500 ms poll. The first RIO
    // must wake the worker without refreshing the route under the OT lock.
    no_favored_link = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(current.up && !lab_auto_ready() && !rx->count);
    no_favored_link = false;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(rx->count == 1 && !lab_auto_ready());
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(rx->count == 1);
    step(now + 1);
    assert(!rx->count);
    check_restart_transit(true);
    expect_rio(now, now - 1);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(!rx->count);
    infra_stop();

    // Wake delivery is best effort. Existing work in a full queue
    // already schedules the sample and must not be displaced.
    no_favored_link = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(!rx->count && !lab_auto_ready());
    no_favored_link = false;
    for (unsigned i = 0; i < 8; ++i) {
        struct pending_nd item = {.session = i + 1};
        assert(xQueueSend(rx, &item, 0));
    }
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(rx->count == 8);
    step(now + 10);
    check_restart_transit(true);
    expect_rio(now, now - 10);
    for (unsigned i = 1; i < 8; ++i) {
        struct pending_nd item;
        assert(xQueueReceive(rx, &item, 0) && item.session == i + 1 && !item.msg);
    }
    infra_stop();

    // Normal FIFO ordering. Queue under the OT lock, then dispatch
    // before the next inspection while the LAN address is tentative.
    for (int duplicate = 0; duplicate <= 1; ++duplicate) {
        delay_auto_dad = true;
        assert(infra_start(start) == OT_ERROR_NONE);
        step(now + 1);
        step(now + 3000);
        assert(auto_tentative && esp_openthread_lock_acquire(portMAX_DELAY));
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
        esp_openthread_lock_release();
        assert(queued_tx);
        unsigned positive = atomic_load(&rio64_positive);
        step(now + 10);
        assert(!queued_tx && atomic_load(&rio64_positive) == positive + 1);
        int64_t advertised = now;
        check_restart_transit(false);
        expect_rio(0, 0);
        assert(!infra_rio_status());
        if (duplicate) {
            auto_duplicate = true;
            step(now + 100);
            assert(installed.dad_retry_ms == now + 10000);
            auto_duplicate = false;
            step(now + 9999);
            assert(onlink.owned < 0);
            step(now + 1);
            assert(onlink.tentative);
            check_restart_transit(false);
            expect_rio(0, 0);
        }
        delay_auto_dad = auto_tentative = false;
        step(now + 500);
        int64_t ready = now;
        check_restart_transit(true);
        expect_rio(ready, advertised);
        assert(infra_rio_status());
        step(now + 500);
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
        step(now + 500);
        expect_rio(ready, advertised);
        infra_stop();
        expect_rio(0, 0);
    }

    // With no installed route, two positive /64s in a single packet
    // cannot identify the OMR. Put the eventual match last.
    delay_auto_dad = true;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(auto_tentative && !lab_auto_ready());
    uint8_t mixed[48];
    memcpy(mixed, ra, sizeof(ra));
    memcpy(mixed + 32, ra + 16, 16);
    mixed[31]++;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(mixed)) == OT_ERROR_NONE);
    delay_auto_dad = auto_tentative = false;
    step(now + 500);
    int64_t ready = now;
    check_restart_transit(true);
    expect_rio(0, 0);
    step(now + 100);
    fail_enqueue = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NO_BUFS);
    fail_enqueue = false;
    fail_output = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    fail_output = false;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &peer, ra, sizeof(ra)) == OT_ERROR_NONE);
    expect_rio(0, 0);
    step(now + 500);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    int64_t advertised = now;
    step(now + 500);
    expect_rio(ready, advertised);
    // A positive for a different /64 cannot replace the withdrawn OMR.
    mixed[39] = 0;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(mixed)) == OT_ERROR_NONE);
    expect_rio(0, 0);
    step(now + 500);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    expect_rio(ready, now);
    no_omr = true;
    step(now + 500);
    expect_rio(0, 0);
    no_omr = false;
    step(now + 500);
    check_restart_transit(true);
    expect_rio(0, 0);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    expect_rio(now, now);
    final_ra = FINAL_RENUMBER;
    step(now + 500);
    assert(lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    expect_rio(0, 0);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    expect_rio(0, 0);
    // After renumbering the very same packet now matches the active OMR.
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(mixed)) == OT_ERROR_NONE);
    expect_rio(now, now);
    ready = now;
    mixed[47] = mixed[31];
    for (int order = 0; order < 2; ++order) {
        // Contradictory lifetimes for the same /64 invalidate even an
        // earlier successful timestamp, regardless of option order.
        mixed[23] = order ? 0 : 60;
        mixed[39] = order ? 60 : 0;
        step(now + 500);
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(mixed)) == OT_ERROR_NONE);
        expect_rio(0, 0);
        mixed[23] = 60;
        step(now + 500);
        assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(ra)) == OT_ERROR_NONE);
        expect_rio(ready, now);
    }
    infra_stop();
    final_ra = FINAL_NORMAL;
    puts("PASS  RIO timing binds first successful multicast dispatch to the active OMR installation");
}

#ifdef LAB_BTMF
static void initial_ra_output_tests(void)
{
    otInstance *ot = esp_openthread_get_instance();
    const otIp6Address all = {.mFields.m8 = {0xff, 2, [15] = 1}};
    const otIp6Address peer = {.mFields.m8 = {0xfe, 0x80, [15] = 2}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [23] = 60};
    memcpy(ra + 24, thread_prefix, 8);

    // An accepted enqueue can still fail on the TCP/IP thread.
    unsigned drops = atomic_load(&dropped);
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    lab_initial_ra_reset(ot);
    assert(lab_initial_ra_ready(ot) && lab_initial_ra_unconfirmed(ot));
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(queued_tx && lab_initial_ra_unconfirmed(ot));
    esp_openthread_lock_release();
    fail_output = true;
    step(now + 500);
    fail_output = false;
    assert(!queued_tx && atomic_load(&dropped) == drops + 1);
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    neighbor = false;
    assert(lab_initial_ra_unconfirmed(ot) && !lab_initial_ra_ready(ot));
    neighbor = true;
    assert(lab_initial_ra_ready(ot) && lab_initial_ra_unconfirmed(ot));

    // Complete before the enqueue call returns. Only a matching positive
    // all-nodes advertisement can end the readiness checks.
    fast_output = true;
    unsigned outputs = atomic_load(&sent);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &peer, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(lab_initial_ra_unconfirmed(ot));
    ra[31]++;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(lab_initial_ra_unconfirmed(ot));
    ra[31]--;
    ra[23] = 0;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(lab_initial_ra_unconfirmed(ot));
    ra[23] = 60;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == outputs + 4 && !lab_initial_ra_unconfirmed(ot));
    ra[23] = 0;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    ra[23] = 60;
    assert(!rio_clock.report.advertised_us);
    fast_output = false;

    // Model the manager's stop callback without changing sessions or
    // routes. A delayed completion belongs to the previous manager run.
    lab_initial_ra_reset(ot);
    assert(lab_initial_ra_ready(ot) && lab_initial_ra_unconfirmed(ot));
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    assert(delayed_tx && lab_initial_ra_unconfirmed(ot));
    lab_initial_ra_reset(ot);
    assert(!lab_initial_ra_unconfirmed(ot));
    assert(lab_initial_ra_ready(ot) && lab_initial_ra_unconfirmed(ot));
    esp_openthread_lock_release();
    assert(delayed_tx->session == lab_generation() && delayed_tx->link_epoch == lab_link_epoch() &&
           delayed_tx->route_epoch == lab_discovery_epoch());
    outputs = atomic_load(&sent);
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs);

    // A prior callback already past its dispatch guard may complete
    // after a restart. Its success must not confirm the replacement.
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    assert(lab_initial_ra_unconfirmed(ot));
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    esp_openthread_lock_release();
    restart_in_send = true;
    step(now + 500);
    assert(!restart_in_send && atomic_load(&sent) == outputs + 1);
    assert(!rio_clock.report.advertised_us);
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    assert(lab_initial_ra_unconfirmed(ot));
    // Two pending sends can belong to the same manager. Confirmation of
    // the first must not discard the second's retiring-prefix withdrawal.
    defer_transmit = true;
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, ra, sizeof(ra)) == OT_ERROR_NONE);
    defer_transmit = false;
    uint8_t mixed[48];
    memcpy(mixed, ra, sizeof(ra));
    memcpy(mixed + 32, ra + 16, 16);
    mixed[39] = 0;
    mixed[47]++;
    unsigned withdrawals = atomic_load(&rio64_zero);
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &all, mixed, sizeof(mixed)) == OT_ERROR_NONE);
    assert(delayed_tx && queued_tx && lab_initial_ra_unconfirmed(ot));
    esp_openthread_lock_release();
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(rio_clock.report.advertised_us && atomic_load(&sent) == outputs + 2);
    step(now + 500);
    assert(atomic_load(&sent) == outputs + 3 && atomic_load(&rio64_zero) == withdrawals + 1);
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    assert(!queued_tx && !lab_initial_ra_unconfirmed(ot));
    lab_initial_ra_reset(ot);
    esp_openthread_lock_release();
}

static unsigned policy_retries;
static void retry_policy(otInstance *ot)
{
    assert(locked && ot == esp_openthread_get_instance());
    assert(!initial_retry && !initial_owner && !lab_initial_ra_unconfirmed(ot));
    assert(initial_active(ot) && initial_installed(ot));
    policy_retries++;
}

static void defer_policy(void)
{
    assert(esp_openthread_lock_acquire(portMAX_DELAY));
    lab_initial_ra_defer(esp_openthread_get_instance(), retry_policy);
    esp_openthread_lock_release();
}

static void initial_ra_tests(void)
{
    const otDeviceRole roles[] = {OT_DEVICE_ROLE_LEADER, OT_DEVICE_ROLE_ROUTER};
    for (unsigned i = 0; i < sizeof(roles) / sizeof(roles[0]); ++i) {
        role = roles[i];
        assert(!initial_ra_ready());
        delay_auto_dad = true;
        assert(infra_start(start) == OT_ERROR_NONE);
        step(now + 1);
        assert(!initial_ra_ready());
        no_favored_link = true;
        step(now + 3000);
        assert(current.up && !rx->count);
        assert(!initial_ra_ready() && !rx->count);
        no_favored_link = false;
        no_omr = true;
        assert(!initial_ra_ready() && !rx->count);
        no_omr = false;
        id++;
        assert(!initial_ra_ready() && !rx->count);
        id--;
        const unsigned queued = i ? 8 : 0;
        for (unsigned j = 0; j < queued; ++j) {
            struct pending_nd item = {.session = j + 1};
            assert(xQueueSend(rx, &item, 0));
        }
        assert(!initial_ra_ready() && rx->count == (queued ? queued : 1));
        if (queued) {
            // Make room before a second evaluation, without sampling.
            struct pending_nd item;
            assert(xQueueReceive(rx, &item, 0) && item.session == 1 && !item.msg);
        }
        assert(!initial_ra_ready() && rx->count == (queued ? queued-1 : 1));
        const unsigned retries = policy_retries;
        defer_policy();
        defer_policy();
        assert(initial_retry == retry_policy);
        step(now + 10);
        assert(initial_retry && policy_retries == retries);
        for (unsigned j = 2; j < queued; ++j) {
            struct pending_nd item;
            assert(xQueueReceive(rx, &item, 0) && item.session == j + 1 && !item.msg);
        }
        assert(!rx->count);
        assert(current.up && onlink.tentative && !initial_ra_ready());
        delay_auto_dad = auto_tentative = false;
        check_ra_before_relock = true;
        step(now + 500);
        assert(policy_retries == retries + 1 && !initial_retry);
        // A stale prefix between scheduling and evaluation still blocks output.
        replace_omr = true;
        assert(!initial_ra_ready());
        defer_policy();
        replace_omr = false;
        assert(!check_ra_before_relock && initial_ra_ready());
        assert(!initial_retry && !initial_owner);
        defer_policy(); // A send awaiting confirmation cannot arm a retry.
        assert(!initial_retry);

        // Until apply completes, even a routine refresh can discover
        // a duplicate and withdraw the pair during RA construction.
        check_ra_before_relock = true;
        step(now + 500);
        assert(!check_ra_before_relock && initial_ra_ready());

        // Install B, then have the manager favor A again before the
        // worker relocks. The previous A snapshot has a stale epoch.
        replace_omr = change_omr_after_apply = check_ra_before_relock = true;
        step(now + 500);
        assert(!check_ra_before_relock && !replace_omr && lab_route(thread_prefix) == OTHER);
        assert(!initial_ra_ready());
        step(now + 500);
        assert(lab_route(thread_prefix) == THREAD && initial_ra_ready());

        // The callback must reject a change before the next worker poll,
        // even though the installed prefix pair is still present.
        bool *faults[] = {&no_favored_link, &no_omr, &replace_lan, &replace_omr};
        for (unsigned j = 0; j < sizeof(faults) / sizeof(faults[0]); ++j) {
            *faults[j] = true;
            assert(lab_auto_ready() && !initial_ra_ready());
            *faults[j] = false;
            step(now + 500);
            assert(initial_ra_ready());
        }
        id++;
        assert(!initial_ra_ready());
        id--;
        role = OT_DEVICE_ROLE_CHILD;
        assert(!initial_ra_ready());
        role = roles[i];
        step(now + 500);
        assert(initial_ra_ready());
        neighbor = false;
        assert(!initial_ra_ready());
        step(now + 500);
        assert(partition.missing_until_ms && lab_auto_ready() && !initial_ra_ready());
        neighbor = true;
        step(now + 500);
        assert(initial_ra_ready());

        auto_duplicate = true;
        step(now + 500);
        assert(installed.dad_retry_ms == now + 10000 && !initial_ra_ready());
        auto_duplicate = false;
        step(now + 9999);
        assert(!initial_ra_ready());
        check_ra_before_relock = true;
        step(now + 1);
        assert(!check_ra_before_relock && initial_ra_ready());

        infra_disconnect();
        assert(!initial_ra_ready());
        step(now + 500);
        assert(!current.up && !initial_ra_ready());
        step(now + 500);
        assert(initial_ra_ready());
        lab_invalidate();
        assert(!initial_ra_ready());
        step(now + 500);
        assert(initial_ra_ready());
        // Stop after the one-shot request, then qualify a new manager.
        assert(initial_sample_requested);
        infra_stop();
        assert(!initial_sample_requested);
        no_favored_link = true;
        assert(infra_start(start) == OT_ERROR_NONE);
        step(now + 1);
        step(now + 3000);
        assert(!initial_ra_ready() && !rx->count);
        no_favored_link = false;
        assert(!initial_ra_ready() && rx->count == 1);
        step(now + 10);
        assert(!rx->count && initial_ra_ready());
        initial_ra_output_tests();
        assert(policy_retries == retries + 1);
        no_omr = true;
        assert(!initial_ra_ready());
        defer_policy();
        assert(initial_retry);
        infra_stop();
        no_omr = false;
        assert(!initial_retry && !initial_owner && policy_retries == retries + 1);
        assert(!initial_ra_ready());
    }
    puts("PASS  initial RA requires a live neighbor and confirmed routes on routers and leaders");
}
#endif

static void repeated_link_restart_test(void)
{
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    check_restart_transit(true);
    unsigned adds = auto_adds, removes = auto_removes;
    delay_auto_dad = true;
    infra_disconnect();
    step(now + 100);
    check_restart_transit(false);
    step(now + 500);
    assert(current.up && auto_tentative && auto_adds == adds + 1);
    check_restart_transit(false);
    step(now + 500);
    check_restart_transit(false);

    // The second flap races the DAD timer. The old address becomes
    // preferred and the TCP/IP callback to remove it fails. Even on
    // the same /64 the new link must complete its own DAD cycle.
    infra_disconnect();
    auto_tentative = false;
    fail_apply = true;
    step(now + 500);
    fail_apply = false;
    assert(!current.up && onlink.owned == 1 && auto_removes == removes + 1);
    check_restart_transit(false);
    step(now + 500);
    assert(current.up && auto_tentative);
    assert(auto_removes == removes + 2 && auto_adds == adds + 2);
    check_restart_transit(false);
    step(now + 500);
    check_restart_transit(false);
    delay_auto_dad = auto_tentative = false;
    step(now + 500);
    check_restart_transit(true);
    infra_stop();
    puts("PASS  repeated Ethernet reconnect during DAD waits for fresh validation in both directions");
}

static void reconnect_backoff_test(void)
{
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    check_restart_transit(true);
    auto_duplicate = true;
    step(now + 500);
    auto_duplicate = false;
    int64_t original = now + 10000;
    assert(installed.dad_retry_ms == original && onlink.owned < 0);
    check_restart_transit(false);
    unsigned adds = auto_adds;

    // Lose the down callback that normally clears the duplicate backoff.
    // A new link with the same /64 must retry before the old deadline.
    infra_disconnect();
    fail_apply = true;
    step(now + 500);
    fail_apply = false;
    assert(installed.dad_retry_ms == original && !current.up);
    check_restart_transit(false);
    auto_duplicate = true;
    step(now + 500);
    auto_duplicate = false;
    int64_t renewed = now + 10000;
    assert(auto_adds == adds + 1 && installed.dad_retry_ms == renewed && onlink.owned < 0);
    check_restart_transit(false);
    // Conversely, expiry on the first link cannot shorten the new delay.
    while (now < original) {
        step(now + 500);
        assert(installed.dad_retry_ms == renewed && auto_adds == adds + 1);
        check_restart_transit(false);
    }

    // Another cable cycle during backoff, now on a conflict-free link.
    infra_disconnect();
    step(now + 100);
    assert(!current.up && !installed.dad_retry_ms);
    check_restart_transit(false);
    delay_auto_dad = true;
    step(now + 500);
    assert(now < renewed && onlink.tentative && auto_adds == adds + 2);
    check_restart_transit(false);
    step(renewed);
    assert(onlink.tentative && auto_adds == adds + 2);
    check_restart_transit(false);
    delay_auto_dad = auto_tentative = false;
    step(now + 600);
    check_restart_transit(true);
    infra_stop();
    puts("PASS  duplicate address backoff belongs to one Ethernet link and cannot bypass fresh DAD");
}

static void empty_link_restart_test(void)
{
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    check_restart_transit(true);
    neighbor = false;
    step(now + 500);
    step(now + 1500);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && onlink.owned < 0);
    check_restart_transit(false);

    // Stop clears the favored on-link prefix. The getter can succeed
    // with an empty prefix even when the OMR is already available.
    unsigned adds = auto_adds;
    assert(!no_omr);
    no_favored_link = delay_auto_dad = neighbor = true;
    step(now + 500);
    step(now + 3000);
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING && current.up);
    assert(onlink.owned < 0 && auto_adds == adds);
    check_restart_transit(false);
    no_favored_link = false;
    step(now + 500);
    assert(onlink.tentative && auto_adds == adds + 1);
    check_restart_transit(false);
    delay_auto_dad = auto_tentative = false;
    step(now + 500);
    assert(!onlink.tentative && auto_adds == adds + 1);
    check_restart_transit(true);
    infra_stop();
    puts("PASS  manager restart waits for the favored on-link /64 and DAD before echo transit");
}

static void neighbor_withdrawal_test(void)
{
    otInstance *ot = esp_openthread_get_instance();
    otIp6Address dest = {.mFields.m8 = {0xff, 2, [15] = 1}};
    uint8_t ra[32] = {134, [16] = 24, 2, 64, [22] = 7, 8}; // 1800 s
    memcpy(ra + 24, thread_prefix, 8);
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(partition.qualified_router && installed.valid && lab_auto_ready());
    otIp6Prefix omr = installed.omr;
    unsigned epoch = lab_link_epoch(), session = lab_generation(), outputs = atomic_load(&sent);
    unsigned failures = atomic_load(&apply_failures), drops = atomic_load(&dropped);
    unsigned stops = intentional_stops;
    uint32_t partition_id = id;

    unsigned positive = atomic_load(&rio64_positive), zero = atomic_load(&rio64_zero);
    // An empty neighbor table alone can stop the manager on a live link.
    emit_ra = defer_transmit = true;
    neighbor = false;
    step(now + 500);
    step(now + 1499);
    assert(lab_auto_ready() && partition.qualified_router && lab_generation() == session);
    assert(!delayed_tx && atomic_load(&sent) == outputs);
    step(now + 1);
    assert(armed && enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    assert(!current.up && !installed.valid && !lab_auto_ready() && lab_route(thread_prefix) == OTHER);
    assert(!partition.qualified_router && lab_generation() != session && weight == 65);
    assert(delayed_tx && !delayed_tx->withdrawal && !memcmp(delayed_tx->address.addr, &dest, 16));
    assert(invalidating_ra(delayed_tx->data, delayed_tx->length, &omr));
    defer_transmit = false;
    transmit(delayed_tx);
    delayed_tx = NULL;
    assert(atomic_load(&sent) == outputs + 1 && !(atomic_load(&withdrawal_ra) & RA_MASK));
    assert(atomic_load(&rio64_positive) == positive && atomic_load(&rio64_zero) == zero + 1);
    step(now + 500);
    neighbor = true;
    step(now + 500);
    step(now + 2999);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED && !lab_auto_ready() && !installed.valid);
    assert(atomic_load(&sent) == outputs + 1 && intentional_stops == stops);
    step(now + 1);
    assert(state == OT_BORDER_ROUTING_STATE_RUNNING && current.up && partition.qualified_router);
    assert(installed.valid && lab_auto_ready() && lab_route(thread_prefix) == THREAD && weight == 66);
    assert(role == OT_DEVICE_ROLE_ROUTER && id == partition_id && lab_link_epoch() == epoch);
    // The fake manager has no RA timer. Exercise its positive refresh path explicitly.
    assert(otPlatInfraIfSendIcmp6Nd(ot, index_lan, &dest, ra, sizeof(ra)) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == outputs + 2 && atomic_load(&dropped) == drops);
    assert(atomic_load(&apply_failures) == failures);
    assert(atomic_load(&rio64_positive) == positive + 1 && atomic_load(&rio64_zero) == zero + 1);
    stop_result(RA_SENT, true);
    emit_ra = false;
    puts("PASS  empty neighbor table withdraws the OMR after 1500 ms and requalifies after 3000 ms");
}

static void nd_destination_tests(void)
{
    const uint8_t target[16] = {0xfd, 1, [15] = 7};
    uint8_t *slot = (uint8_t *)ip_2_ip6(&net.ip6_addr[1])->addr;
    assert(net.ip6_addr_state[1] == IP6_ADDR_INVALID);
    memcpy(slot, target, 16);
    net.ip6_addr_state[1] = IP6_ADDR_PREFERRED;
    assert(infra_start(start) == OT_ERROR_NONE);
    step(now + 1);
    step(now + 3000);
    assert(current.up && lab_auto_ready() && !rx->count);
    unsigned before = atomic_load(&received), session = lab_generation(), link = lab_link_epoch();
    enum { MATCH, REPLACED, INVALID, TENTATIVE };
    for (int scenario = MATCH; scenario <= TENTATIVE; scenario++) {
        struct pending_nd item = {session, nd_receive(&net, NULL)};
        memcpy(item.msg->rx_destination, target, 16);
        assert(xQueueSend(rx, &item, 0));
        // Change only the destination slot between input and dispatch.
        if (scenario == REPLACED) slot[15]++;
        if (scenario == INVALID) net.ip6_addr_state[1] = IP6_ADDR_INVALID;
        if (scenario == TENTATIVE) net.ip6_addr_state[1] = IP6_ADDR_TENTATIVE;
        step(now + 1);
        assert(current.up && lab_generation() == session && lab_link_epoch() == link);
        assert(!rx->count && atomic_load(&received) == before + 1);
        memcpy(slot, target, 16);
        net.ip6_addr_state[1] = IP6_ADDR_PREFERRED;
    }
    // The same replacement must not suppress a queued all-nodes RA.
    receive(NULL);
    slot[15]++;
    step(now + 1);
    assert(lab_generation() == session && lab_link_epoch() == link && atomic_load(&received) == before + 2);
    infra_stop();
    net.ip6_addr_state[1] = IP6_ADDR_INVALID;
    memset(slot, 0, 16);
    puts("PASS  queued unicast ND requires a still-valid local destination while multicast survives replacement");
}

static void stop_rio_tests(void)
{
    const int cases[] = { FINAL_POSITIVE, FINAL_MIXED, FINAL_DEFAULT, FINAL_WRONG };
    emit_ra = true;
    for (unsigned automatic = 0; automatic < 2; ++automatic) {
        for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
            assert(infra_start(start) == OT_ERROR_NONE);
            step(now + 1);
            step(now + 3000);
            assert(lab_auto_ready() && current.up && state == OT_BORDER_ROUTING_STATE_RUNNING);
            unsigned sent_before = atomic_load(&sent), unmatched = unmatched_outputs;
            unsigned positive = atomic_load(&rio64_positive), zero = atomic_load(&rio64_zero);
            unsigned rejected = atomic_load(&rio64_rejected);
            final_ra = cases[i];
            bool safe = final_ra == FINAL_WRONG; // valid withdrawal for a previous prefix
            if (automatic) {
                neighbor = false;
                step(now + 1);
                step(now + 1500);
                neighbor = true;
                assert(armed && !lab_auto_ready() && state == OT_BORDER_ROUTING_STATE_DISABLED);
                assert(!(atomic_load(&withdrawal_ra) & RA_MASK));
                infra_stop();
            } else {
                stop_result(RA_MISSING, true);
            }
            assert(atomic_load(&sent) == sent_before + safe);
            assert(unmatched_outputs == unmatched + (safe && !automatic));
            assert(atomic_load(&rio64_positive) == positive);
            assert(atomic_load(&rio64_zero) == zero + safe);
            assert(atomic_load(&rio64_rejected) == rejected + (!safe && final_ra != FINAL_DEFAULT));
            final_ra = FINAL_NORMAL;
        }
    }
    emit_ra = false;
    puts("PASS  explicit and automatic stop reject positive and mixed RIOs but send previous prefix withdrawals");
}

static esp_err_t default_error, lab_error, erase_error;
esp_err_t nvs_flash_init(void) { return default_error; }
esp_err_t nvs_flash_init_partition(const char *name)
{
    assert(!default_error && !strcmp(name, "br_lab"));
    return lab_error;
}
static int (*status_cmd)(int, char **), (*reset_cmd)(int, char **);
static unsigned starts, erases, restarts;

esp_err_t esp_console_cmd_register(const esp_console_cmd_t *cmd)
{
    if (!strcmp(cmd->command, "storage-status")) status_cmd = cmd->func;
    else {
        assert(!strcmp(cmd->command, "reset-storage"));
        reset_cmd = cmd->func;
    }
    return ESP_OK;
}
esp_err_t esp_console_start_repl(esp_console_repl_t *repl) { starts++; return ESP_OK; }
const char *esp_err_to_name(esp_err_t err) { return "simulated NVS error"; }
esp_err_t nvs_flash_erase_partition(const char *name)
{
    assert(!strcmp(name, default_error ? "nvs" : "br_lab"));
    erases++;
    return erase_error;
}
void esp_restart(void) { restarts++; }

static void storage_tests(void)
{
    esp_console_repl_t repl = 0;
    default_error = -1;
    assert(!lab_storage_ready(&repl));
    assert(starts == 1 && status_cmd && !reset_cmd && status_cmd(0, NULL) == 0);
    status_cmd = NULL;
    default_error = ESP_OK;
    lab_error = ESP_ERR_NVS_NEW_VERSION_FOUND;
    assert(!lab_storage_ready(&repl));
    assert(starts == 2 && status_cmd && reset_cmd);
    char *request[] = {"reset-storage", "nvs", "ERASE"};
    assert(reset_cmd(1, request) && reset_cmd(3, request));
    assert(!erases && !restarts);
    request[1] = "br_lab";
    assert(!reset_cmd(3, request) && erases == 1 && restarts == 1);
    lab_error = ESP_OK;
    assert(lab_storage_ready(&repl) && starts == 2);
    status_cmd = reset_cmd = NULL;
    default_error = ESP_ERR_NVS_NO_FREE_PAGES;
    assert(!lab_storage_ready(&repl) && starts == 3 && status_cmd && reset_cmd);
    assert(reset_cmd(3, request) && erases == 1); // br_lab must stay untouched
    request[1] = "nvs";
    erase_error = -1;
    assert(reset_cmd(3, request) && erases == 2 && restarts == 1);
    erase_error = ESP_OK;
    assert(!reset_cmd(3, request) && erases == 3 && restarts == 2);
    default_error = ESP_OK;
}

#ifdef LAB_BBR
static unsigned session, captures, services, reads;
static uint8_t last_flags;
static otBackboneRouterState bbr_role;

otBackboneRouterState otBackboneRouterGetState(otInstance *ot)
{
    assert(ot && locked);
    return bbr_role;
}

void otBackboneRouterSetMulticastListenerCallback(otInstance *ot,
    otBackboneRouterMulticastListenerCallback cb, void *context)
{
    assert(false); // The worker must not take ownership of the listener callback.
}

otError otBackboneRouterMulticastListenerGetNext(otInstance *ot,
    otBackboneRouterMulticastListenerIterator *it, otBackboneRouterMulticastListenerInfo *info)
{
    assert(locked && ot && bbr_role == OT_BACKBONE_ROUTER_STATE_PRIMARY);
    reads++;
    return OT_ERROR_NOT_FOUND;
}

unsigned lab_mld_session(void) { return session; }
bool lab_mld_post(unsigned tag, const uint8_t *frame, size_t len)
{
    assert(!locked && tag == session && len == listener_snapshot_size(0));
    captures++;
    last_flags = frame[5];
    return true;
}
void lab_mld_service(void *arg)
{
    assert(!locked);
    services++;
}

static void test_bbr_worker(void)
{
    observe_thread();
    assert(!captures && !services && !wakeups);
    bbr_role = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    session = 1;
    defer_observation = true;
    observe_thread();
    assert(captures == 1 && reads == 1 && wakeups == 1 && !services);
    assert(last_flags == LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE);
    now += 999;
    observe_thread();
    assert(captures == 1);
    now++;
    bbr_role = OT_BACKBONE_ROUTER_STATE_SECONDARY;
    observe_thread();
    assert(captures == 2 && !last_flags && reads == 1 && wakeups == 1);
    defer_observation = false;
    consume_observation(NULL);
    assert(services == 1 && !atomic_load(&observation_queued));

    now += 1000;
    fail_lock_in = 1;
    observe_thread();
    assert(captures == 2 && services == 2 && !locked);
    session = 3; // Fresh observation bypasses the previous poll deadline.
    fail_callback = true;
    bbr_role = OT_BACKBONE_ROUTER_STATE_PRIMARY;
    role = OT_DEVICE_ROLE_DETACHED;
    observe_thread();
    assert(captures == 3 && !last_flags && services == 2 && !atomic_load(&observation_queued));
    fail_callback = false;
    now += 1000;
    role = OT_DEVICE_ROLE_LEADER;
    observe_thread();
    assert(captures == 4 && last_flags == LISTENER_SNAPSHOT_FLAG_AUTHORITATIVE);
    assert(services == 3 && reads == 2 && !locked);
    session = 0;
    now = 0;
    puts("PASS  BBR worker releases OT lock, coalesces wakeups and polls after lock or queue failure");
}
#endif

int main(void)
{
    assert(worker_wait_ticks(0) == 0);
    assert(worker_wait_ticks(1) == 1 && worker_wait_ticks(9) == 1);
    assert(worker_wait_ticks(10) == 1 && worker_wait_ticks(210) == 21);
    puts("PASS  100 Hz worker blocks for sub-tick waits and preserves immediate retries");
#ifdef LAB_BBR
    test_bbr_worker();
#endif
    storage_tests();
    const char *failed;
    default_error = ESP_ERR_NVS_NO_FREE_PAGES;
    assert(lab_storage_init(&failed) == default_error && !strcmp(failed, "nvs"));
    default_error = ESP_OK;
    lab_error = ESP_ERR_NVS_NEW_VERSION_FOUND;
    assert(lab_storage_init(&failed) == lab_error && !strcmp(failed, "br_lab"));
    assert(lab_storage_recoverable(ESP_ERR_NVS_NEW_VERSION_FOUND));
    assert(lab_storage_recoverable(ESP_ERR_NVS_NO_FREE_PAGES));
    assert(!lab_storage_recoverable(-1));
    char *args[] = {"reset-storage", "nvs", "ERASE"};
    assert(!lab_reset_confirmed(failed, 3, args));
    args[1] = "br_lab";
    assert(!lab_reset_confirmed(failed, 2, args));
    assert(lab_reset_confirmed(failed, 3, args));
    args[2] = "erase";
    assert(!lab_reset_confirmed(failed, 3, args));
    lab_error = ESP_OK;
    assert(lab_storage_init(&failed) == ESP_OK);
    infra_bind(&net);
    net.flags = NETIF_FLAG_UP;
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK && !linklocal_attempts);
    net.flags |= NETIF_FLAG_LINK_UP;
    assert(tcpip_callback_wait(infra_router_interface, &net) == ERR_OK && linklocal_attempts == 1);
    assert(net.ip6_addr_state[0] == IP6_ADDR_TENTATIVE);
    net.ip6_addr_state[0] = IP6_ADDR_PREFERRED;
    manual_tests();
    started = false; // automatic tests model a separate boot
    auto_tests();
    router_link_tests();
    missed_thread_tests();
    election_dad_tests();
    late_neighbor_retry_test();
    second_partition_during_election_test();
    missed_link_and_thread_tests();
    recovery_cycles();
    withdrawal_tests();
    startup_rio_tests();
    delayed_rio_tests();
    dataset_tx_tests();
    silent_identity_tests();
    missed_post_apply_tests();
    route_repair_tests();
    session_race_tests();
    neighbor_withdrawal_test();
    repeated_link_restart_test();
    reconnect_backoff_test();
    empty_link_restart_test();
    rio_report_tests();
#ifdef LAB_BTMF
    initial_ra_tests();
#endif
    stop_rio_tests();
    nd_destination_tests();
    partition_weight_test();
    assert(linklocal_warnings == 8);
    puts("PASS infrastructure and storage");
}
