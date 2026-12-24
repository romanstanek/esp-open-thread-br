#pragma once
#include <stdbool.h>
#include <string.h>
#include "lwip/netif.h"

// Direct ICMPv6 ND only, bounded by the Ethernet IPv6 MTU.
struct nd_message {
    ip6_addr_t address; // RX source or TX destination
    uint16_t length;
    uint8_t rio64; // TX only, multicast RA lifetime classes
    uint8_t route_guard; // TX only, route readiness required at dispatch
    // Keep both addresses for RX without growing the queued TX allocation.
    union {
        uint8_t rx_destination[16];
        struct {
            unsigned link_epoch, session;
            unsigned withdrawal; // explicit stop token, zero for ordinary TX
            unsigned route_epoch;
#ifdef LAB_BTMF
            unsigned initial_ra; // manager generation awaiting local output
#endif
        };
    };
    uint8_t data[];
};

struct nd_message *nd_receive(struct netif *lan, struct pbuf *packet);
err_t nd_send(struct netif *lan, const struct nd_message *msg);
// True if the caller must consume a DAD probe for the active router.
bool nd_router_dad(struct netif *lan, struct pbuf *packet, const uint8_t header[48]);

// Only the TCP/IP thread may update or withdraw an on-link address.
struct nd_address {
    int owned; // -1 if borrowing an existing address or inactive
    ip6_addr_t assigned;
    bool duplicated; // latest DAD result, including a borrowed address
    bool tentative; // DAD in progress on an address we installed
    unsigned link_epoch; // last automatic address reconciliation
};
bool nd_static_address(struct netif *lan, struct nd_address *state, const ip6_addr_t *desired);
bool nd_onlink(struct netif *lan, struct nd_address *state, const uint8_t *prefix);

// Retain the Ethernet address across OMR churn, but close transit immediately.
static inline bool nd_routes_ready(struct netif *lan, struct nd_address *state,
                                   const uint8_t *link, const uint8_t *mesh, unsigned link_epoch)
{
    // A failed TCP/IP callback may have skipped the down sample. A
    // preferred address we installed on the old link must pass DAD again.
    if (link_epoch != state->link_epoch) {
        if (state->owned >= 0) nd_onlink(lan, state, NULL);
        state->link_epoch = link_epoch;
    }
    return nd_onlink(lan, state, link) && mesh && memcmp(link, mesh, 8) != 0;
}
