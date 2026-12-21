#pragma once
#include <stdbool.h>
#include "openthread/instance.h"

// A saved profile is opt-in. Only the boot task uses the loaded copy.
bool boot_join(void);
int boot_command(int argc, char **argv, bool automatic);
otError boot_apply(otInstance *ot); // OT lock, before the manager is armed
bool boot_matches(otInstance *ot); // OT lock
