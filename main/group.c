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
enum { STANDBY_MS = 300000 };
static atomic_ullong valid_through; // inclusive, also checked by the OT queue
static uint64_t grant_until; // exclusive standby deadline, zero for direct grants
// Only the TCP/IP thread may arm or consume a standby request.
static struct {
    unsigned primary, monitor, generation, discovery;
    uint64_t until;
} standby;
static struct lab_group_request state;
static ip6_addr_t destination;

unsigned lab_group_token(void)
{
    unsigned token = atomic_load(&grant);
    return (token & 1) && lab_group_now() <= atomic_load(&valid_through) && lab_enabled() &&
           atomic_load(&generation) == lab_generation() &&
           atomic_load(&discovery) == lab_discovery_epoch() &&
           (atomic_load(&automatic) ? lab_auto_ready() : !lab_automatic()) &&
           atomic_load(&primary) == lab_btmf_primary() && atomic_load(&monitor) == lab_mld_session() &&
           token == atomic_load(&grant) ? token : 0;
}

void lab_group_revoke(void)
{
    unsigned token = atomic_load(&grant);
    // A listener withdrawal may advance the active token concurrently.
    while ((token & 1) && !atomic_compare_exchange_strong(&grant, &token, token + 1)) {
        // Retry with the observed value while the grant is still active.
    }
}

static bool ready(const struct netif *n)
{
    return n && netif_is_up(n) && netif_is_link_up(n) && n->output_ip6;
}

void lab_group_local_address(const uint8_t address[16])
{
    if ((state.active || state.pending) && !memcmp(state.host, address, 16)) {
        // Fence the worker immediately. Leave MLD cleanup to group_sync.
        state.pending = false;
        lab_group_revoke();
    }
}

void lab_group_check_membership(struct netif *lan)
{
    if (state.joined && (!lan || !mld6_lookfor_group(lan, &destination))) {
        // Rejoining before group_sync must neither revive queued traffic
        // nor transfer another user's membership to our cleanup path.
        state.joined = false;
        lab_group_revoke();
    }
}

void group_close(struct mcast_tracker *tracker, struct netif *lan)
{
    lab_group_revoke();
    mcast_set_enabled(tracker, false);
    if (state.joined && lan && mld6_lookfor_group(lan, &destination))
        mld6_leavegroup_netif(lan, &destination);
    state.pending = state.joined = state.active = false;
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
    const uint8_t *host = request->automatic ? request->host : ethernet_host;
    if (local(c->lan, host) || local(c->mesh, host)) return false;
    if (!request->automatic) return !lab_automatic();
    return lab_auto_ready() && lab_unicast_endpoint(host) && lab_route(host) == ETHERNET;
}

void group_sync(const struct group_context *c, struct lab_group_request *request)
{
    unsigned epoch = lab_discovery_epoch();
    bool ready_now = c->monitor && c->monitor == lab_mld_session() && lab_enabled() &&
                     c->generation == lab_generation() && ready(c->mesh) && ready(c->lan);
    bool live = ready_now && c->primary && c->primary == lab_btmf_primary() &&
                listener_snapshot_poll(c->receiver, c->tracker, c->now);
    bool replace = request && request->action != GROUP_STATUS;
    if (replace || !ready_now || (state.active && (!live || !lab_group_token() || !allowed_host(c, &state))))
        group_close(c->tracker, c->lan);

    bool activate = false;
    uint64_t until = 0;
    if (state.pending) {
        // Promotion advances the monitor once. The old listener table
        // cannot authorize a packet, even if it named the same group.
        // The OT worker may publish promotion after group_context was
        // sampled. Wait for lwIP to advance the monitor in that case.
        bool waiting = !c->primary && c->monitor == standby.monitor &&
                       (standby.primary == lab_btmf_standby() || standby.primary == lab_btmf_primary());
        bool promoted = c->primary == standby.primary && c->monitor == standby.monitor + 2;
        if ((!waiting && !promoted) || c->now >= standby.until ||
            epoch != standby.discovery || c->generation != standby.generation ||
            !allowed_host(c, &state)) {
            group_close(c->tracker, c->lan);
        } else if (promoted && live &&
                   mcast_has_listener(c->tracker, MCAST_LINK_THREAD, state.address, c->now)) {
            activate = true;
            until = standby.until;
            state.pending = false;
        }
    }
    if (ready_now && replace && (request->action == GROUP_ON || request->action == GROUP_STANDBY) &&
        allowed_host(c, request) && allowed_port(request->port) && request->address[1] == 0x35 &&
        mcast_validate_group(request->address, MCAST_SCOPE_SITE_LOCAL) == MCAST_OK) {
        if (request->action == GROUP_STANDBY && request->automatic && !c->primary &&
            c->now <= UINT64_MAX - STANDBY_MS && request->expected_primary &&
            request->expected_primary == lab_btmf_standby()) {
            standby.primary = request->expected_primary;
            standby.monitor = c->monitor;
            standby.generation = c->generation;
            standby.discovery = epoch;
            standby.until = c->now + STANDBY_MS;
            state.pending = true;
        }
        activate = request->action == GROUP_ON && live;
        if (activate || state.pending) {
            memcpy(state.address, request->address, 16);
            state.automatic = request->automatic;
            memcpy(state.host, state.automatic ? request->host : ethernet_host, 16);
            state.port = request->port;
        }
    }
    // Check the previous deadline above before publishing a replacement
    // snapshot. A delayed service call cannot bridge a gap in monitoring.
    if (activate) grant_until = until;
    if (activate || state.active) {
        uint64_t captured = c->receiver->captured_ms;
        uint32_t age_limit = c->receiver->cfg.max_age_ms;
        uint64_t last = captured > UINT64_MAX - age_limit ? UINT64_MAX : captured + age_limit;
        if (grant_until && last >= grant_until) last = grant_until - 1;
        atomic_store(&valid_through, last);
    }
    if (activate) {
        mcast_leave_group(c->tracker, MCAST_LINK_ETHERNET, state.address, c->now);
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
    }
    if (state.active) {
        bool want = mcast_has_listener(c->tracker, MCAST_LINK_THREAD, state.address, c->now);
        if (want && !state.joined)
            state.joined = mld6_joingroup_netif(c->lan, &destination) == ERR_OK;
        if (!want && state.joined) {
            // A listener can register again before the OT queue drains.
            // Invalidate old packets without extending the deadline or
            // changing permission for traffic in the reverse direction.
            // Adding two preserves the revoked bit if a stop raced us.
            atomic_fetch_add(&grant, 2);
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
