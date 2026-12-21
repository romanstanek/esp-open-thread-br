idf_component_register(SRCS "main.c" "restore.c" "boot.c" "health.c" "storage.c" "forward.c" "policy.c" "infra.c" "nd.c"
    PRIV_REQUIRES esp_app_format esp_timer console openthread esp_netif esp_eth esp_event nvs_flash mbedtls lwip vfs)
