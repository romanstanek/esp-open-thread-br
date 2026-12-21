#pragma once
#include <stdbool.h>
#include <string.h>
#include "nvs_flash.h"
#include "esp_console.h"

// On failure start a diagnostics-only console and keep routing offline.
bool lab_storage_ready(esp_console_repl_t *repl);

static inline esp_err_t lab_storage_init(const char **failed)
{
    *failed = "nvs";
    esp_err_t err = nvs_flash_init();
    if (err != ESP_OK) return err;
    *failed = "br_lab";
    return nvs_flash_init_partition(*failed);
}

static inline bool lab_storage_recoverable(esp_err_t err)
{
    return err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND;
}

static inline bool lab_reset_confirmed(const char *failed, int argc, char **argv)
{
    return argc == 3 && !strcmp(argv[1], failed) && !strcmp(argv[2], "ERASE");
}
