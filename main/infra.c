#include "infra.h"
#include "forward.h"
#include "policy.h"
#include "nd.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include "esp_netif_net_stack.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "lwip/mld6.h"
#include "lwip/tcpip.h"
#include "openthread/border_routing.h"
#include "openthread/platform/infra_if.h"
#include "openthread/thread.h"

static esp_netif_t *eth;
static struct netif *lan;
static uint32_t index_lan;
static QueueHandle_t rx;
static atomic_bool configured;
// A worker can hold a packet or route snapshot across stop/start.
static atomic_uint session;
struct pending_nd {
    unsigned session;
    struct nd_message *msg;
};
static atomic_uint sent, received, dropped;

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

struct snapshot {
    bool up;
    unsigned count;
    otIp6Address addr[LWIP_IPV6_NUM_ADDRESSES];
};
static struct snapshot current; // protected by the OpenThread lock
static struct nd_address onlink = { .owned = -1 };

bool otPlatInfraIfHasAddress(otInstance *ot, uint32_t index, const otIp6Address *address)
{
    if (index != index_lan) return false;
    for (unsigned i = 0; i < current.count; i++)
        if (!memcmp(address, &current.addr[i], 16)) return true;
    return false;
}

// Never block the OpenThread main loop waiting for lwIP or vice versa.
static void transmit(void *arg)
{
    struct nd_message *msg = arg;
    if (nd_send(lan, msg) == ERR_OK) atomic_fetch_add(&sent, 1);
    else atomic_fetch_add(&dropped, 1);
    free(msg);
}

otError otPlatInfraIfSendIcmp6Nd(otInstance *ot, uint32_t index, const otIp6Address *dest,
                                const uint8_t *data, uint16_t len)
{
    if (!atomic_load(&configured) || index != index_lan || len < 8 || len > 1460) return OT_ERROR_INVALID_ARGS;
    struct nd_message *msg = calloc(1, sizeof(*msg) + len);
    if (!msg) return OT_ERROR_NO_BUFS;
    memcpy(msg->address.addr, dest, 16);
    msg->length = len;
    memcpy(msg->data, data, len);
    if (tcpip_try_callback(transmit, msg) != ERR_OK) {
        free(msg);
        return OT_ERROR_NO_BUFS;
    }
    return OT_ERROR_NONE;
}

static void receive(struct pbuf *p)
{
    if (!atomic_load(&configured) || !lab_enabled()) return;
    struct pending_nd item = {atomic_load(&session), nd_receive(lan, p)};
    if (item.msg && xQueueSend(rx, &item, 0) != pdTRUE) {
        atomic_fetch_add(&dropped, 1);
        free(item.msg);
    }
}

static bool joined_routers; // owned MLD membership, TCP/IP thread only

static void inspect(void *arg)
{
    struct snapshot *s = arg;
    ip6_addr_t routers;
    ip6_addr_set_allrouters_linklocal(&routers);
    ip6_addr_assign_zone(&routers, IP6_MULTICAST, lan);
    if (!lab_enabled() || !netif_is_up(lan) || !netif_is_link_up(lan) ||
        !ip6_addr_isvalid(netif_ip6_addr_state(lan, 0))) {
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
    s->up = true;
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++)
        if (ip6_addr_isvalid(netif_ip6_addr_state(lan, i)))
            memcpy(&s->addr[s->count++], netif_ip6_addr(lan, i)->addr, 16);
}

struct routes {
    unsigned session;
    otIp6Prefix link, omr;
    bool valid;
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
    struct routes *r = arg;
    if (r->session != atomic_load(&session)) return;
    const uint8_t *link = r->link.mPrefix.mFields.m8;
    const uint8_t *mesh = r->omr.mPrefix.mFields.m8;
    bool active = lab_enabled() && r->valid && memcmp(link, mesh, 8) != 0;
    if (!nd_onlink(lan, &onlink, active ? link : NULL)) {
        if (installed.valid) lab_auto_routes(NULL, NULL);
        installed.valid = false;
        return;
    }
    if (!installed.valid || memcmp(link, installed.link.mPrefix.mFields.m8, 8) ||
        memcmp(mesh, installed.omr.mPrefix.mFields.m8, 8)) {
        lab_auto_routes(link, mesh);
        installed = *r;
    }
}

static void prepare(void *arg)
{
    struct routes empty = { .session = atomic_fetch_add(&session, 1) + 1 };
    if (atomic_load(&configured)) apply(&empty);
    lab_set_nd_receiver(receive);
}

// Called under the OT lock. Let the manager send its withdrawal before
// marking the interface down, even when Ethernet is still connected.
static void stop_manager(otInstance *ot)
{
    if (otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_UNINITIALIZED) {
        otBorderRoutingSetEnabled(ot, false);
        otPlatInfraIfStateChanged(ot, index_lan, false);
    }
    current = (struct snapshot){0};
}

static void drain(void)
{
    struct pending_nd item;
    while (xQueueReceive(rx, &item, 0) == pdTRUE) free(item.msg);
}

static void worker(void *arg)
{
    for (;;) {
        struct pending_nd item = {0};
        xQueueReceive(rx, &item, pdMS_TO_TICKS(500));
        if (!atomic_load(&configured)) {
            free(item.msg);
            continue;
        }
        struct nd_message *msg = item.msg;
        struct snapshot next = {0};
        struct routes routes = { .session = atomic_load(&session) };
        if (tcpip_callback_wait(inspect, &next) != ERR_OK) next.up = false;
        esp_openthread_lock_acquire(portMAX_DELAY);
        otInstance *ot = esp_openthread_get_instance();
        if (routes.session != atomic_load(&session)) {
            esp_openthread_lock_release();
            free(msg);
            continue;
        }
        if (!lab_enabled()) {
            stop_manager(ot);
        } else {
            current = next;
            otPlatInfraIfStateChanged(ot, index_lan, next.up);
            if (next.up && msg && item.session == routes.session) {
                otIp6Address src;
                memcpy(&src, msg->address.addr, 16);
                otPlatInfraIfRecvIcmp6Nd(ot, index_lan, &src, msg->data, msg->length);
                atomic_fetch_add(&received, 1);
            }
            otRoutePreference pref;
            routes.valid = next.up &&
                otBorderRoutingGetFavoredOmrPrefix(ot, &routes.omr, &pref) == OT_ERROR_NONE &&
                otBorderRoutingGetFavoredOnLinkPrefix(ot, &routes.link) == OT_ERROR_NONE &&
                routes.omr.mLength == 64 && routes.link.mLength == 64;
        }
        esp_openthread_lock_release();
        free(msg);
        tcpip_callback_wait(apply, &routes);
    }
}

otError infra_start(void)
{
    if (lab_enabled()) return OT_ERROR_NONE;
    if (!esp_netif_is_netif_up(eth)) return OT_ERROR_INVALID_STATE;
    esp_openthread_lock_acquire(portMAX_DELAY);
    otInstance *ot = esp_openthread_get_instance();
    otError err = OT_ERROR_NONE;
    if (otThreadGetDeviceRole(ot) != OT_DEVICE_ROLE_LEADER ||
        strcmp(otThreadGetNetworkName(ot), LAB_NAME) != 0) {
        esp_openthread_lock_release();
        return OT_ERROR_INVALID_STATE;
    }
    if (otBorderRoutingGetState(ot) == OT_BORDER_ROUTING_STATE_UNINITIALIZED) {
        // lwIP assigns the actual index during driver start, after infra_bind.
        index_lan = netif_get_index(lan);
        err = otBorderRoutingInit(ot, index_lan, false);
    } else {
        stop_manager(ot);
    }
    esp_openthread_lock_release();
    if (err != OT_ERROR_NONE) return err;

    static TaskHandle_t task;
    if (!rx) rx = xQueueCreate(8, sizeof(struct pending_nd));
    if (!rx) return OT_ERROR_NO_BUFS;
    if (!task && xTaskCreate(worker, "infra", 5120, NULL, 4, &task) != pdPASS)
        return OT_ERROR_NO_BUFS;
    drain();
    if (tcpip_callback_wait(prepare, NULL) != ERR_OK) return OT_ERROR_NO_BUFS;
    esp_openthread_lock_acquire(portMAX_DELAY);
    if (otThreadGetDeviceRole(ot) != OT_DEVICE_ROLE_LEADER ||
        strcmp(otThreadGetNetworkName(ot), LAB_NAME) != 0)
        err = OT_ERROR_INVALID_STATE;
    if (err == OT_ERROR_NONE) err = otBorderRoutingSetEnabled(ot, true);
    if (err == OT_ERROR_NONE) {
        // Publish the initial empty policy before enabling either packet path.
        if (!atomic_load(&configured)) lab_begin_auto();
        atomic_store(&configured, true);
        lab_enable();
    }
    esp_openthread_lock_release();
    return err;
}

void infra_stop(void)
{
    esp_openthread_lock_acquire(portMAX_DELAY);
    lab_disable();
    otInstance *ot = esp_openthread_get_instance();
    stop_manager(ot);
    esp_openthread_lock_release();
    drain();
    struct routes empty = { .session = atomic_load(&session) };
    tcpip_callback_wait(apply, &empty);
}

void infra_status(void)
{
    struct routes r = {0};
    if (tcpip_callback_wait(read_routes, &r) == ERR_OK && r.valid && lab_enabled()) {
        char link[OT_IP6_PREFIX_STRING_SIZE], mesh[OT_IP6_PREFIX_STRING_SIZE];
        otIp6PrefixToString(&r.link, link, sizeof(link));
        otIp6PrefixToString(&r.omr, mesh, sizeof(mesh));
        printf("routes ready ethernet=%s thread=%s\n", link, mesh);
    } else {
        puts("automatic routes inactive");
    }
    printf("ND sent=%u received=%u dropped=%u\n", atomic_load(&sent),
           atomic_load(&received), atomic_load(&dropped));
}
