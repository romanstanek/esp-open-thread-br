#include "srp_mdns.h"

#include <stdio.h>
#include <string.h>

#include "openthread/ip6.h"
#include "openthread/mdns.h"
#include "openthread/message.h"
#include "openthread/platform/mdns_socket.h"
#include "srp.h"

#if !OPENTHREAD_CONFIG_MULTICAST_DNS_ENABLE || !OPENTHREAD_CONFIG_MULTICAST_DNS_PUBLIC_API_ENABLE
#error "srp_mdns.c requires OpenThread native mDNS with its public API (LAB_SRP_MDNS=ON)"
#endif
#if !defined(OPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF) || OPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF
#error "Lab mDNS is opt-in. Set OPENTHREAD_CONFIG_MULTICAST_DNS_AUTO_ENABLE_ON_INFRA_IF=0"
#endif
#if OPENTHREAD_CONFIG_PLATFORM_DNSSD_ENABLE
#error "Use OpenThread native mDNS, not a platform DNS-SD library"
#endif

// All state is guarded by the OT lock.
static const struct lab_mdns_backend *backend;
static uint32_t bound_ifindex;
static otInstance *owner_ot; // instance whose mDNS core this module enabled
static bool listening;       // socket open on bound_ifindex
static bool owned;           // this module enabled upstream mDNS
static bool opening;         // lab_srp_mdns_start is enabling upstream mDNS
static bool stop_pending;    // SRP ownership lost; disable core on next safe call
static struct lab_mdns_stats stats;

static const uint8_t group[16] = {0xff, 0x02, [15] = 0xfb};

static void close_socket(void)
{
    if (listening) backend->close();
    listening = false;
}

static void reset_session(void)
{
    close_socket();
    owned = false;
    stop_pending = false;
    owner_ot = NULL;
}

#ifdef LAB_SRP_INTERPOSE
// Automatic control on the same running interface changes no socket state.
// It can be cleared before the next poll, so relinquish our grant now.
// The native core belongs to the external controller and stays enabled.
void __real_otMdnsSetAutoEnableMode(otInstance *, bool);
void __wrap_otMdnsSetAutoEnableMode(otInstance *ot, bool enabled)
{
    if (enabled) lab_srp_external_enable(ot);
    if (enabled && ot && owner_ot == ot) reset_session();
    __real_otMdnsSetAutoEnableMode(ot, enabled);
}
#endif

// Never disable OpenThread mDNS re-entrantly from an OT TX callback or a
// read-only status call. Close our socket immediately and fence the session
// so a later SRP restart cannot silently resume stale advertisements.
static void fence_session(void)
{
    close_socket();
    stop_pending = true;
}

static bool reconcile(otInstance *ot)
{
    if (opening) {
        if (!listening || ot != owner_ot) return false;
        if (!owned || stop_pending || !otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) {
            if (otMdnsGetAutoEnableMode(ot)) reset_session();
            else close_socket();
            return false;
        }
        return true;
    }
    if (ot != owner_ot) return false;
    if (stop_pending) {
        if (!owned || !otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) reset_session();
        return false;
    }
    if (!owned || !listening || !otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) {
        // A controller can switch to automatic mode on the same interface
        // without a disable callback. Revoke our socket, not its core.
        reset_session();
    }
    return owned;
}

// Top-level active check under the OT lock (never from OT TX callbacks).
// Finishes tearing down any fenced or SRP-orphaned lab mDNS session.
static bool ensure_active(otInstance *ot)
{
    if (!ot || opening) return false;
    if (stop_pending && owned && ot == owner_ot) {
        lab_srp_mdns_finish_stop(ot);
        return false;
    }
    if (!reconcile(ot)) return false;
    if (!lab_srp_owned(ot)) {
        lab_srp_mdns_stop(ot);
        return false;
    }
    return true;
}

bool lab_srp_mdns_active(otInstance *ot)
{
    return ensure_active(ot);
}

bool lab_srp_mdns_bind(const struct lab_mdns_backend *b, uint32_t ifindex)
{
    if (listening || owned || opening || stop_pending) return false;
    if (b && (!b->open || !b->close || !b->send || !ifindex)) return false;
    backend = ifindex ? b : NULL;
    bound_ifindex = backend ? ifindex : 0;
    return true;
}

bool lab_srp_mdns_idle(otInstance *ot)
{
    return ot && !owned && !opening && !listening && !stop_pending &&
           !otMdnsIsEnabled(ot) && !otMdnsGetAutoEnableMode(ot);
}

static bool current_request(void)
{
    return listening && (!backend->current || backend->current());
}

bool lab_srp_mdns_start(otInstance *ot)
{
    if (!ot || opening) return false;
    lab_srp_mdns_finish_stop(ot);
    if (reconcile(ot)) {
        if (lab_srp_owned(ot)) return current_request();
        lab_srp_mdns_stop(ot);
        return false;
    }
    if (owned || listening || stop_pending) return false;
    if (!backend || !lab_srp_owned(ot)) return false;
    if (otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) {
        puts("mdns refused: already enabled and not owned by lab");
        return false;
    }
    // Set before the call. OpenThread opens the socket from inside it.
    owner_ot = ot;
    owned = true;
    opening = true;
    otError err = otMdnsSetEnabled(ot, true, bound_ifindex);
    opening = false;
    if (err != OT_ERROR_NONE || !current_request() || !owned || stop_pending || !otMdnsIsEnabled(ot) ||
        otMdnsGetAutoEnableMode(ot) || !lab_srp_owned(ot)) {
        // OpenThread stays marked enabled when the socket fails. Undo that
        // unless another controller switched mDNS to automatic mode.
        if (otMdnsIsEnabled(ot) && !otMdnsGetAutoEnableMode(ot) &&
            otMdnsSetEnabled(ot, false, bound_ifindex) != OT_ERROR_NONE)
            puts("mdns rollback failed");
        reset_session();
    }
    return owned;
}

void lab_srp_mdns_stop(otInstance *ot)
{
    if (!ot || opening) return;
    bool active = reconcile(ot);
    if (!active && !(stop_pending && owned && ot == owner_ot)) return;
    if (otMdnsSetEnabled(ot, false, bound_ifindex) != OT_ERROR_NONE) puts("mdns stop failed");
    reset_session();
}

void lab_srp_mdns_finish_stop(otInstance *ot)
{
    if (stop_pending && owned && ot == owner_ot) lab_srp_mdns_stop(ot);
}

struct lab_mdns_stats lab_srp_mdns_stats(void) { return stats; }

void lab_srp_mdns_status(otInstance *ot)
{
    if (!ot) return;
    bool mine = !opening && reconcile(ot);
    if (mine && !lab_srp_owned(ot)) {
        fence_session();
        mine = false;
    }
    printf("mdns enabled=%d owned=%d bound=%d listening=%d tx_multicast=%u tx_unicast=%u tx_dropped=%u "
           "rx=%u rx_dropped=%u open_failed=%u\n",
           otMdnsIsEnabled(ot), mine, backend != NULL, listening, (unsigned)stats.tx_multicast,
           (unsigned)stats.tx_unicast, (unsigned)stats.tx_dropped, (unsigned)stats.rx,
           (unsigned)stats.rx_dropped, (unsigned)stats.open_failed);
}

// Only a lab start may open the socket. This also rejects the upstream CLI
// and any other controller, whichever interface they name.
otError otPlatMdnsSetListeningEnabled(otInstance *ot, bool enable, uint32_t ifindex)
{
    if (!enable) {
        if (owner_ot && ot != owner_ot) return OT_ERROR_NONE;
        reset_session(); // a later enable by anyone else must not reuse the grant
        return OT_ERROR_NONE;
    }
    if (!ot) {
        stats.open_failed++;
        return OT_ERROR_FAILED;
    }
#ifdef LAB_SRP_INTERPOSE
    // A manual enable changes the native core even if we refuse its socket.
    if (!opening) lab_srp_external_enable(ot);
#endif
    if (listening) {
        if (ot == owner_ot && owned && !stop_pending && !otMdnsGetAutoEnableMode(ot) && lab_srp_owned(ot))
            return ifindex == bound_ifindex && current_request() ? OT_ERROR_NONE : OT_ERROR_FAILED;
        if (ot == owner_ot) {
            if (otMdnsGetAutoEnableMode(ot) || !owned) reset_session();
            else fence_session();
        }
        stats.open_failed++;
        return OT_ERROR_FAILED;
    }
    if (!opening || !owned || ot != owner_ot || !backend || ifindex != bound_ifindex ||
        otMdnsGetAutoEnableMode(ot) || !lab_srp_owned(ot) || !backend->open(ifindex)) {
        stats.open_failed++;
        return OT_ERROR_FAILED;
    }
    listening = true;
    return OT_ERROR_NONE;
}

// Consumes the message. Returns true when the backend accepted the datagram.
static bool transmit(otInstance *ot, otMessage *message, const uint8_t dst[16], uint16_t port, uint32_t ifindex)
{
    static uint8_t buf[LAB_MDNS_MAX_MESSAGE]; // off the OT task stack
    uint16_t len = otMessageGetLength(message);
    bool active = ot && reconcile(ot);
    if (active && !lab_srp_owned(ot)) {
        fence_session();
        active = false;
    }
    bool local = active && ifindex == bound_ifindex && len >= LAB_MDNS_MIN_MESSAGE;
    bool copied = local && len <= sizeof(buf) && otMessageRead(message, 0, buf, len) == len;
    // Even an oversized native probe advances OpenThread's conflict timer.
    // Inspect its header before freeing it so a dropped probe stops publication.
    bool probe = local && dst[0] == 0xff &&
                 (copied || otMessageRead(message, 0, buf, LAB_MDNS_MIN_MESSAGE) == LAB_MDNS_MIN_MESSAGE) &&
                 lab_mdns_probe(buf);
    otMessageFree(message);
    bool ok = copied && backend->send(dst, port, ifindex, buf, len);
    if (!ok) {
        stats.tx_dropped++;
        if (probe) fence_session();
    }
    return ok;
}

void otPlatMdnsSendMulticast(otInstance *ot, otMessage *message, uint32_t ifindex)
{
    if (!message) return;
    if (transmit(ot, message, group, LAB_MDNS_PORT, ifindex)) stats.tx_multicast++;
}

void otPlatMdnsSendUnicast(otInstance *ot, otMessage *message, const otPlatMdnsAddressInfo *to)
{
    if (!message) return;
    // Replies go only to on-link IPv6 peers. This also drops IPv4-mapped.
    if (!to || !to->mPort || !lab_mdns_link_local(to->mAddress.mFields.m8)) {
        otMessageFree(message);
        stats.tx_dropped++;
        return;
    }
    if (transmit(ot, message, to->mAddress.mFields.m8, to->mPort, to->mInfraIfIndex)) stats.tx_unicast++;
}

void lab_srp_mdns_rx(otInstance *ot, uint32_t ifindex, const uint8_t src[16], uint16_t port,
                     bool unicast, const uint8_t *data, size_t len)
{
    otMessage *message = NULL;
    if (ensure_active(ot) && ifindex == bound_ifindex && src && data && port && lab_mdns_link_local(src) &&
        len >= LAB_MDNS_MIN_MESSAGE && len <= LAB_MDNS_MAX_MESSAGE)
        message = otIp6NewMessage(ot, NULL);
    // Link and route epochs can advance outside the OT lock while the
    // message is allocated or copied. Recheck before handing it to OT.
    if (message && (otMessageAppend(message, data, (uint16_t)len) != OT_ERROR_NONE || !current_request())) {
        otMessageFree(message);
        message = NULL;
    }
    if (!message) {
        stats.rx_dropped++;
        return;
    }
    otPlatMdnsAddressInfo from = {.mPort = port, .mInfraIfIndex = ifindex};
    memcpy(from.mAddress.mFields.m8, src, 16);
    stats.rx++;
    otPlatMdnsHandleReceive(ot, message, unicast, &from); // takes ownership
}

void lab_srp_mdns_addresses(otInstance *ot, uint32_t ifindex, const uint8_t (*addrs)[16], size_t count)
{
    if (!ensure_active(ot) || ifindex != bound_ifindex || (!addrs && count)) return;
    otPlatMdnsHandleHostAddressRemoveAll(ot, ifindex);
    uint8_t seen[LAB_MDNS_MAX_ADDRESSES][16];
    size_t reported = 0;
    for (size_t i = 0; i < count && reported < LAB_MDNS_MAX_ADDRESSES; i++) {
        if (!lab_mdns_reportable(addrs[i])) continue;
        bool duplicate = false;
        for (size_t j = 0; j < reported; j++) {
            if (!memcmp(seen[j], addrs[i], 16)) {
                duplicate = true;
                break;
            }
        }
        if (duplicate) continue;
        memcpy(seen[reported], addrs[i], 16);
        otIp6Address a;
        memcpy(a.mFields.m8, addrs[i], 16);
        // Withdrawal is unconditional. A link or route change during
        // any callback invalidates the remaining address additions.
        if (!current_request()) return;
        otPlatMdnsHandleHostAddressEvent(ot, &a, true, ifindex);
        reported++;
    }
}
