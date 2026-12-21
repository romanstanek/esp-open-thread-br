// Each invocation represents one boot. Exercise the production state machine
// with a controllable timer task and no real partition writes or resets.
#include <assert.h>
#include <setjmp.h>
#include <string.h>
#include "../main/trial.c"

static const esp_partition_t slot = {"ota_1"};
static const esp_app_desc_t desc = {.version = "fixture", .app_elf_sha256 = {[0 ... 31] = 0xaa}};
static esp_ota_img_states_t image = ESP_OTA_IMG_PENDING_VERIFY;
static bool available = true, unreadable, fail_create, fail_start, fail_confirm, lost;
static jmp_buf reboot;
static bool rollback_ok;
static int confirms, rejects, restarts;
static int64_t now;
static struct fake_timer { void (*fire)(void *); bool active; } clock_task;

const esp_app_desc_t *esp_app_get_description(void) { return &desc; }
const esp_partition_t *esp_ota_get_running_partition(void) { return &slot; }
const char *esp_err_to_name(esp_err_t err) { return "fixture"; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t *part, esp_ota_img_states_t *out)
{
    assert(part == &slot);
    if (unreadable) return ESP_FAIL;
    *out = image;
    return ESP_OK;
}
bool esp_ota_check_rollback_is_possible(void) { return available; }
void esp_restart(void) { restarts++; }
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void)
{
    confirms++;
    if (clock_task.fire) clock_task.fire(NULL); // already dispatched at stop
    if (fail_confirm) return ESP_FAIL;
    image = ESP_OTA_IMG_VALID;
    return ESP_OK;
}
esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void)
{
    rejects++;
    if (rollback_ok) {
        image = ESP_OTA_IMG_INVALID;
        longjmp(reboot, 1);
    }
    return lost ? ESP_ERR_OTA_ROLLBACK_FAILED : ESP_FAIL; // success never returns
}
int64_t esp_timer_get_time(void) { return now; }
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    if (fail_create) return ESP_FAIL;
    clock_task.fire = args->callback;
    *out = &clock_task;
    return ESP_OK;
}
esp_err_t esp_timer_start_once(esp_timer_handle_t t, uint64_t us)
{
    assert(us == 120000000);
    t->active = !fail_start;
    return fail_start ? ESP_FAIL : ESP_OK;
}
esp_err_t esp_timer_stop(esp_timer_handle_t t) { t->active = false; return ESP_OK; }
bool esp_timer_is_active(esp_timer_handle_t t) { return t->active; }

#define CASE(s) (!strcmp(argv[1], s))
int main(int argc, char **argv)
{
    assert(argc == 2);
    if (CASE("valid")) image = ESP_OTA_IMG_VALID;
    unreadable = CASE("unreadable");
    available = !CASE("alone") && !CASE("alone-ok");
    fail_create = CASE("create");
    fail_start = CASE("start");
    fail_confirm = CASE("write");
    lost = CASE("lost");
    rollback_ok = CASE("rollback");
    if (setjmp(reboot)) {
        assert(rollback_ok && rejects == 1 && !confirms && !clock_task.active);
        assert(image == ESP_OTA_IMG_INVALID);
        return 0;
    }
    trial_begin();
    trial_status();
    if (unreadable || image == ESP_OTA_IMG_VALID || !available) assert(!clock_task.fire);
    if (CASE("expired") || CASE("late")) {
        now = 120000000;
        if (CASE("expired")) clock_task.fire(NULL);
    }
    trial_finish(!rollback_ok && !CASE("bad") && !CASE("alone") && !lost);
    assert(!rollback_ok);
    trial_finish(false);
    if (clock_task.fire) clock_task.fire(NULL);
    trial_status();
    assert(confirms == (CASE("ok") || CASE("alone-ok") || fail_confirm));
    assert(rejects == (CASE("bad") || lost || fail_start || fail_create));
    assert(restarts == (CASE("expired") || CASE("late") || CASE("bad") ||
                        fail_start || fail_create || fail_confirm));
    assert(!confirms || fail_confirm || image == ESP_OTA_IMG_VALID);
}
