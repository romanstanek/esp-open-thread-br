#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "openthread/instance.h"

// Ethernet mDNS socket binding for the SRP server, started from the console.
// Implements OpenThread's otPlatMdns* socket platform so that the upstream
// native mDNS module and SRP advertising proxy can announce Thread
// registrations on Ethernet. No vendor mDNS library is involved.
//
// This module owns policy, bounds, message copies and counters. The UDP
// socket itself is supplied by a backend that runs on the lwIP side.
// Nothing is transmitted or received until a backend is bound and the lab
// starts mDNS. IPv6 only: Thread hosts have no IPv4 address to advertise.
// Every function requires the OT lock.

enum {
    LAB_MDNS_PORT = 5353,
    LAB_MDNS_MIN_MESSAGE = 12,   // DNS header
    LAB_MDNS_MAX_MESSAGE = 1452, // Ethernet MTU - IPv6 - UDP, never fragmented
    LAB_MDNS_MAX_ADDRESSES = 8,
};

// Native mDNS probes are queries with proposed records in the authority
// section. Only call on multicast output with a complete DNS header.
static inline bool lab_mdns_probe(const uint8_t *data)
{
    return !(data[2] & 0x80) && (data[8] || data[9]);
}

// Pure address filters shared by the TCP/IP and OpenThread threads.
static inline bool lab_mdns_link_local(const uint8_t a[16]) { return a[0] == 0xfe && (a[1] & 0xc0) == 0x80; }

static inline bool lab_mdns_reportable(const uint8_t a[16])
{
    static const uint8_t zero[10] = {0};
    if (a[0] == 0xff) return false;
    // Unspecified, loopback, IPv4-compatible and IPv4-mapped.
    if (!memcmp(a, zero, 10) && ((!a[10] && !a[11]) || (a[10] == 0xff && a[11] == 0xff))) return false;
    return true;
}

struct lab_mdns_backend {
    // Bind UDP 5353 on the interface and join ff02::fb. Multicast loopback
    // must be on: OpenThread needs to see its own multicast messages.
    bool (*open)(uint32_t ifindex);
    void (*close)(void);
    // Send one datagram from port 5353 with hop limit 255. Must not block
    // on the OT lock. The buffer is only valid during the call.
    bool (*send)(const uint8_t dst[16], uint16_t port, uint32_t ifindex,
                 const uint8_t *data, uint16_t len);
    // Asynchronous backends may accept an open before the socket exists.
    // True while the original request is still viable. NULL for synchronous opens.
    bool (*current)(void);
};

struct lab_mdns_stats {
    uint32_t tx_multicast, tx_unicast, tx_dropped;
    uint32_t rx, rx_dropped, open_failed;
};

// Select the backend and the only interface it may serve. NULL or index 0
// disarms. Refused while listening or awaiting stop. Returns false when refused.
bool lab_srp_mdns_bind(const struct lab_mdns_backend *backend, uint32_t ifindex);

// Enable upstream mDNS on the bound interface. Requires a bound backend, a
// lab-owned SRP server and mDNS not already enabled by someone else.
bool lab_srp_mdns_start(otInstance *ot);
// OT ownership, including the old session during a direct OMR swap.
// A repeated start must separately check backend viability.
bool lab_srp_mdns_active(otInstance *ot);
// Disabled and available for a new lab session under the OT lock.
bool lab_srp_mdns_idle(otInstance *ot);
// Disable mDNS only if this module enabled it.
void lab_srp_mdns_stop(otInstance *ot);
// Finish a stop deferred by TX or status. Call from the worker under the OT lock.
void lab_srp_mdns_finish_stop(otInstance *ot);
// One-line summary. Fences a lost session without disabling the core inline.
void lab_srp_mdns_status(otInstance *ot);
struct lab_mdns_stats lab_srp_mdns_stats(void);

// Backend to OpenThread. Datagram received on UDP 5353 on ifindex. Dropped
// unless listening, sized within bounds and sent from an IPv6 link-local
// unicast source with a nonzero port.
void lab_srp_mdns_rx(otInstance *ot, uint32_t ifindex, const uint8_t src[16], uint16_t port,
                     bool unicast, const uint8_t *data, size_t len);
// Backend to OpenThread. Complete current address list of the interface.
// Call after open and on every change. Only distinct unicast IPv6 addresses
// are reported. Pass NULL with count 0 to withdraw all addresses.
void lab_srp_mdns_addresses(otInstance *ot, uint32_t ifindex, const uint8_t (*addrs)[16], size_t count);
