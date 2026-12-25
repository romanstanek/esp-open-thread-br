#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void weight_wire_start(void);
void weight_wire_init(const uint8_t host[16], const uint8_t peer[16]);
void weight_wire_routes(const uint8_t omr[16]);
void weight_wire_target(const uint8_t address[16]);
void weight_wire_hold(uint32_t now, uint32_t window_ms);
unsigned weight_wire_ping(uint16_t id, uint32_t now);
unsigned weight_wire_release(uint32_t now);
const uint8_t *weight_wire_packet(unsigned index);
unsigned weight_wire_length_for(unsigned id);
void weight_wire_repeat(unsigned id, unsigned parent);
void weight_wire_reply(const uint8_t *packet);
void weight_wire_verify(unsigned queued, unsigned expired, unsigned cancelled, unsigned waited);
void weight_wire_check_expiry(unsigned enqueued, unsigned expired, unsigned max_wait_ms);
void weight_wire_check(unsigned enqueued, unsigned max_wait_ms);
void weight_wire_finish(void);
#ifdef __cplusplus
}
#endif
