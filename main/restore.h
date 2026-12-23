#pragma once
#include <stdbool.h>
#include <stdatomic.h>
#include "esp_eth.h"
#include "esp_netif.h"
#include "openthread/error.h"

// Only the worker may stop the driver once it owns STARTING. The console
// can request cancellation until the worker claims APPLYING under the OT lock.
enum mode { IDLE, MANUAL, AUTO, WAITING, STARTING, CANCEL_PENDING, APPLYING, STOPPING, STOP_FAILED };
void restore_bind(esp_eth_handle_t driver, esp_netif_t *ethernet);
// Called on ETHERNET_EVENT_STOP after the default netif glue.
void restore_driver_stopped(esp_eth_handle_t handle);
// Manual routing may wait for a late cable, but requires a running driver.
otError start_manual_routing(atomic_int *mode);
// A console "lab auto" attempt from IDLE owns its Ethernet startup.
// An AUTO retry keeps the existing driver's lifetime, even on failure.
otError start_auto_routing(atomic_int *mode);
bool cancel_restore(atomic_int *mode);
void restore_routing(void *arg);
void restore_status(void);
