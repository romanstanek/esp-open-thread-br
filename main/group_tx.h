#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <openthread/instance.h>

// Lock-free session check supplied by the forwarding policy. Zero denies TX.
unsigned lab_group_token(void);

// OT lock only. Bind standby to a secondary with no retained registration.
unsigned lab_group_preflight(otInstance *ot, const uint8_t address[16]);

// Single TCP/IP producer. Submit only a policy-approved, checksum-validated
// packet with the hop limit already decremented and link padding removed.
// The queue owns a copy on success. Use the same monotonic clock as lab_group_now().
bool lab_group_enqueue(unsigned token, const uint8_t *packet, size_t len, uint64_t now_ms);

// Single consumer, serialized by the OpenThread lock. Never calls lwIP.
void lab_group_drain(otInstance *ot);
unsigned lab_group_sent(void);
unsigned lab_group_dropped(void);
