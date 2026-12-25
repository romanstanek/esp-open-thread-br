#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// Called by the transmit and drain tasks. Only sequence, boot-relative time
// and the stage code are retained.
void lab_echo_queue_record(uint16_t seq, char stage);
void lab_echo_queue_print(void);

#ifdef __cplusplus
}
#endif
