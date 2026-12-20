#pragma once
#include <stddef.h>
#include <stdint.h>

enum link { OTHER, ETHERNET, THREAD };
extern const uint8_t ethernet_router[16];
extern const uint8_t thread_prefix[8];

enum link lab_route(const void *dest);
// Inspect the fixed IPv6 header and the first eight ICMPv6 bytes.
// Returns the egress link or OTHER when transit is forbidden.
enum link echo_route(enum link ingress, const uint8_t header[48], size_t total);
