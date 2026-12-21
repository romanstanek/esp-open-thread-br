#pragma once
#include <stdbool.h>
#include <stdatomic.h>
#include "esp_eth.h"
#include "esp_netif.h"

// WAITING can be claimed by the console or the boot task. STARTING owns
// the driver exclusively through activation or cleanup.
enum mode { IDLE, MANUAL, AUTO, WAITING, STARTING, STOP_FAILED };
void restore_bind(esp_eth_handle_t driver, esp_netif_t *ethernet);
bool start_ethernet(void);
bool cancel_restore(atomic_int *mode);
void restore_routing(void *arg);
