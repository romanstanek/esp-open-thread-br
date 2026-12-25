#pragma once
#include "esp_netif.h"
#include "openthread/instance.h"

#include "eligibility.h"

#ifdef LAB_BTMF
bool lab_initial_ra_ready(otInstance *ot); // routing manager callback under the OpenThread lock
bool lab_initial_ra_unconfirmed(otInstance *ot);
void lab_initial_ra_reset(otInstance *ot);
void lab_initial_ra_defer(otInstance *ot, void (*retry)(otInstance *));
bool infra_btmf_on(otInstance *ot); // caller holds the OpenThread lock
#endif
#ifdef LAB_SRP_MDNS
bool infra_mdns_follow(otInstance *ot); // caller holds the OpenThread lock
void infra_mdns_follow_status(void);
bool infra_mdns_required(otInstance *ot); // caller holds the OpenThread lock
bool infra_mdns_on(otInstance *ot, bool required); // caller holds the OpenThread lock
void infra_mdns_off(otInstance *ot);
#endif
#ifdef LAB_SRP
bool infra_srp_on(otInstance *ot); // caller holds the OpenThread lock
#endif
bool infra_service_on(otInstance *ot, uint8_t proto, uint16_t port); // caller holds the OpenThread lock
bool infra_service_reports_on(otInstance *ot); // caller holds the OpenThread lock
bool infra_reverse_on(otInstance *ot); // caller holds the OpenThread lock
// A non-null callback starts the driver on first publication, outside the OT lock.
otError infra_start_manual(bool (*start_driver)(void));
void infra_disconnect(void);
void infra_thread_changed(otChangedFlags flags, void *context);

void infra_bind(esp_netif_t *eth);
void infra_router_interface(void *arg); // TCP/IP thread, Ethernet struct netif *
// Optional restore hook runs under the OT lock after identity checks and before arming.
// wait_for_role distinguishes a temporary demotion from other startup failures.
otError infra_start_with(bool (*start_ethernet)(void), otError (*restore)(otInstance *), bool *wait_for_role);
static inline otError infra_start(bool (*start_ethernet)(void))
{
    return infra_start_with(start_ethernet, NULL, NULL);
}
// Caller holds the OT lock. Check the exact bytes about to be fingerprinted.
bool infra_matches_session(otInstance *ot, const otOperationalDatasetTlvs *dataset);
// True for local completion only. Never implies host or peer convergence.
bool infra_stop(void);
void infra_status(void);
bool infra_rio_status(void);
