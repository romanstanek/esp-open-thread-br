#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <openthread/instance.h>
struct netif;
// All entry points below require the OpenThread lock. Start schedules
// preflight. Only successful IPv6 bind and membership permit activation.
bool lab_btmf_start(otInstance *ot, struct netif *lan);
// Automatic routing pins its last checked Ethernet link-local address.
bool lab_btmf_start_auto(otInstance *ot, struct netif *lan, const uint8_t address[16]);
void lab_btmf_stop(otInstance *ot);
void lab_btmf_poll(otInstance *ot, bool ready);
// Keep polling at 100 ms until pending transport cleanup is complete.
bool lab_btmf_busy(void);
void lab_btmf_status(void);
void lab_btmf_revoke(void);
// Notify every backbone role edge, even when several changes coalesce.
void lab_btmf_role_changed(otInstance *ot);
// Also safe on the TCP/IP thread. Epoch of a subscribed, worker-owned
// primary with a current binding, zero otherwise.
unsigned lab_btmf_primary(void);
// Expected primary token for the current subscribed secondary, zero otherwise.
// A reservation is not permission to forward.
unsigned lab_btmf_standby(void);

// TCP/IP thread only. Record a lost binding before the next OT drain.
void lab_btmf_check_socket(void);
