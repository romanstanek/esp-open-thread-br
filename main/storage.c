#include <stdio.h>
#include "esp_system.h"
#include "storage.h"

// A failed partition stays offline until an operator explicitly resets it.
static const char *failed_partition;
static esp_err_t storage_error;

static int storage_status(int argc, char **argv)
{
    printf("NVS %s failed (%s, 0x%x). Routing offline. Check storage or restore a backup.\n",
           failed_partition, esp_err_to_name(storage_error), (unsigned)storage_error);
    if (lab_storage_recoverable(storage_error)) {
        printf("WARNING: reset-storage %s ERASE permanently deletes %s.\n", failed_partition,
               !strcmp(failed_partition, "br_lab") ? "the Thread dataset" : "default NVS data");
    }
    return 0;
}

static int reset_storage(int argc, char **argv)
{
    if (!lab_reset_confirmed(failed_partition, argc, argv)) {
        storage_status(0, NULL);
        return 1;
    }
    esp_err_t err = nvs_flash_erase_partition(failed_partition);
    if (err != ESP_OK) {
        printf("Erase failed (%s)\n", esp_err_to_name(err));
        return 1;
    }
    esp_restart();
    return 0;
}

bool lab_storage_ready(esp_console_repl_t *repl)
{
    storage_error = lab_storage_init(&failed_partition);
    if (storage_error != ESP_OK) {
        const esp_console_cmd_t status = {
            .command = "storage-status", .help = "Show NVS startup failure", .func = storage_status
        };
        ESP_ERROR_CHECK(esp_console_cmd_register(&status));
        if (lab_storage_recoverable(storage_error)) {
            const esp_console_cmd_t reset = {
                .command = "reset-storage", .help = "Erase failed NVS partition and restart", .func = reset_storage
            };
            ESP_ERROR_CHECK(esp_console_cmd_register(&reset));
        }
        storage_status(0, NULL);
        ESP_ERROR_CHECK(esp_console_start_repl(repl));
        return false;
    }
    return true;
}
