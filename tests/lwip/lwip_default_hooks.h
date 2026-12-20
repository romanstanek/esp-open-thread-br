#pragma once
#include "lwip/netif.h"
struct netif *lwip_hook_ip6_route(const ip6_addr_t *, const ip6_addr_t *);
int lwip_hook_ip6_input(struct pbuf *, struct netif *);
#define LWIP_HOOK_IP6_ROUTE lwip_hook_ip6_route
#define LWIP_HOOK_IP6_INPUT lwip_hook_ip6_input
