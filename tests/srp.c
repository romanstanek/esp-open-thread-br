// Link the real lab adapter against the pinned headers and a deterministic
// server. The separate upstream simulation exercises registration and leases.
#include <assert.h>
#include <stddef.h>
#include <openthread/srp_server.h>
#include "srp.h"
#include <openthread/dnssd_server.h>

const otDnssdCounters *otDnssdGetCounters(otInstance *ot)
{
    assert(ot);
    static const otDnssdCounters counters = {
        .mSuccessResponse = 15, .mResolvedBySrp = 12, .mNameErrorResponse = 2, .mServerFailureResponse = 1
    };
    return &counters;
}

struct otSrpServerHost { bool deleted; };
struct otSrpServerService { bool deleted; };
static const otSrpServerHost hosts[] = {{false}, {true}, {false}};
static const otSrpServerService services[] = {{true}, {false}};
static otSrpServerState state;
static uint16_t port = 53535;
static bool automatic;
static otSrpServerAddressMode mode = OT_SRP_SERVER_ADDRESS_MODE_UNICAST;
static unsigned writes;

void test_srp_set_state(otSrpServerState s) { state = s; }
void test_srp_set_port(uint16_t value) { port = value; }
otSrpServerState otSrpServerGetState(otInstance *ot) { return state; }
bool otSrpServerIsAutoEnableMode(otInstance *ot) { return automatic; }
#ifdef LAB_SRP_INTERPOSE
// Host linkers need not support GNU --wrap. Export the real entry points
// directly and let the tests invoke the firmware wrappers as the CLI would.
void __real_otSrpServerSetAutoEnableMode(otInstance *ot, bool enable) { automatic = enable; }
void __real_otSrpServerSetEnabled(otInstance *ot, bool enable)
#else
void otSrpServerSetEnabled(otInstance *ot, bool enable)
#endif
{
    assert(!automatic);
    writes++;
    if (enable && state != OT_SRP_SERVER_STATE_DISABLED) return;
    state = enable ? OT_SRP_SERVER_STATE_STOPPED : OT_SRP_SERVER_STATE_DISABLED;
}
uint16_t otSrpServerGetPort(otInstance *ot)
{
    return state == OT_SRP_SERVER_STATE_RUNNING ? port : 0;
}
otSrpServerAddressMode otSrpServerGetAddressMode(otInstance *ot)
{
    return mode;
}
const otSrpServerHost *otSrpServerGetNextHost(otInstance *ot, const otSrpServerHost *host)
{
    if (!host) return hosts;
    return host == &hosts[2] ? NULL : host + 1;
}
bool otSrpServerHostIsDeleted(const otSrpServerHost *host) { return host->deleted; }
const otSrpServerService *otSrpServerHostGetNextService(const otSrpServerHost *host,
                                                        const otSrpServerService *service)
{
    assert(!host->deleted);
    if (!service) return services;
    return service == &services[1] ? NULL : service + 1;
}
bool otSrpServerServiceIsDeleted(const otSrpServerService *service) { return service->deleted; }

void test_srp(otInstance *ot)
{
    assert(!lab_srp_start(NULL));
    automatic = true;
    assert(!lab_srp_start(ot));
    automatic = false;
    mode = OT_SRP_SERVER_ADDRESS_MODE_UNICAST_FORCE_ADD;
    assert(!lab_srp_start(ot));
    mode = OT_SRP_SERVER_ADDRESS_MODE_UNICAST;
    state = OT_SRP_SERVER_STATE_RUNNING;
    assert(!lab_srp_start(ot));
    lab_srp_stop(ot);
    assert(!writes);
    state = OT_SRP_SERVER_STATE_DISABLED;
    assert(lab_srp_start(ot) && lab_srp_start(ot));
    assert(writes == 1 && state == OT_SRP_SERVER_STATE_STOPPED);
    state = OT_SRP_SERVER_STATE_RUNNING;
    // Both instances report the same state. A second instance must
    // neither inherit nor revoke this instance's discovery session.
    otInstance *other = (otInstance *)&other;
    assert(!lab_srp_owned(other) && !lab_srp_start(other));
    lab_srp_stop(other);
    assert(lab_srp_owned(ot) && state == OT_SRP_SERVER_STATE_RUNNING);
    lab_srp_status(ot);
    assert(writes == 1);
    automatic = true;
    lab_srp_stop(ot);
    assert(writes == 1 && state == OT_SRP_SERVER_STATE_RUNNING);
    automatic = false;
    state = OT_SRP_SERVER_STATE_DISABLED;
    assert(lab_srp_start(ot));
    lab_srp_stop(ot);
    lab_srp_stop(ot);
    assert(writes == 3 && state == OT_SRP_SERVER_STATE_DISABLED);
    assert(lab_srp_start(ot));
    // External disable, change of mode and restart between observations.
    mode = OT_SRP_SERVER_ADDRESS_MODE_ANYCAST;
    state = OT_SRP_SERVER_STATE_RUNNING;
    lab_srp_stop(ot);
    assert(writes == 4 && state == OT_SRP_SERVER_STATE_RUNNING);
    mode = OT_SRP_SERVER_ADDRESS_MODE_UNICAST;
    state = OT_SRP_SERVER_STATE_DISABLED;

    // The Network Data publisher can pause the server without a new
    // enable. Its temporary zero port must not erase the previous one.
    assert(lab_srp_start(ot));
    state = OT_SRP_SERVER_STATE_RUNNING;
    port = 53554;
    assert(lab_srp_owned(ot));
    state = OT_SRP_SERVER_STATE_STOPPED;
    assert(lab_srp_owned(ot) && lab_srp_start(ot));
    state = OT_SRP_SERVER_STATE_RUNNING;
    assert(lab_srp_owned(ot));
    port = 0; // An unavailable port alone cannot prove a replacement.
    assert(lab_srp_owned(ot));
    state = OT_SRP_SERVER_STATE_STOPPED;
    assert(lab_srp_owned(ot));
    // Another controller disabled and re-enabled the unicast server.
    // The port wrapped. Link-loss cleanup must leave its server running.
    state = OT_SRP_SERVER_STATE_RUNNING;
    port = 53535;
    lab_srp_stop(ot);
    assert(writes == 5 && state == OT_SRP_SERVER_STATE_RUNNING);
    assert(!lab_srp_owned(ot) && !lab_srp_start(ot));
    state = OT_SRP_SERVER_STATE_DISABLED;
    assert(lab_srp_start(ot));
    state = OT_SRP_SERVER_STATE_RUNNING;
    assert(lab_srp_owned(ot));
    lab_srp_stop(ot);
    assert(writes == 7 && state == OT_SRP_SERVER_STATE_DISABLED);
}
