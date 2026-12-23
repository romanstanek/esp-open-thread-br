#define ESP_LOGI(tag, ...) printf(__VA_ARGS__), puts("")
#define ESP_LOGW ESP_LOGI
#define ESP_LOGE ESP_LOGI
