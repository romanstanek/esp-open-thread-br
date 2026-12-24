// Isolated Backbone TMF socket. OpenThread never waits for lwIP. The
// worker prepares one Ethernet binding before it enables the local BBR.
#include "btmf.h"
#include "forward.h"
#include "policy.h"

#include <limits.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openthread/backbone_router_ftd.h>
#include <openthread/platform/udp.h>
#include <openthread/thread.h>
#include "lwip/ip.h"
#include "lwip/mld6.h"
#include "lwip/tcpip.h"
#include "lwip/udp.h"

enum { PORT = 61631, MAX_DATA = 1232, DEPTH = 4, START_POLLS = 50 };

// Immutable from posting setup through completion of teardown.
static struct {
    // A primary-token reader can span teardown and the next start, even
    // after the TCP/IP worker has finished with the rest of this binding.
    atomic_uint generation, epoch, discovery;
    unsigned index;
    struct netif *lan;
    uint8_t group[16];
    bool pinned;
    uint8_t address[16];
} binding;
static atomic_uint wanted, prepared, failed, receiving;
static atomic_bool pending;
// Zero is inactive. Even reserves the next odd primary token, so promotion
// publishes the role and token together without a transient inactive state.
static atomic_uint role_epoch;
static unsigned next_epoch = 2; // OT lock only. Never recycle a cancelled reservation.

static bool current(unsigned session)
{
    return session && session == atomic_load(&wanted) && session != atomic_load(&failed) &&
           lab_enabled() && atomic_load(&binding.generation) == lab_generation() &&
           atomic_load(&binding.epoch) == lab_link_epoch() &&
           atomic_load(&binding.discovery) == lab_discovery_epoch();
}

static unsigned role_token(bool primary)
{
    unsigned token = atomic_load(&role_epoch);
    unsigned session = atomic_load(&receiving);
    return token && (token & 1) == primary && current(session) &&
           session == atomic_load(&prepared) && token == atomic_load(&role_epoch) ? token | 1u : 0;
}

unsigned lab_btmf_primary(void) { return role_token(true); }
unsigned lab_btmf_standby(void) { return role_token(false); }

// Called under the OT lock. A fast role loss and return must still revoke
// every earlier packet and grant before the TCP/IP worker runs again.
void lab_btmf_revoke(void)
{
    if (atomic_load(&role_epoch) & 1) atomic_store(&role_epoch, 0);
}

static void cancel_roles(void)
{
    atomic_store(&role_epoch, 0);
}

void lab_btmf_role_changed(otInstance *ot)
{
    // The notifier may coalesce a promotion and demotion between polls.
    // Two promotion notifications for one reservation imply an intervening
    // loss, even when neither callback reported the secondary state.
    static unsigned notified;
    unsigned reserved = lab_btmf_standby();
    if (reserved && reserved != notified && ot &&
        otBackboneRouterGetState(ot) == OT_BACKBONE_ROUTER_STATE_PRIMARY)
        notified = reserved;
    else
        cancel_roles();
}

static void publish_role(bool primary)
{
    unsigned epoch = atomic_load(&role_epoch);
    if (!epoch || ((epoch & 1) && !primary)) {
        epoch = next_epoch;
        next_epoch = epoch && epoch < UINT_MAX - 1 ? epoch + 2 : 0;
    }
    if (epoch) atomic_store(&role_epoch, epoch | (unsigned)primary);
    else cancel_roles();
}
static atomic_uint drops, received, transmitted, queued;

// OT lock only.
static unsigned serial, waits, stalled;
static bool owned, bound, subscribed;
static otUdpSocket *owner;

// TCP/IP only.
static struct udp_pcb *pcb;
static ip6_addr_t group, local;
static bool joined;
static unsigned active;

struct datagram {
    unsigned session;
    otMessageInfo info;
    uint16_t len;
    uint8_t payload[];
};

// Single TCP/IP producer, single OT consumer. Pbufs and OpenThread
// message pointers never cross task boundaries.
static struct datagram *ring[DEPTH];
static atomic_uint head, tail;

bool lab_btmf_busy(void)
{
    return owned || owner || atomic_load(&wanted) || atomic_load(&pending) ||
           atomic_load(&prepared) || atomic_load(&queued) || atomic_load(&head) != atomic_load(&tail);
}

static bool registered(void)
{
    return binding.index && netif_get_by_index(binding.index) == binding.lan &&
           netif_get_index(binding.lan) == binding.index;
}

static bool link_ready(void)
{
    return netif_is_up(binding.lan) && netif_is_link_up(binding.lan) &&
           ip6_addr_ispreferred(netif_ip6_addr_state(binding.lan, 0)) &&
           ip6_addr_islinklocal(netif_ip6_addr(binding.lan, 0));
}

static bool usable(unsigned session)
{
    if (!session || active != session || !pcb) return false;
    // Even a revoked session may observe the membership disappear before
    // cleanup. Never leave another user's later join on that interface.
    if (joined && (!registered() || !mld6_lookfor_group(binding.lan, &group))) joined = false;
    if (!current(session)) return false;
    if (joined && link_ready() && ip6_addr_cmp_zoneless(&local, netif_ip6_addr(binding.lan, 0)) &&
        pcb->netif_idx == binding.index && pcb->local_port == PORT) return true;
    atomic_store(&failed, session);
    return false;
}

void lab_btmf_check_socket(void)
{
    (void)usable(active);
}

static void receive(void *ctx, struct udp_pcb *from, struct pbuf *p, const ip_addr_t *addr, u16_t port)
{
    (void)ctx;
    if (!p) return;
    unsigned wr = atomic_load(&tail);
    const struct ip6_hdr *hdr = ip6_current_header();
    const ip6_addr_t *dst = hdr ? ip6_current_dest_addr() : NULL;
    if (from != pcb || !usable(active) || active != atomic_load(&receiving) ||
        ip_current_input_netif() != binding.lan || !hdr || !addr || !IP_IS_V6(addr) ||
        !ip6_addr_islinklocal(ip_2_ip6(addr)) || !port || IP6H_HOPLIM(hdr) != 1 ||
        (!ip6_addr_cmp_zoneless(dst, &local) && !ip6_addr_cmp_zoneless(dst, &group)) ||
        !p->tot_len || p->tot_len > MAX_DATA || wr - atomic_load(&head) >= DEPTH) goto drop;
    struct datagram *d = calloc(1, sizeof(*d) + p->tot_len);
    if (!d) goto drop;
    d->session = active;
    d->len = p->tot_len;
    d->info.mPeerPort = port;
    d->info.mSockPort = from->local_port;
    d->info.mIsHostInterface = true;
    d->info.mHopLimit = IP6H_HOPLIM(hdr);
    memcpy(d->info.mSockAddr.mFields.m8, dst->addr, 16);
    memcpy(d->info.mPeerAddr.mFields.m8, ip_2_ip6(addr)->addr, 16);
    if (pbuf_copy_partial(p, d->payload, d->len, 0) != d->len) {
        free(d);
        goto drop;
    }
    ring[wr % DEPTH] = d;
    atomic_store(&tail, wr + 1);
    pbuf_free(p);
    return;
drop:
    atomic_fetch_add(&drops, 1);
    pbuf_free(p);
}

static void cleanup(void)
{
    if (pcb) udp_remove(pcb);
    pcb = NULL;
    if (joined && registered() && mld6_lookfor_group(binding.lan, &group))
        mld6_leavegroup_netif(binding.lan, &group);
    joined = false;
    active = 0;
    atomic_store(&prepared, 0);
}

static void reconcile(void *ctx)
{
    (void)ctx;
    unsigned session = atomic_load(&wanted);
    if (active && !usable(active)) cleanup();
    if (!active && current(session)) {
        if (!registered() || !link_ready()) goto fail;
        local = *netif_ip6_addr(binding.lan, 0);
        if (binding.pinned && memcmp(binding.address, local.addr, 16)) goto fail;
        memset(&group, 0, sizeof(group));
        memcpy(group.addr, binding.group, 16);
        ip6_addr_assign_zone(&group, IP6_MULTICAST, binding.lan);
        pcb = udp_new_ip_type(IPADDR_TYPE_V6);
        if (!pcb || udp_bind(pcb, IP6_ADDR_ANY, PORT) != ERR_OK) goto fail;
        udp_bind_netif(pcb, binding.lan);
        udp_set_multicast_netif_index(pcb, binding.index);
        udp_set_multicast_ttl(pcb, 1);
        pcb->ttl = 1;
        joined = mld6_joingroup_netif(binding.lan, &group) == ERR_OK;
        active = session;
        if (!usable(session)) goto fail;
        udp_recv(pcb, receive, NULL);
        atomic_store(&prepared, session);
    }
    atomic_store(&pending, false);
    return;
fail:
    cleanup();
    atomic_store(&failed, session);
    atomic_store(&pending, false);
}

static bool schedule(void)
{
    if (atomic_exchange(&pending, true)) return true;
    if (tcpip_try_callback(reconcile, NULL) == ERR_OK) return true;
    atomic_store(&pending, false);
    return false;
}

static void transmit(void *ctx)
{
    struct datagram *d = ctx;
    bool ok = false;
    if (usable(d->session) && atomic_load(&receiving) == d->session) {
        ip_addr_t dest;
        ip_addr_copy_from_ip6(dest, group);
        struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, d->len, PBUF_RAM);
        if (p) {
            // The OT and Ethernet tasks can revoke the socket while we
            // allocate or copy. Check again at the UDP handoff.
            ok = pbuf_take(p, d->payload, d->len) == ERR_OK &&
                 usable(d->session) && atomic_load(&receiving) == d->session &&
                 udp_sendto_if(pcb, p, &dest, PORT, binding.lan) == ERR_OK;
            pbuf_free(p);
        }
    }
    atomic_fetch_add(ok ? &transmitted : &drops, 1);
    atomic_fetch_sub(&queued, 1);
    free(d);
}

static bool valid(otUdpSocket *s)
{
    return s && owner == s && owned && s->mNetifId == OT_NETIF_BACKBONE &&
           current(serial) && atomic_load(&prepared) == serial;
}

otError otPlatUdpSocket(otUdpSocket *s)
{
    if (!s || !s->mHandler || owner || !owned || s->mNetifId != OT_NETIF_BACKBONE ||
        !current(serial) || atomic_load(&prepared) != serial) return OT_ERROR_INVALID_STATE;
    owner = s;
    return OT_ERROR_NONE;
}

otError otPlatUdpBindToNetif(otUdpSocket *s, otNetifIdentifier id)
{
    return valid(s) && id == OT_NETIF_BACKBONE ? OT_ERROR_NONE : OT_ERROR_INVALID_STATE;
}

otError otPlatUdpBind(otUdpSocket *s)
{
    static const uint8_t zero[16];
    if (!valid(s) || s->mSockName.mPort != PORT ||
        memcmp(s->mSockName.mAddress.mFields.m8, zero, 16)) return OT_ERROR_INVALID_ARGS;
    bound = true;
    return OT_ERROR_NONE;
}

otError otPlatUdpConnect(otUdpSocket *s)
{
    (void)s;
    return OT_ERROR_NOT_IMPLEMENTED;
}

otError otPlatUdpJoinMulticastGroup(otUdpSocket *s, otNetifIdentifier id, const otIp6Address *addr)
{
    if (!valid(s) || !bound || id != OT_NETIF_BACKBONE || !addr ||
        memcmp(addr->mFields.m8, binding.group, 16)) return OT_ERROR_INVALID_ARGS;
    subscribed = true;
    atomic_store(&receiving, serial);
    return OT_ERROR_NONE;
}

otError otPlatUdpLeaveMulticastGroup(otUdpSocket *s, otNetifIdentifier id, const otIp6Address *addr)
{
    if (!s || s != owner || !subscribed || id != OT_NETIF_BACKBONE || !addr ||
        memcmp(addr->mFields.m8, binding.group, 16)) return OT_ERROR_INVALID_ARGS;
    subscribed = false;
    cancel_roles();
    atomic_store(&receiving, 0);
    atomic_store(&failed, serial);
    return OT_ERROR_NONE;
}

otError otPlatUdpClose(otUdpSocket *s)
{
    if (!s || owner != s) return OT_ERROR_INVALID_STATE;
    cancel_roles();
    atomic_store(&receiving, 0);
    atomic_store(&failed, serial);
    bound = subscribed = false;
    owner = NULL;
    return OT_ERROR_NONE;
}

otError otPlatUdpSend(otUdpSocket *s, otMessage *message, const otMessageInfo *info)
{
    if (!valid(s) || !subscribed || !message || !info || !info->mIsHostInterface ||
        info->mSockPort != PORT || info->mPeerPort != PORT || info->mHopLimit != 1 ||
        memcmp(info->mPeerAddr.mFields.m8, binding.group, 16)) return OT_ERROR_INVALID_ARGS;
    uint16_t len = otMessageGetLength(message);
    if (!len || len > MAX_DATA) return OT_ERROR_INVALID_ARGS;
    if (atomic_load(&queued) >= DEPTH) return OT_ERROR_NO_BUFS;
    struct datagram *d = malloc(sizeof(*d) + len);
    if (!d) return OT_ERROR_NO_BUFS;
    d->session = serial;
    d->len = len;
    atomic_fetch_add(&queued, 1);
    if (otMessageRead(message, 0, d->payload, len) != len ||
        tcpip_try_callback(transmit, d) != ERR_OK) {
        atomic_fetch_sub(&queued, 1);
        free(d);
        return OT_ERROR_NO_BUFS;
    }
    otMessageFree(message);
    return OT_ERROR_NONE;
}

static void drain(otInstance *ot)
{
    unsigned rd = atomic_load(&head);
    unsigned limit = atomic_load(&tail);
    while (rd != limit) {
        struct datagram *d = ring[rd % DEPTH];
        atomic_store(&head, ++rd);
        bool delivered = false;
        if (ot && d->session == serial && valid(owner) && subscribed) {
            otMessageSettings settings = {.mLinkSecurityEnabled = false, .mPriority = OT_MESSAGE_PRIORITY_NORMAL};
            otMessage *m = otUdpNewMessage(ot, &settings);
            if (m) {
                if (otMessageAppend(m, d->payload, d->len) == OT_ERROR_NONE &&
                    valid(owner) && subscribed) {
                    owner->mHandler(owner->mContext, m, &d->info);
                    delivered = true;
                }
                otMessageFree(m);
            }
        }
        atomic_fetch_add(delivered ? &received : &drops, 1);
        free(d);
    }
}

static bool attached(otInstance *ot)
{
    otDeviceRole role = otThreadGetDeviceRole(ot);
    return role == OT_DEVICE_ROLE_ROUTER || role == OT_DEVICE_ROLE_LEADER;
}

static bool start(otInstance *ot, struct netif *lan, const uint8_t *address)
{
    unsigned discovery = lab_discovery_epoch();
    unsigned generation = lab_generation();
    unsigned epoch = lab_link_epoch();
    if (!ot || !lan || !lab_enabled() || !attached(ot) || owner || owned ||
        atomic_load(&wanted) || atomic_load(&pending) || atomic_load(&prepared) ||
        otBackboneRouterGetState(ot) != OT_BACKBONE_ROUTER_STATE_DISABLED) return false;
    const otMeshLocalPrefix *prefix = otThreadGetMeshLocalPrefix(ot);
    if (!prefix) return false;
    binding.lan = lan;
    binding.index = netif_get_index(lan);
    binding.pinned = address != NULL;
    if (address) memcpy(binding.address, address, sizeof(binding.address));
    atomic_store(&binding.generation, generation);
    atomic_store(&binding.epoch, epoch);
    atomic_store(&binding.discovery, discovery);
    binding.group[0] = 0xff;
    binding.group[1] = 0x32;
    binding.group[3] = 64;
    memcpy(binding.group + 4, prefix->m8, 8);
    binding.group[15] = 3;
    if (!++serial) ++serial;
    waits = stalled = 0;
    atomic_store(&wanted, serial);
    if (current(serial) && schedule()) return true;
    atomic_store(&wanted, 0);
    return false;
}

bool lab_btmf_start(otInstance *ot, struct netif *lan)
{
    return start(ot, lan, NULL);
}

bool lab_btmf_start_auto(otInstance *ot, struct netif *lan, const uint8_t address[16])
{
    return address && start(ot, lan, address);
}

void lab_btmf_stop(otInstance *ot)
{
    atomic_store(&wanted, 0);
    cancel_roles();
    atomic_store(&receiving, 0);
    if (owned && ot) {
        owned = false;
        otBackboneRouterSetEnabled(ot, false);
    }
    if (atomic_load(&prepared)) schedule();
    drain(NULL);
}

void lab_btmf_poll(otInstance *ot, bool ready_for_bbr)
{
    unsigned session = atomic_load(&wanted);
    if (!session) {
        if (owned || atomic_load(&prepared) || atomic_load(&head) != atomic_load(&tail))
            lab_btmf_stop(ot);
        return;
    }
    const otMeshLocalPrefix *prefix = ot ? otThreadGetMeshLocalPrefix(ot) : NULL;
    if (!ready_for_bbr || !current(session) || !prefix || !attached(ot) ||
        memcmp(prefix->m8, binding.group + 4, 8)) {
        lab_btmf_stop(ot);
        return;
    }
    // Bound both initial preflight and subsequent liveness checks. A
    // blocked TCP/IP worker must not leave the role advertised indefinitely.
    if (atomic_load(&pending)) {
        if (++stalled >= START_POLLS) lab_btmf_stop(ot);
        return;
    }
    stalled = 0;
    if (atomic_load(&prepared) != session) return;
    if (!owned) {
        if (otBackboneRouterGetState(ot) != OT_BACKBONE_ROUTER_STATE_DISABLED) {
            lab_btmf_stop(ot);
            return;
        }
        owned = true;
        otBackboneRouterSetEnabled(ot, true);
    }
    otBackboneRouterState role = otBackboneRouterGetState(ot);
    if (role == OT_BACKBONE_ROUTER_STATE_DISABLED ||
        (!subscribed && ++waits >= START_POLLS)) {
        lab_btmf_stop(ot);
        return;
    }
    if (!schedule()) {
        lab_btmf_stop(ot);
        return;
    }
    if (!subscribed || !valid(owner)) {
        cancel_roles();
    } else if (role == OT_BACKBONE_ROUTER_STATE_PRIMARY) {
        publish_role(true);
    } else if (role == OT_BACKBONE_ROUTER_STATE_SECONDARY) {
        publish_role(false);
    } else {
        cancel_roles();
    }
    drain(ot);
}

void lab_btmf_status(void)
{
    printf("btmf requested=%d prepared=%d owned=%d subscribed=%d tx=%u rx=%u drops=%u\n",
           atomic_load(&wanted) != 0, atomic_load(&prepared) != 0, owned,
           subscribed && valid(owner), atomic_load(&transmitted), atomic_load(&received), atomic_load(&drops));
}
