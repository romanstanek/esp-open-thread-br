#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <openthread/instance.h>

#ifdef __cplusplus
extern "C" {
#endif

void echo_queue_start(otInstance *instance);
// 0 accepted, 1 queue full, 2 enqueued but notification failed.
int echo_queue_push(const uint8_t *packet, bool fail_notify);
unsigned echo_queue_depth(void);
unsigned echo_queue_wakes(void);
void echo_queue_drain(void);
void echo_queue_force_wake(void);

#ifdef __cplusplus
}
#endif
