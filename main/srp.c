#include "srp.h"

#include <stdio.h>

#include "openthread/srp_server.h"
#include "openthread/dnssd_server.h"
#ifdef LAB_SRP_MDNS
#include "srp_mdns.h"
#endif

#if !OPENTHREAD_CONFIG_DNSSD_SERVER_ENABLE || OPENTHREAD_CONFIG_DNSSD_SERVER_BIND_UNSPECIFIED_NETIF || \
    OPENTHREAD_CONFIG_DNS_UPSTREAM_QUERY_ENABLE
#error "Keep the DNS-SD server on Thread and upstream DNS disabled"
#endif
#if OPENTHREAD_CONFIG_DNSSD_DISCOVERY_PROXY_ENABLE && !defined(LAB_SRP_MDNS)
#error "Ethernet discovery requires the opt-in mDNS profile"
#endif

#if !defined(OPENTHREAD_CONFIG_SRP_SERVER_ENABLE) || !OPENTHREAD_CONFIG_SRP_SERVER_ENABLE
#error "srp.c requires OPENTHREAD_CONFIG_SRP_SERVER_ENABLE=1 (LAB_SRP=ON)"
#endif
#if !OPENTHREAD_CONFIG_BORDER_ROUTING_ENABLE
#error "Lab SRP needs the upstream routing manager auto-enable API"
#endif

// Set only after this module enabled a disabled server. Guarded by the OT lock.
static otInstance *owner;
static uint16_t owner_port;

#ifdef LAB_SRP_MDNS
// Only compared, never dereferenced. Every withdrawal starts a new watch.
static otInstance *follow_watch;

void lab_srp_watch_follow(otInstance *ot) { follow_watch = ot; }
bool lab_srp_follow_untouched(otInstance *ot) { return ot && follow_watch == ot; }
void lab_srp_external_enable(otInstance *ot)
{
    if (ot == follow_watch) follow_watch = NULL;
}
#endif

static void release_owner(void)
{
    owner = NULL;
    owner_port = 0;
}

static const char *state_name(otSrpServerState s)
{
    switch (s) {
    case OT_SRP_SERVER_STATE_DISABLED: return "disabled";
    case OT_SRP_SERVER_STATE_RUNNING: return "running";
    case OT_SRP_SERVER_STATE_STOPPED: return "stopped";
    default: return "unknown";
    }
}

// Address mode can only change while disabled. A different mode or
// automatic management means another controller has taken over.
static bool lab_mode(otInstance *ot)
{
    return !otSrpServerIsAutoEnableMode(ot) &&
           otSrpServerGetAddressMode(ot) == OT_SRP_SERVER_ADDRESS_MODE_UNICAST;
}

static bool reconcile(otInstance *ot)
{
    if (ot != owner) return false;
    otSrpServerState state = otSrpServerGetState(ot);
    if (!lab_mode(ot) || state == OT_SRP_SERVER_STATE_DISABLED) {
        release_owner();
    } else if (state == OT_SRP_SERVER_STATE_RUNNING) {
        // The pinned unicast server selects a port on Enable(), retaining
        // it across Network Data pauses. A changed port means we can no
        // longer attribute this enable to the lab. Zero reveals no port.
        uint16_t port = otSrpServerGetPort(ot);
        if (port && owner_port && port != owner_port) release_owner();
        else if (port) owner_port = port;
    }
    return owner != NULL;
}

#ifdef LAB_SRP_INTERPOSE
// GNU ld redirects public C API calls from the CLI and other components.
// Our own writes bypass the wrappers. Internal C++ changes still need the
// state, mode and port checks above. All callers hold the OpenThread lock.
void __real_otSrpServerSetEnabled(otInstance *, bool);
void __real_otSrpServerSetAutoEnableMode(otInstance *, bool);
#define set_enabled __real_otSrpServerSetEnabled

static void external_control(otInstance *ot, bool takeover)
{
    if (!ot || owner != ot) return;
    // A repeated manual enable and an already-off auto mode are no-ops.
    // Check before the write, while a previous disable is still visible.
    if (!takeover && reconcile(ot)) return;
#ifdef LAB_SRP_MDNS
    lab_srp_mdns_stop(ot);
#endif
    release_owner();
}

void __wrap_otSrpServerSetEnabled(otInstance *ot, bool enabled)
{
#ifdef LAB_SRP_MDNS
    if (enabled) lab_srp_external_enable(ot);
#endif
    external_control(ot, !enabled);
    __real_otSrpServerSetEnabled(ot, enabled);
}

void __wrap_otSrpServerSetAutoEnableMode(otInstance *ot, bool enabled)
{
#ifdef LAB_SRP_MDNS
    if (enabled) lab_srp_external_enable(ot);
#endif
    external_control(ot, enabled);
    __real_otSrpServerSetAutoEnableMode(ot, enabled);
}
#else
#define set_enabled otSrpServerSetEnabled
#endif

bool lab_srp_owned(otInstance *ot) { return ot && reconcile(ot); }

bool lab_srp_idle(otInstance *ot)
{
    return ot && !owner && lab_mode(ot) && otSrpServerGetState(ot) == OT_SRP_SERVER_STATE_DISABLED;
}

bool lab_srp_start(otInstance *ot)
{
    if (!ot) return false;
    if (reconcile(ot)) return true;
    if (owner) return false;
#ifdef LAB_SRP_MDNS
    // An external disable can precede the worker's next ownership check.
    // Close our orphaned publisher before a new server can mask the loss.
    lab_srp_mdns_stop(ot);
#endif
    if (!lab_mode(ot)) return false;
    otSrpServerState s = otSrpServerGetState(ot);
    if (s != OT_SRP_SERVER_STATE_DISABLED) {
        printf("srp refused: already %s and not owned by lab\n", state_name(s));
        return false;
    }
    set_enabled(ot, true);
    owner = ot;
    return reconcile(ot);
}

void lab_srp_stop(otInstance *ot)
{
    if (!ot) return;
#ifdef LAB_SRP_MDNS
    lab_srp_mdns_stop(ot); // Ethernet announcements never outlive the lab server
#endif
    if (!reconcile(ot)) return;
    set_enabled(ot, false);
    release_owner();
}

void lab_srp_status(otInstance *ot)
{
    if (!ot) return;
    otSrpServerState s = otSrpServerGetState(ot);
    bool mine = reconcile(ot);
    otSrpServerAddressMode mode = otSrpServerGetAddressMode(ot);
    unsigned hosts = 0, services = 0;
    for (const otSrpServerHost *h = otSrpServerGetNextHost(ot, NULL); h;
         h = otSrpServerGetNextHost(ot, h)) {
        if (otSrpServerHostIsDeleted(h)) continue;
        hosts++;
        for (const otSrpServerService *v = otSrpServerHostGetNextService(h, NULL); v;
             v = otSrpServerHostGetNextService(h, v)) {
            if (!otSrpServerServiceIsDeleted(v)) services++;
        }
    }
    printf("srp state=%s owned=%d port=%u mode=%s hosts=%u services=%u\n", state_name(s),
           mine, (unsigned)otSrpServerGetPort(ot),
           mode == OT_SRP_SERVER_ADDRESS_MODE_UNICAST ? "unicast" :
           mode == OT_SRP_SERVER_ADDRESS_MODE_ANYCAST ? "anycast" : "forced",
           hosts, services);
    const otDnssdCounters *dns = otDnssdGetCounters(ot);
    printf("dnssd_success=%u dnssd_srp=%u dnssd_name_error=%u dnssd_failure=%u\n",
           (unsigned)dns->mSuccessResponse, (unsigned)dns->mResolvedBySrp,
           (unsigned)dns->mNameErrorResponse, (unsigned)dns->mServerFailureResponse);
#ifdef LAB_SRP_MDNS
    lab_srp_mdns_status(ot);
#endif
}
