#pragma once
#include <stdbool.h>
typedef struct netif esp_netif_t;
bool esp_netif_is_netif_up(esp_netif_t *netif);
