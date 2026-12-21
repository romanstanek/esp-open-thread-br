#pragma once
#include <stddef.h>
#include <stdint.h>

enum link { OTHER, ETHERNET, THREAD };
extern const uint8_t ethernet_router[16];
extern const uint8_t thread_prefix[8];

// Volatile opt-in for the fixed manual lab only.
void lab_reverse_arm(unsigned session);
void lab_reverse_off(void);
int lab_reverse_enabled(void);

// Once, while forwarding and the automatic worker are both disabled.
void lab_begin_auto(void);
// Queued withdrawals survive role changes, never Ethernet disconnects.
unsigned lab_link_epoch(void);
void lab_link_down(void);
unsigned lab_generation(void);
unsigned lab_invalidate(void);
// A failed worker callback must not invalidate a newer routing session.
void lab_invalidate_if_current(unsigned session);
// Called only on the lwIP thread. NULL withdraws both automatic routes.
void lab_auto_routes(unsigned epoch, const uint8_t *lan, const uint8_t *mesh);
enum link lab_route(const void *dest);
// Inspect the fixed IPv6 header and the first eight ICMPv6 bytes.
// Returns the egress link or OTHER when transit is forbidden.
enum link echo_route(enum link ingress, const uint8_t header[48], size_t total);
