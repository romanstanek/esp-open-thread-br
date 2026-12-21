#pragma once
#include <stdbool.h>

// Stage 2 OTA trial (docs/ota-rollback.md). Active only in builds with
// CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP and only while the running
// image is ESP_OTA_IMG_PENDING_VERIFY; otherwise these only log or print.

// Call once in app_main before storage initialization. Logs slot and version
// and, for a pending image with a fallback slot, arms the restart deadline.
void trial_begin(void);

// Call once with true after the REPL started, or with false on a definite
// failure. true marks the image valid. false rolls back and reboots when a
// fallback exists; without one it only logs and keeps running. Never erases.
void trial_finish(bool healthy);

// Console report: one key=value line.
void trial_status(void);
