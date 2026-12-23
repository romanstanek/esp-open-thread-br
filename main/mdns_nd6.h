#pragma once
#include "lwip/netif.h"

// TCP/IP thread only. ERR_INPROGRESS leaves the datagram with the caller.
err_t lab_mdns_resolve(struct netif *lan, const ip6_addr_t *dst);
