#pragma once
#include <stdbool.h>
#include <openthread/instance.h>
struct netif;
// All entry points below require the OpenThread lock. Start schedules
// preflight. Only successful IPv6 bind and membership permit activation.
bool lab_btmf_start(otInstance *ot, struct netif *lan);
void lab_btmf_stop(otInstance *ot);
void lab_btmf_poll(otInstance *ot, bool ready);
// Keep polling at 100 ms until pending transport cleanup is complete.
bool lab_btmf_busy(void);
void lab_btmf_status(void);
// Also safe on the TCP/IP thread. Epoch of a subscribed, worker-owned
// primary with a current binding, zero otherwise.
unsigned lab_btmf_primary(void);
void lab_btmf_revoke(void);
