#pragma once
#include "esp_netif.h"
#include "openthread/instance.h"

#define LAB_NAME "OpenBR-Lab"

void infra_bind(esp_netif_t *eth);
otError infra_start(void);
void infra_stop(void);
void infra_status(void);
