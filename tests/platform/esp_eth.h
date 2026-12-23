#pragma once
#define ESP_OK 0
typedef void *esp_eth_handle_t;
int esp_eth_start(esp_eth_handle_t driver);
int esp_eth_stop(esp_eth_handle_t driver);
