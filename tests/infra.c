// Drive one production worker iteration at a time, with a deterministic clock.
#include <assert.h>
#include "lwip/err.h"
static err_t tcpip_callback_wait(void (*fn)(void *), void *arg);
#define tcpip_try_callback tcpip_callback_wait
#include "../main/infra.c"
#include "storage.h"

static struct netif net;
static bool locked, enabled, neighbor, mesh_added, route_added, fail_route, stale;
static unsigned token, delivered, retries, registrations, downs;
static int64_t now;
static uint32_t id = 1;
static otDeviceRole role = OT_DEVICE_ROLE_LEADER;
static otOperationalDatasetTlvs dataset = {.mLength = 1, .mTlvs = {1}};
static otExtendedPanId xpan;
static otBorderRoutingState state = OT_BORDER_ROUTING_STATE_UNINITIALIZED;
static bool foreign;

int64_t esp_timer_get_time(void) { return now * 1000; }
otInstance *esp_openthread_get_instance(void) { return NULL; }
bool esp_openthread_lock_acquire(unsigned timeout) { assert(!locked); return locked = true; }
void esp_openthread_lock_release(void) { assert(locked); locked = false; }
static err_t tcpip_callback_wait(void (*fn)(void *), void *arg)
{
    assert(!locked);
    fn(arg);
    return ERR_OK;
}

bool lab_enabled(void) { return enabled; }
void lab_enable(void) { enabled = true; }
void lab_disable(void) { enabled = false; }
void lab_hold_transit(void) { token++; }
unsigned lab_hold_token(void) { return token; }
void lab_finish_hold(unsigned t, bool deliver)
{
    if (t && t == token) {
        if (deliver) delivered++;
        token = 0;
    }
}
void lab_set_nd_receiver(void (*fn)(struct pbuf *)) {}
bool nd_onlink(struct netif *n, struct nd_address *a, const uint8_t *p) { return p != NULL; }
struct nd_message *nd_receive(struct netif *n, struct pbuf *p) { return NULL; }
err_t nd_send(struct netif *n, const struct nd_message *msg) { return ERR_OK; }
struct mld_group *mld6_lookfor_group(struct netif *n, const ip6_addr_t *a) { return NULL; }
err_t mld6_joingroup_netif(struct netif *n, const ip6_addr_t *a) { return ERR_OK; }
err_t mld6_leavegroup_netif(struct netif *n, const ip6_addr_t *a) { return ERR_OK; }

otDeviceRole otThreadGetDeviceRole(otInstance *ot) { return role; }
const char *otThreadDeviceRoleToString(otDeviceRole r) { return "test"; }
const char *otThreadGetNetworkName(otInstance *ot) { return LAB_NAME; }
const otExtendedPanId *otThreadGetExtendedPanId(otInstance *ot) { return &xpan; }
uint32_t otThreadGetPartitionId(otInstance *ot) { return id; }
otError otDatasetGetActiveTlvs(otInstance *ot, otOperationalDatasetTlvs *out)
{
    *out = dataset;
    return OT_ERROR_NONE;
}
otError otThreadGetNextNeighborInfo(otInstance *ot, otNeighborInfoIterator *it, otNeighborInfo *info)
{
    return neighbor ? OT_ERROR_NONE : OT_ERROR_NOT_FOUND;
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
    mesh_added = false;
    return OT_ERROR_NONE;
}
otError otBorderRouterRemoveRoute(otInstance *ot, const otIp6Prefix *p)
{
    assert(!memcmp(p->mPrefix.mFields.m8, ethernet_router, 8));
    route_added = false;
    return OT_ERROR_NONE;
}
otError otBorderRouterRegister(otInstance *ot) { registrations++; return OT_ERROR_NONE; }
otBorderRoutingState otBorderRoutingGetState(otInstance *ot) { return state; }
otError otBorderRoutingInit(otInstance *ot, uint32_t idx, bool up)
{
    state = OT_BORDER_ROUTING_STATE_DISABLED;
    return OT_ERROR_NONE;
}
otError otBorderRoutingSetEnabled(otInstance *ot, bool on)
{
    assert(locked);
    state = on ? OT_BORDER_ROUTING_STATE_RUNNING : OT_BORDER_ROUTING_STATE_DISABLED;
    return OT_ERROR_NONE;
}
otError otPlatInfraIfStateChanged(otInstance *ot, uint32_t idx, bool up)
{
    assert(locked);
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
    return otBorderRoutingGetOnLinkPrefix(ot, p);
}
otError otBorderRoutingGetFavoredOmrPrefix(otInstance *ot, otIp6Prefix *p, otRoutePreference *pref)
{
    p->mLength = 64;
    memcpy(p->mPrefix.mFields.m8, thread_prefix, 8);
    return OT_ERROR_NONE;
}

static bool start(void) { assert(!locked); return true; }
static bool change_identity(void) { dataset.mTlvs[0]++; return start(); }
static void step(int64_t ms)
{
    now = ms;
    unsigned poll = 500;
    worker_step((struct pending_nd){0}, &poll);
    assert(!locked);
}
static void manual_tests(void)
{
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
    assert(enabled && mesh_added && route_added && registrations == 1);
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!enabled && !mesh_added && !route_added && registrations == 2);
    role = OT_DEVICE_ROLE_LEADER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    assert(!enabled);
    assert(infra_publish(NULL) == OT_ERROR_NONE);
    dataset.mTlvs[0]++;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
    assert(!enabled && !mesh_added && !route_added);
    fail_route = true;
    assert(infra_publish(NULL) == OT_ERROR_NO_BUFS);
    assert(!enabled && !mesh_added && !route_added);
}
static void auto_tests(void)
{
    net.flags = NETIF_FLAG_UP | NETIF_FLAG_LINK_UP;
    net.ip6_addr_state[0] = IP6_ADDR_PREFERRED;
    infra_bind(&net);
    role = OT_DEVICE_ROLE_ROUTER;
    assert(infra_start(change_identity) == OT_ERROR_INVALID_STATE);
    stale = true;
    assert(infra_start(start) == OT_ERROR_INVALID_STATE);
    stale = false;
    assert(infra_start(start) == OT_ERROR_NONE);
    neighbor = true;
    step(0);
    step(2999);
    assert(state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(3000);
    assert(lab_route(thread_prefix) == THREAD && partition.qualified_router);
    assert(otPlatInfraIfHasAddress(NULL, index_lan, &current.addr[0]));
    assert(!otPlatInfraIfHasAddress(NULL, index_lan + 1, &current.addr[0]));
    otIp6Address dst = {0};
    uint8_t packet[8] = {0};
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan + 1, &dst, packet, 8) == OT_ERROR_INVALID_ARGS);
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 7) == OT_ERROR_INVALID_ARGS);
    assert(otPlatInfraIfSendIcmp6Nd(NULL, index_lan, &dst, packet, 8) == OT_ERROR_NONE);
    assert(atomic_load(&sent) == 1);
    unsigned poll = 500;
    struct pending_nd item = {lab_generation() - 1, calloc(1, sizeof(struct nd_message))};
    worker_step(item, &poll);
    assert(!atomic_load(&received));
    item = (struct pending_nd){lab_generation(), calloc(1, sizeof(struct nd_message))};
    worker_step(item, &poll);
    assert(atomic_load(&received) == 1);
    role = OT_DEVICE_ROLE_LEADER;
    id++;
    neighbor = false;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE | OT_CHANGED_THREAD_PARTITION_ID |
                         OT_CHANGED_ACTIVE_DATASET, NULL);
    step(3100);
    assert(token && !delivered);
    neighbor = foreign = true;
    step(3200);
    assert(!token && delivered == 1 && retries == 0);
    foreign = false;
    step(3300);
    step(4049);
    assert(retries == 1);
    step(4050);
    step(5000);
    assert(retries == 2);
    unsigned before = downs;
    infra_disconnect();
    assert(lab_route(thread_prefix) == OTHER);
    step(5100);
    assert(downs > before && state == OT_BORDER_ROUTING_STATE_DISABLED);
    step(8100);
    assert(lab_route(thread_prefix) == THREAD);
    role = OT_DEVICE_ROLE_DETACHED;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(8200);
    assert(!enabled && armed && lab_route(thread_prefix) == OTHER);
    role = OT_DEVICE_ROLE_ROUTER;
    infra_thread_changed(OT_CHANGED_THREAD_ROLE, NULL);
    step(8300);
    step(11300);
    assert(enabled && lab_route(thread_prefix) == THREAD);
    dataset.mTlvs[0]++;
    infra_thread_changed(OT_CHANGED_ACTIVE_DATASET, NULL);
    step(11400);
    assert(!armed && !enabled && state == OT_BORDER_ROUTING_STATE_DISABLED);
    assert(infra_start(start) == OT_ERROR_NONE);
    step(12000);
    step(15000);
    infra_stop();
    assert(!enabled && !armed && !installed.valid && state == OT_BORDER_ROUTING_STATE_DISABLED);
}

static esp_err_t default_error, lab_error;
esp_err_t nvs_flash_init(void) { return default_error; }
esp_err_t nvs_flash_init_partition(const char *name)
{
    assert(!default_error && !strcmp(name, "br_lab"));
    return lab_error;
}
int main(void)
{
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
    manual_tests();
    auto_tests();
    puts("PASS infrastructure and storage");
}
