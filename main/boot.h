#pragma once
#include <stdbool.h>
#include "openthread/instance.h"

// A saved profile is opt-in. Only the boot task uses the loaded copy.
// An absent or mismatched profile is an intentional idle boot. A local
// failure must not be treated as successful startup by the OTA checkpoint.
enum boot_result { BOOT_IDLE, BOOT_JOINED, BOOT_FAILED };
enum boot_result boot_join(void);

// Local checkpoint only. Carrier and attachment can arrive after confirmation.
static inline bool boot_checkpoint(enum boot_result result, bool radio_ready, bool restore_created)
{
    return radio_ready && (result == BOOT_IDLE || (result == BOOT_JOINED && restore_created));
}

int boot_command(int argc, char **argv, bool automatic);
otError boot_apply(otInstance *ot); // OT lock, before the manager is armed
bool boot_matches(otInstance *ot); // OT lock
