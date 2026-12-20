#pragma once
#include "esp_netif.h"
#include "openthread/instance.h"

#include "eligibility.h"

otError infra_publish(otInstance *ot); // caller holds the OpenThread lock
bool infra_manual_active(void);
void infra_disconnect(void);
void infra_thread_changed(otChangedFlags flags, void *context);

void infra_bind(esp_netif_t *eth);
otError infra_start(bool (*start_ethernet)(void));
void infra_stop(void);
void infra_status(void);
