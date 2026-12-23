#pragma once
#include <stdbool.h>

// Stage 2 OTA trial (docs/ota-rollback.md). Active only in builds with
// CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP. A pending image needs a
// checkpoint. A selected NEW image failed to acquire its pending marker
// and is rejected if the previous image still verifies.

// Call once in app_main before storage initialization. Logs slot and version
// and, for a pending image with a fallback slot, arms the restart deadline.
void trial_begin(void);

// After REPL startup, test the live radio while the deadline is still armed.
void trial_checkpoint(bool healthy);

// Earlier startup failures call trial_finish(false) directly.
// true marks the image valid. false rolls back and reboots when a
// fallback exists; without one it only logs and keeps running. Never erases.
void trial_finish(bool healthy);

// Console report: one key=value line.
void trial_status(void);

// Cached permission only. The radio owner may be holding the OT lock.
bool trial_uart_restart_allowed(void);
void trial_uart_fault(void);

#if defined(LAB_USB_RECOVERY) && defined(LAB_OTA)
// Only a selected image read back as VALID may use the USB restart supervisor.
bool trial_usb_restart_allowed(void);
// An interrupted Spinel session cannot qualify a pending image.
bool lab_usb_trial_ready(void);
#endif
