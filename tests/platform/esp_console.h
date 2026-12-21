#pragma once
#include <assert.h>
#define ESP_ERROR_CHECK(call) assert((call) == ESP_OK)
typedef int esp_console_repl_t;
typedef struct {
    const char *command, *help;
    int (*func)(int, char **);
} esp_console_cmd_t;
esp_err_t esp_console_cmd_register(const esp_console_cmd_t *cmd);
esp_err_t esp_console_start_repl(esp_console_repl_t *repl);
const char *esp_err_to_name(esp_err_t err);
