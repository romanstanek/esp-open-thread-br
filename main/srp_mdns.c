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
static bool listening; // socket open on bound_ifindex
static bool owned;     // this module enabled upstream mDNS
static struct lab_mdns_stats stats;

static const uint8_t group[16] = {0xff, 0x02, [15] = 0xfb};

static bool link_local(const uint8_t a[16]) { return a[0] == 0xfe && (a[1] & 0xc0) == 0x80; }

static bool reportable(const uint8_t a[16])
{
    static const uint8_t zero[15];
    if (a[0] == 0xff) return false;
    // Unspecified, loopback, IPv4-compatible and IPv4-mapped.
    if (!memcmp(a, zero, 10) && ((!a[10] && !a[11]) || (a[10] == 0xff && a[11] == 0xff))) return false;
    return true;
}

static bool reconcile(otInstance *ot)
{
    if (!listening || !otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) {
        // A controller can switch to automatic mode on the same interface
        // without a disable callback. Revoke our socket, not its core.
        if (listening) backend->close();
        listening = false;
        owned = false;
    }
    return owned;
}

bool lab_srp_mdns_bind(const struct lab_mdns_backend *b, uint32_t ifindex)
{
    if (listening || owned) return false;
    if (b && (!b->open || !b->close || !b->send || !ifindex)) return false;
    backend = ifindex ? b : NULL;
    bound_ifindex = backend ? ifindex : 0;
    return true;
}

bool lab_srp_mdns_start(otInstance *ot)
{
    if (!ot) return false;
    if (reconcile(ot)) {
        if (lab_srp_owned(ot)) return true;
        lab_srp_mdns_stop(ot);
        return false;
    }
    if (!backend || !lab_srp_owned(ot)) return false;
    if (otMdnsIsEnabled(ot) || otMdnsGetAutoEnableMode(ot)) {
        puts("mdns refused: already enabled and not owned by lab");
        return false;
    }
    // Set before the call. OpenThread opens the socket from inside it.
    owned = true;
    if (otMdnsSetEnabled(ot, true, bound_ifindex) != OT_ERROR_NONE || !listening) {
        // OpenThread stays marked enabled when the socket fails. Undo that.
        if (otMdnsIsEnabled(ot) && otMdnsSetEnabled(ot, false, bound_ifindex) != OT_ERROR_NONE)
            puts("mdns rollback failed");
        owned = false;
    }
    return owned;
}

void lab_srp_mdns_stop(otInstance *ot)
{
    if (!ot || !reconcile(ot)) return;
    if (otMdnsSetEnabled(ot, false, bound_ifindex) != OT_ERROR_NONE) puts("mdns stop failed");
    owned = false;
}

struct lab_mdns_stats lab_srp_mdns_stats(void) { return stats; }

void lab_srp_mdns_status(otInstance *ot)
{
    if (!ot) return;
    bool mine = reconcile(ot);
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
        if (listening) backend->close();
        listening = false;
        owned = false; // a later enable by anyone else must not reuse the grant
        return OT_ERROR_NONE;
    }
    if (listening) return ifindex == bound_ifindex ? OT_ERROR_NONE : OT_ERROR_FAILED;
    if (!owned || !backend || ifindex != bound_ifindex || !backend->open(ifindex)) {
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
    bool ok = ot && reconcile(ot) && lab_srp_owned(ot) && ifindex == bound_ifindex && len >= LAB_MDNS_MIN_MESSAGE && len <= sizeof(buf) &&
              otMessageRead(message, 0, buf, len) == len;
    otMessageFree(message);
    ok = ok && backend->send(dst, port, ifindex, buf, len);
    if (!ok) stats.tx_dropped++;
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
    if (!to || !to->mPort || !link_local(to->mAddress.mFields.m8)) {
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
    if (ot && reconcile(ot) && lab_srp_owned(ot) && ifindex == bound_ifindex && src && data && port && link_local(src) &&
        len >= LAB_MDNS_MIN_MESSAGE && len <= LAB_MDNS_MAX_MESSAGE)
        message = otIp6NewMessage(ot, NULL);
    if (message && otMessageAppend(message, data, (uint16_t)len) != OT_ERROR_NONE) {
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
    if (!ot || !reconcile(ot) || !lab_srp_owned(ot) || ifindex != bound_ifindex) return;
    otPlatMdnsHandleHostAddressRemoveAll(ot, ifindex);
    size_t reported = 0;
    for (size_t i = 0; addrs && i < count && reported < LAB_MDNS_MAX_ADDRESSES; i++) {
        if (!reportable(addrs[i])) continue;
        otIp6Address a;
        memcpy(a.mFields.m8, addrs[i], 16);
        otPlatMdnsHandleHostAddressEvent(ot, &a, true, ifindex);
        reported++;
    }
}
