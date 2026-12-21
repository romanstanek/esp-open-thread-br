idf_component_register(SRCS "main.c" "storage.c" "forward.c" "policy.c" "infra.c" "nd.c"
    PRIV_REQUIRES esp_timer console openthread esp_netif esp_eth esp_event nvs_flash lwip vfs)
