#pragma once
#include <inttypes.h>
#include <stdio.h>
#include "usb_rcp_transport.h"

// Called by the serial console even when the OpenThread owner is blocked.
// A reopened CDC channel alone says nothing about Spinel or attachment.
static inline void lab_usb_status(void)
{
    usb_rcp_stats_t s;
    usb_rcp_get_stats(&s);
    printf("usb ready=%d fault=%d halted=%d disconnects=%" PRIu32
           " errors=%" PRIu32 " overflows=%" PRIu32 " tx_failures=%" PRIu32
           " attempts=%" PRIu32 " reopens=%" PRIu32 " restore_requests=%" PRIu32 "\n",
           s.ready, s.fault, s.halted, s.disconnects, s.usb_errors, s.rx_overflows,
           s.tx_failures, s.recovery_attempts, s.recoveries, s.rcp_restorations);
#ifdef LAB_USB_RECOVERY
    printf("usb_recovery episodes=%" PRIu32 " restart_due_uptime_ms=%" PRIu64 "\n",
           s.recovery_episodes, s.restart_due_uptime_ms);
#endif
}

// Separate from the fixed lab usb transcript used for recovery evidence.
// The driver records elapsed time for both successful and failed writes.
static inline void lab_usb_timing(uint64_t boot_id)
{
    usb_rcp_stats_t s;
    usb_rcp_get_stats(&s);
    printf("usb_timing boot=%016" PRIx64 " tx_max_us=%" PRIu32
           " tx_failures=%" PRIu32 " tx_bytes=%" PRIu32 "\n",
           boot_id, s.tx_max_us, s.tx_failures, s.tx_bytes);
}
