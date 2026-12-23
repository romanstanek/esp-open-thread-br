#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <openthread/instance.h>

// Lock-free session check supplied by the forwarding policy. Zero denies TX.
unsigned lab_group_token(void);

// Single TCP/IP producer. Submit only a policy-approved, checksum-validated
// packet with the hop limit already decremented and link padding removed.
// The queue owns a copy on success. Both clocks use the same monotonic epoch.
bool lab_group_enqueue(unsigned token, const uint8_t *packet, size_t len, uint64_t now_ms);

// Single consumer, serialized by the OpenThread lock. Never calls lwIP.
void lab_group_drain(otInstance *ot, uint64_t now_ms);
unsigned lab_group_sent(void);
unsigned lab_group_dropped(void);
