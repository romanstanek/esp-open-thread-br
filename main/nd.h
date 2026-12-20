#pragma once
#include <stdbool.h>
#include "lwip/netif.h"

// Direct ICMPv6 ND only, bounded by the Ethernet IPv6 MTU.
struct nd_message {
    ip6_addr_t address; // RX source or TX destination
    uint16_t length;
    uint8_t data[];
};

struct nd_message *nd_receive(struct netif *lan, struct pbuf *packet);
err_t nd_send(struct netif *lan, const struct nd_message *msg);

// Only the TCP/IP thread may update or withdraw an on-link address.
struct nd_address {
    int owned; // -1 if borrowing an existing address or inactive
    ip6_addr_t assigned;
};
bool nd_onlink(struct netif *lan, struct nd_address *state, const uint8_t *prefix);
