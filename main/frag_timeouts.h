#pragma once

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// The caller supplies the first 48 reassembled bytes of a 1280-byte datagram.
// The header is borrowed only during this call. No addresses are retained.
void lab_frag_timeout_record(const uint8_t *header, uint16_t tag, uint16_t offset);
void lab_frag_timeout_print(void);

#ifdef __cplusplus
}
#endif
