#pragma once
#include <stdbool.h>
#include <openthread/instance.h>
struct netif;
// All entry points below require the OpenThread lock. Start schedules
// preflight. Only successful IPv6 bind and membership permit activation.
bool lab_btmf_start(otInstance *ot, struct netif *lan);
void lab_btmf_stop(otInstance *ot);
void lab_btmf_poll(otInstance *ot, bool ready);
void lab_btmf_status(void);
// Epoch of a subscribed, worker-owned primary, zero otherwise.
unsigned lab_btmf_primary(void);
void lab_btmf_revoke(void);
