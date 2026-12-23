#pragma once
#include <stdbool.h>
#include <stdint.h>

// SDK-only host CI has no managed USB component. Model the fields read by
// health.c here. Local P4 builds also test against the pinned header.
typedef struct {
    bool ready, fault, halted;
    uint32_t rx_overflows, usb_errors, disconnects;
    uint32_t tx_failures, recoveries, recovery_attempts, rcp_restorations;
} usb_rcp_stats_t;

void usb_rcp_get_stats(usb_rcp_stats_t *out);
