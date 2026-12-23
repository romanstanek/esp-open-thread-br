typedef struct {
    void (*callback)(void *);
    const char *name;
} esp_timer_create_args_t;
typedef struct fake_timer *esp_timer_handle_t;
int64_t esp_timer_get_time(void);
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out);
esp_err_t esp_timer_start_once_at(esp_timer_handle_t timer, uint64_t alarm_us);
esp_err_t esp_timer_stop(esp_timer_handle_t timer);
bool esp_timer_is_active(esp_timer_handle_t timer);
