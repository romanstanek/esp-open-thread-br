#include <stdint.h>
typedef int esp_err_t;
enum { ESP_OK, ESP_FAIL, ESP_ERR_OTA_ROLLBACK_FAILED };
typedef struct { char label[17]; uint32_t address; } esp_partition_t;
typedef enum {
    ESP_OTA_IMG_NEW, ESP_OTA_IMG_PENDING_VERIFY, ESP_OTA_IMG_VALID,
    ESP_OTA_IMG_INVALID, ESP_OTA_IMG_ABORTED, ESP_OTA_IMG_UNDEFINED = UINT32_MAX
} esp_ota_img_states_t;
const char *esp_err_to_name(esp_err_t err);
const esp_partition_t *esp_ota_get_boot_partition(void);
const esp_partition_t *esp_ota_get_running_partition(void);
uint8_t esp_ota_get_app_partition_count(void);
const esp_partition_t *esp_ota_get_next_update_partition(const esp_partition_t *start_from);
esp_err_t esp_ota_get_state_partition(const esp_partition_t *part, esp_ota_img_states_t *state);
bool esp_ota_check_rollback_is_possible(void);
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void);
esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void);
