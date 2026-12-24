#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "openthread/instance.h"

// Native IPv6 lwIP UDP backend for the lab mDNS binding (srp_mdns.h).
// One UDP PCB on port 5353, bound to the Ethernet netif, joined to ff02::fb
// with hop limit 255 and multicast loopback. No vendor mDNS library.
//
// Closed by default: nothing is allocated, joined or bound until
// lab_srp_mdns_start opens the backend after lab_mdns_lwip_bind.
//
// Locking: the functions below run under the OT lock and never wait for
// lwIP. PCB work is posted to the TCP/IP thread with tcpip_try_callback.
// The TCP/IP thread never takes the OT lock: received datagrams and address
// lists cross through a bounded lock-free ring that the poll drains.

struct netif;

struct lab_mdns_lwip_stats {
    uint32_t opened, open_failed; // sockets created / refused on the TCP/IP thread
    uint32_t tx, tx_dropped;      // datagrams handed to lwIP / refused or failed
    uint32_t rx, rx_dropped;      // datagrams queued for OpenThread / refused
    uint32_t stale;               // queued events discarded after close or link loss
    uint32_t stops;               // mDNS stopped by the poll
};

// Select the Ethernet netif and its lwIP index as the only mDNS interface
// and register this backend with lab_srp_mdns_bind. NULL or index 0
// disarms. Refused while listening on a different binding. Opens nothing.
bool lab_mdns_lwip_bind(struct netif *lan, uint32_t index);
// Automatic discovery also pins the worker's sampled link-local address
// through asynchronous socket setup. The backend copies the address.
bool lab_mdns_lwip_bind_auto(struct netif *lan, uint32_t index, const uint8_t address[16]);

// TCP/IP thread only, before changing the installed prefixes. A requested
// open is insufficient. As on RX/TX, observed link or membership loss
// fences this socket even if the interface recovers before the next poll.
bool lab_mdns_lwip_can_follow(struct netif *lan);

// TCP/IP thread only. Latch a lost address or membership on the worker's
// existing routing samples before the OT side drains queued datagrams.
void lab_mdns_lwip_check_socket(void);

// Call every 100 ms. Delivers received datagrams and address changes to
// OpenThread, retries pending socket work and stops lab mDNS when the
// Ethernet link epoch changed, lwIP observed link or address loss,
// the socket could not be opened or the SRP
// server is no longer lab-owned. A stop is final until the next explicit
// lab_srp_mdns_start.
void lab_mdns_lwip_poll(otInstance *ot);

// Any thread.
struct lab_mdns_lwip_stats lab_mdns_lwip_stats(void);
// Under the OT lock. True only when this backend has no socket or
// unfinished setup/teardown. Other users of the port are independent.
bool lab_mdns_lwip_released(void);
// Read-only one-line summary under the OT lock. Prints no names or addresses.
void lab_mdns_lwip_status(void);
