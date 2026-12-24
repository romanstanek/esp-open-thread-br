#pragma once

#include <stdint.h>

// One five-minute poll normally contains ten local receptions per direction.
// Index by the cumulative counter. Its unsigned wrap preserves the ring offset.
enum { LAB_ECHO_DEPTH = 16 };

struct lab_echo_history {
    uint16_t req[LAB_ECHO_DEPTH];
    uint16_t reply[LAB_ECHO_DEPTH];
    // OT millisecond ticks wrap independently of the ICMP sequence.
    uint32_t req_ms[LAB_ECHO_DEPTH];
    uint32_t reply_ms[LAB_ECHO_DEPTH];
};
