#pragma once
#define ESP_OK 0
#define ESP_ERR_TIMEOUT 0x107
#define ESP_ERR_NO_MEM 0x101
#define ESP_FAIL (-1)
typedef void *esp_eth_handle_t;
int esp_eth_start(esp_eth_handle_t driver);
int esp_eth_stop(esp_eth_handle_t driver);
