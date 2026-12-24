#pragma once
#include <stdbool.h>
#include "openthread/instance.h"

// Opt-in Thread-local SRP server for the manual isolated lab (LAB_SRP=ON).
// The caller holds the OT lock and has already checked eligibility.
// No advertising proxy, no service update handler: registrations stay local
// unless the separate LAB_SRP_MDNS binding (srp_mdns.h) is built and started.

// Enable the SRP server only if it is disabled and nobody else controls it.
// Returns true when this module owns a running/stopped server afterwards.
bool lab_srp_start(otInstance *ot);
// Disable the server only if this module enabled it. Never touches others'.
void lab_srp_stop(otInstance *ot);
// True while this module owns an enabled server. Drops stale ownership.
bool lab_srp_owned(otInstance *ot);
// Disabled and available for a new lab session under the OT lock.
bool lab_srp_idle(otInstance *ot);
#ifdef LAB_SRP_MDNS
// One pending follow grant, guarded by the OT lock. Idle state alone
// cannot distinguish a short external takeover from continuous inactivity.
void lab_srp_watch_follow(otInstance *ot);
bool lab_srp_follow_untouched(otInstance *ot);
void lab_srp_external_enable(otInstance *ot);
#endif
// Read-only: state, ownership and aggregate live host/service counts.
void lab_srp_status(otInstance *ot);
