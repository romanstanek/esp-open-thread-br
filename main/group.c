// One explicitly granted UDP group. Only the TCP/IP worker touches
// membership, packet bytes and forwarding policy.
#include "group.h"
#include "group_tx.h"
#include "btmf.h"
#include "forward.h"
#include "policy.h"
#include <stdatomic.h>
#include <string.h>
#include "lwip/mld6.h"
#include "lwip/netif.h"

static atomic_uint grant, primary, monitor, generation, discovery;
static atomic_bool automatic;
static struct lab_group_request state;
static ip6_addr_t destination;

unsigned lab_group_token(void)
{
    unsigned token = atomic_load(&grant);
    return (token & 1) && lab_enabled() && atomic_load(&generation) == lab_generation() &&
           atomic_load(&discovery) == lab_discovery_epoch() &&
           (atomic_load(&automatic) ? lab_auto_ready() : !lab_automatic()) &&
           atomic_load(&primary) == lab_btmf_primary() && atomic_load(&monitor) == lab_mld_session() &&
           token == atomic_load(&grant) ? token : 0;
}

void lab_group_revoke(void)
{
    unsigned token = atomic_load(&grant);
    if (token & 1) atomic_compare_exchange_strong(&grant, &token, token + 1);
}

static bool ready(const struct netif *n)
{
    return n && netif_is_up(n) && netif_is_link_up(n) && n->output_ip6;
}

void group_close(struct mcast_tracker *tracker, struct netif *lan)
{
    lab_group_revoke();
    mcast_set_enabled(tracker, false);
    if (state.joined && lan && mld6_lookfor_group(lan, &destination))
        mld6_leavegroup_netif(lan, &destination);
    state.joined = state.active = false;
}

static bool allowed_port(unsigned port)
{
    return port && port != 5353 && port != 61631;
}

static bool local(const struct netif *n, const uint8_t *address)
{
    for (int i = 0; i < LWIP_IPV6_NUM_ADDRESSES; i++)
        if (ip6_addr_isvalid(netif_ip6_addr_state(n, i)) &&
            !memcmp(netif_ip6_addr(n, i)->addr, address, 16)) return true;
    return false;
}

static bool allowed_host(const struct group_context *c, const struct lab_group_request *request)
{
    if (!request->automatic) return !lab_automatic();
    return lab_auto_ready() && lab_unicast_endpoint(request->host) && lab_route(request->host) == ETHERNET &&
           !local(c->lan, request->host) && !local(c->mesh, request->host);
}

void group_sync(const struct group_context *c, struct lab_group_request *request)
{
    unsigned epoch = lab_discovery_epoch();
    bool live = c->primary && c->monitor && lab_enabled() && ready(c->mesh) && ready(c->lan) &&
                listener_snapshot_poll(c->receiver, c->tracker, c->now);
    if ((request && request->action != GROUP_STATUS) || !live || !lab_group_token())
        group_close(c->tracker, c->lan);

    if (live && request && request->action == GROUP_ON && allowed_host(c, request) &&
        allowed_port(request->port) && request->address[1] == 0x35 &&
        mcast_validate_group(request->address, MCAST_SCOPE_SITE_LOCAL) == MCAST_OK) {
        // Require a fresh wired report after every grant.
        mcast_leave_group(c->tracker, MCAST_LINK_ETHERNET, request->address, c->now);
        memcpy(state.address, request->address, 16);
        state.automatic = request->automatic;
        memcpy(state.host, state.automatic ? request->host : ethernet_host, 16);
        state.port = request->port;
        memset(&destination, 0, sizeof(destination));
        memcpy(destination.addr, state.address, 16);
        ip6_addr_assign_zone(&destination, IP6_MULTICAST, c->lan);
        atomic_store(&generation, c->generation);
        atomic_store(&discovery, epoch);
        atomic_store(&automatic, state.automatic);
        atomic_store(&primary, c->primary);
        atomic_store(&monitor, c->monitor);
        atomic_fetch_add(&grant, 1);
        state.active = true;
        mcast_set_enabled(c->tracker, true);
    } else if (state.active && !allowed_host(c, &state)) {
        group_close(c->tracker, c->lan);
    }
    if (state.active) {
        bool want = mcast_has_listener(c->tracker, MCAST_LINK_THREAD, state.address, c->now);
        if (want && !state.joined)
            state.joined = mld6_joingroup_netif(c->lan, &destination) == ERR_OK;
        if (!want && state.joined) {
            mld6_leavegroup_netif(c->lan, &destination);
            state.joined = false;
        }
        if (!lab_group_token() || (want && (!state.joined || !mld6_lookfor_group(c->lan, &destination))))
            group_close(c->tracker, c->lan);
    }
    if (request) {
        *request = state;
        request->sent = lab_group_sent();
        request->dropped = lab_group_dropped();
    }
}

void group_forward(const struct group_context *c, struct netif *in, struct pbuf *packet)
{
    static uint8_t bytes[MCAST_MAX_PACKET_LEN];
    unsigned token = lab_group_token();
    bool wired = in == c->lan;
    if (!token || !state.active || (!wired && in != c->mesh) || packet->tot_len < 48 ||
        pbuf_copy_partial(packet, bytes, 48, 0) != 48 ||
        memcmp(bytes + 24, state.address, 16)) return;
    uint8_t *src = bytes + 8;
    size_t len = 40u + ((unsigned)bytes[4] << 8) + bytes[5];
    struct netif *out = wired ? c->mesh : c->lan;
    if (len < 48 || len > sizeof(bytes) || len > packet->tot_len || (out->mtu && len > out->mtu) ||
        bytes[6] != SERVICE_UDP || !allowed_port(((unsigned)bytes[40] << 8) + bytes[41]) ||
        ((unsigned)bytes[42] << 8) + bytes[43] != state.port ||
        (wired ? (!state.joined || memcmp(src, state.host, 16)) :
                 (state.automatic || memcmp(src, thread_prefix, 8))) ||
        local(c->lan, src) || local(c->mesh, src) ||
        pbuf_copy_partial(packet, bytes, len, 0) != len ||
        listener_snapshot_prepare(c->receiver, c->tracker, wired ? MCAST_LINK_ETHERNET : MCAST_LINK_THREAD,
                                  bytes, &len, c->now).reason != MCAST_ALLOW ||
        token != lab_group_token()) {
        state.rejected++;
        return;
    }
    if (wired) {
        if (lab_group_enqueue(token, bytes, len, c->now)) state.queued++;
        else state.errors++;
        return;
    }
    struct pbuf *copy = pbuf_alloc(PBUF_LINK, len, PBUF_RAM);
    if (copy && pbuf_take(copy, bytes, len) == ERR_OK && token == lab_group_token() &&
        out->output_ip6(out, copy, &destination) == ERR_OK) state.ethernet++;
    else state.errors++;
    if (copy) pbuf_free(copy);
}
