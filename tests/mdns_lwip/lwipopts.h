#pragma once
// Host options for tests/mdns_lwip.c: the pinned lwIP core with IPv6 UDP,
// MLD and netif loopback, polled from one thread.
#define NO_SYS 1
#define SYS_LIGHTWEIGHT_PROT 0
#define LWIP_TIMERS 0
#define LWIP_SOCKET 0
#define LWIP_NETCONN 0
#define LWIP_IPV4 0
#define LWIP_IPV6 1
#define LWIP_IPV6_NUM_ADDRESSES 12
#define LWIP_IPV6_AUTOCONFIG 0
#define LWIP_IPV6_MLD 1
#define LWIP_IPV6_REASS 0
#define LWIP_IPV6_FRAG 0
#define LWIP_ICMP6 1
#define LWIP_UDP 1
#define LWIP_TCP 0
#define LWIP_RAW 0
#define LWIP_DNS 0
#define LWIP_DHCP 0
#define LWIP_STATS 0
#define LWIP_NETIF_LOOPBACK 1
#define LWIP_LOOPBACK_MAX_PBUFS 8
#define MEMP_NUM_MLD6_GROUP 8
#define MEM_LIBC_MALLOC 1
#define MEM_ALIGNMENT 8
#define LWIP_ARP 0
#ifndef LWIP_ETHERNET
#define LWIP_ETHERNET 0
#endif
