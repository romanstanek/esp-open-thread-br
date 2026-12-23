#pragma once
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

// Construct fixtures independently of the production checksum routine.
static uint16_t compute_ip6_checksum(const uint8_t src[16], const uint8_t dst[16],
                                     uint8_t next_header, const uint8_t *payload,
                                     size_t payload_len)
{
    uint32_t sum = 0;
    for (size_t i = 0; i < 16u; i += 2u) {
        sum += ((uint32_t)src[i] << 8) | src[i + 1u];
        sum += ((uint32_t)dst[i] << 8) | dst[i + 1u];
    }
    uint32_t ulen = (uint32_t)payload_len;
    sum += (ulen >> 16) & 0xffffu;
    sum += ulen & 0xffffu;
    sum += (uint32_t)next_header;
    size_t i = 0;
    for (; i + 1u < payload_len; i += 2u) {
        sum += ((uint32_t)payload[i] << 8) | payload[i + 1u];
    }
    if (i < payload_len) {
        sum += (uint32_t)payload[i] << 8;
    }
    while (sum >> 16) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return (uint16_t)(~sum & 0xffffu);
}

static void set_udp_checksum(uint8_t *pkt, size_t payload_len)
{
    assert(payload_len >= 8u);
    pkt[46] = 0;
    pkt[47] = 0;
    uint16_t ck = compute_ip6_checksum(pkt + 8, pkt + 24, 17u, pkt + 40, payload_len);
    if (ck == 0u) ck = 0xffffu; // RFC 8200 Section 8.1
    pkt[46] = (uint8_t)(ck >> 8);
    pkt[47] = (uint8_t)(ck & 0xffu);
}
