// Each invocation represents one boot. Exercise the production state machine
// with a controllable timer task and no real partition writes or resets.
#include <assert.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <setjmp.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#include "../main/spinel_metrics.h"
#include "../main/trial.c"

static const esp_partition_t slot = {"ota_1", 0x220000};
static const esp_partition_t other = {"ota_0", 0x20000};
static const esp_partition_t *alternate_part = &other;
static esp_ota_img_states_t alternate_state = ESP_OTA_IMG_VALID;
static bool alternate_unreadable;
static const esp_partition_t *running_part = &slot;
static const esp_partition_t *boot_part = &slot;
static const esp_app_desc_t desc = {.version = "fixture", .app_elf_sha256 = {[0 ... 31] = 0xaa}};
static const esp_app_desc_t *running_desc = &desc;
static esp_ota_img_states_t image = ESP_OTA_IMG_PENDING_VERIFY;
static bool available = true, unreadable, fail_create, null_create, fail_start, fail_confirm, lost;
static int64_t jump_on_start_us;
static bool fire_on_stop, expire_before_start_returns;
#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static bool uart_failure_at_stop;
#endif
static bool flash_stalled;
static atomic_bool armed;
static jmp_buf reboot_env;
static bool rollback_ok, lose_during_reject;
static int confirms, rejects, restarts, creates, starts, stops, state_reads;
static int64_t now = 500000;
static struct fake_timer { void (*fire)(void *); bool active; } clock_task;

enum probe_mode { LIVE, BUSY_LOCK, NO_INSTANCE, NO_REPLY, EXPIRE_IN_GET, LATE_LOCK,
                  GET_TIMEOUT, GET_RESET, GET_RESTORE, GET_PARSE };
static enum probe_mode probe;
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static usb_rcp_link_state_t link_state = {.ready = true};
static bool unplug_in_get, unplug_at_stop, unplug_at_slot_read;
static bool expire_in_snapshot;
usb_rcp_link_state_t usb_rcp_get_link_state(void)
{
    if (expire_in_snapshot && atomic_load(&state) == BUSY) {
        // Preemption during the final CDC snapshot, after stopping the timer.
        assert(stops == 1 && !clock_task.active && now == start_us + TRIAL_DEADLINE_US - 1);
        now++;
        expire_in_snapshot = false;
    }
    return link_state;
}
#endif
#ifdef LAB_USB_RECOVERY
static bool quarantine, quarantine_in_get, quarantine_at_stop;
static bool caught_after_get;
static bool fail_readback, change_boot_at_confirm, fail_second_read;

bool lab_usb_trial_ready(void)
{
    if (quarantine_in_get && quarantine && atomic_load(&state) == PENDING) caught_after_get = true;
    return !quarantine; // Keep the raw CDC link and the recovery latch independent.
}
#endif
static bool locked;
static int locks, queries, snapshots;
// Existing faults from before this checkpoint need not change during it.
static struct lab_spinel_metrics metrics = {1, 2, 3, UINT32_MAX};
void lab_spinel_metrics(struct lab_spinel_metrics *out)
{
    assert(locked);
    snapshots++;
    *out = metrics;
}
static otInstance *const radio = (otInstance *)&clock_task;

bool esp_openthread_lock_acquire(unsigned timeout)
{
    assert(!locked && timeout == 2000 && clock_task.active);
    locks++;
    if (probe == LATE_LOCK) now = start_us + TRIAL_DEADLINE_US;
    return locked = probe != BUSY_LOCK;
}
void esp_openthread_lock_release(void) { assert(locked); locked = false; }
otInstance *esp_openthread_get_instance(void)
{
    assert(locked);
    return probe == NO_INSTANCE ? NULL : radio;
}
otError otPlatRadioGetTransmitPower(otInstance *instance, int8_t *power)
{
    assert(locked && instance == radio && clock_task.active && atomic_load(&state) == PENDING);
    queries++;
    if (probe == GET_TIMEOUT) metrics.timeout++;
    if (probe == GET_RESET) metrics.reset++;
    if (probe == GET_RESTORE) metrics.restore++;
    if (probe == GET_PARSE) metrics.parse++; // wrap is a change too
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
    if (quarantine_in_get) quarantine = true;
#endif
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    if (unplug_in_get) link_state.fault = true;
#endif
    if (probe == EXPIRE_IN_GET) {
        now = start_us + TRIAL_DEADLINE_US;
        clock_task.active = false;
        clock_task.fire(NULL);
    }
    *power = -7;
    return probe == NO_REPLY ? OT_ERROR_FAILED : OT_ERROR_NONE;
}

static const char expected_elf[] =
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

static void assert_status_full(const char *slot_name, const char *version, const char *ota_state,
                               const char *trial_name, int fb, long long deadline_s,
                               const char *elf, bool echo);

const esp_app_desc_t *esp_app_get_description(void) { return running_desc; }
const esp_partition_t *esp_ota_get_boot_partition(void) { return boot_part; }
const esp_partition_t *esp_ota_get_running_partition(void) { return running_part; }
uint8_t esp_ota_get_app_partition_count(void) { return 2; }
const esp_partition_t *esp_ota_get_next_update_partition(const esp_partition_t *start_from)
{
    assert(start_from && start_from == running_part);
    return alternate_part;
}
const char *esp_err_to_name(esp_err_t err) { return "fixture"; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t *part, esp_ota_img_states_t *out)
{
    assert(!flash_stalled);
    if (part == &other) {
        if (alternate_unreadable) return ESP_FAIL;
        *out = alternate_state;
        return ESP_OK;
    }
    state_reads++;
    assert(part != NULL && part == running_part);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    if (unplug_at_slot_read && atomic_load(&state) == PENDING) link_state.fault = true;
#endif
#ifdef LAB_USB_RECOVERY
    if (fail_second_read && state_reads == 2) return ESP_FAIL;
#endif
    if (unreadable) return ESP_FAIL;
    *out = image;
    return ESP_OK;
}
bool esp_ota_check_rollback_is_possible(void)
{
    assert(!flash_stalled);
    return available;
}
void esp_restart(void) { restarts++; }
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void)
{
    confirms++;
    assert(atomic_load(&state) == BUSY);
    assert_status_full("ota_1", "fixture", "pending_verify", "busy", fallback ? 1 : 0, -1,
                       expected_elf, false);
    if (clock_task.fire) clock_task.fire(NULL); // already dispatched at stop
    assert(atomic_load(&state) == BUSY);
    if (fail_confirm) return ESP_FAIL;
    image = ESP_OTA_IMG_VALID;
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
    if (fail_readback) unreadable = true;
    if (change_boot_at_confirm) boot_part = &other;
#endif
    return ESP_OK;
}
esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void)
{
    rejects++;
    assert(atomic_load(&state) == FAILED);
    if (clock_task.fire) clock_task.fire(NULL); // already dispatched at stop
    assert(atomic_load(&state) == FAILED);
    if (rollback_ok) {
        image = ESP_OTA_IMG_INVALID;
        longjmp(reboot_env, 1);
    }
    if (lose_during_reject) available = false;
    return lost ? ESP_ERR_OTA_ROLLBACK_FAILED : ESP_FAIL; // success never returns
}
static bool bad_clock_once;
int64_t esp_timer_get_time(void)
{
    if (!bad_clock_once) return now;
    bad_clock_once = false;
    return start_us - 1;
}
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    creates++;
    if (fail_create) return ESP_FAIL;
    if (null_create) {
        *out = NULL;
        return ESP_OK;
    }
    clock_task.fire = args->callback;
    *out = &clock_task;
    return ESP_OK;
}
esp_err_t esp_timer_start_once_at(esp_timer_handle_t t, uint64_t alarm_us)
{
    starts++;
    assert(t == &clock_task);
    now += jump_on_start_us;
    assert(alarm_us == (uint64_t)start_us + 120000000);
    if (alarm_us < (uint64_t)now) return ESP_FAIL;
    t->active = !fail_start;
    atomic_store(&armed, t->active);
    if (expire_before_start_returns) {
        // The startup task was preempted after arming the one-shot. The
        // timer task must still restart without inspecting flash.
        assert(t->active && atomic_load(&state) == PENDING);
        now = (int64_t)alarm_us;
        t->active = false;
        flash_stalled = true;
        t->fire(NULL);
        assert(atomic_load(&state) == EXPIRED && restarts == 1);
        flash_stalled = false;
    }
    return fail_start ? ESP_FAIL : ESP_OK;
}
esp_err_t esp_timer_stop(esp_timer_handle_t t)
{
    stops++;
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    if (unplug_at_stop) link_state.fault = true;
#else
    if (uart_failure_at_stop) trial_uart_fault();
#endif
#ifdef LAB_USB_RECOVERY
    if (quarantine_at_stop) quarantine = true;
#endif
    assert(t == &clock_task);
    t->active = false;
    if (fire_on_stop) {
        now = start_us + 120000000;
        t->fire(NULL); // Already dispatched when the stop request arrived.
        assert(atomic_load(&state) == BUSY && !restarts);
        return ESP_FAIL;
    }
    return ESP_OK;
}
bool esp_timer_is_active(esp_timer_handle_t t) { return t->active; }

static void assert_status_full(const char *slot_name, const char *version, const char *ota_state,
                               const char *trial_name, int fb, long long deadline_s,
                               const char *elf, bool echo)
{
    int fds[2];
    assert(pipe(fds) == 0);
    fflush(stdout);
    int saved = dup(STDOUT_FILENO);
    assert(saved >= 0);
    assert(dup2(fds[1], STDOUT_FILENO) >= 0);
    close(fds[1]);

    trial_status();
    fflush(stdout);

    assert(dup2(saved, STDOUT_FILENO) >= 0);
    close(saved);

    char actual[256];
    ssize_t n = read(fds[0], actual, sizeof(actual) - 1);
    close(fds[0]);
    assert(n > 0);
    actual[n] = '\0';

    char expected[256];
    int m = snprintf(expected, sizeof(expected),
                     "ota_slot=%s version=%s ota_state=%s trial=%s fallback=%d "
                     "deadline_s=%lld elf=%s\n",
                     slot_name, version, ota_state, trial_name, fb, deadline_s, elf);
    assert(m > 0 && (size_t)m < sizeof(expected));
    assert(strcmp(actual, expected) == 0);
    if (echo) {
        fputs(actual, stdout);
        fflush(stdout);
    }
}

static void assert_status(const char *slot_name, const char *ota_state, const char *trial_name,
                          int fb, long long deadline_s, bool echo)
{
    assert_status_full(slot_name, "fixture", ota_state, trial_name, fb, deadline_s,
                       expected_elf, echo);
}

static void run_subboot(void (*fn)(void))
{
    fflush(NULL);
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        int devnull = open("/dev/null", O_WRONLY);
        assert(devnull >= 0);
        assert(dup2(devnull, STDOUT_FILENO) >= 0);
        close(devnull);
        fn();
        exit(0);
    }
    int status = 0;
    assert(waitpid(pid, &status, 0) == pid);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void sub_radio(void)
{
    trial_begin();
    trial_checkpoint(true);
    trial_checkpoint(true);
    assert(!locked && locks == 1 && !clock_task.active);
    assert(snapshots == 2 * queries);
    assert(queries == (probe == LIVE || probe == NO_REPLY || probe == EXPIRE_IN_GET || probe >= GET_TIMEOUT));
#ifdef LAB_USB_RECOVERY
    assert(trial_usb_restart_allowed() == (probe == LIVE));
#endif
    if (probe == LIVE) {
        assert(confirms == 1 && !rejects && !restarts && atomic_load(&state) == VALID);
    } else if (probe == EXPIRE_IN_GET || probe == LATE_LOCK) {
        assert(!confirms && !rejects && restarts == 1 && atomic_load(&state) == EXPIRED);
    } else {
        assert(!confirms && rejects == 1 && restarts == 1 && atomic_load(&state) == FAILED);
    }
}

#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static void sub_usb_snapshot_deadline(void)
{
    trial_begin();
    now = start_us + TRIAL_DEADLINE_US - 1;
    bool crosses = expire_in_snapshot;
    trial_checkpoint(true);
    assert(!expire_in_snapshot && queries == 1 && !locked);
    assert(!rejects && confirms == !crosses && restarts == crosses);
    assert(atomic_load(&state) == (crosses ? EXPIRED : VALID));
    assert(image == (crosses ? ESP_OTA_IMG_PENDING_VERIFY : ESP_OTA_IMG_VALID));
#ifdef LAB_USB_RECOVERY
    assert(trial_usb_restart_allowed() == !crosses);
#endif
}

static void sub_usb_fault(void)
{
    trial_begin();
    trial_checkpoint(true);
    assert(!locked && !confirms && !clock_task.active && atomic_load(&state) == FAILED);
    assert(queries == (int)(unplug_in_get || unplug_at_stop || (available && unplug_at_slot_read)));
    if (unplug_at_stop || unplug_at_slot_read) assert(link_state.fault && stops == (int)available);
    assert(locks == (int)available && rejects == (int)available && restarts == (int)available);
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
#endif
}

static void usb_faults(void)
{
    link_state.ready = false;
    run_subboot(sub_usb_fault);
    link_state.ready = true;
    link_state.fault = true;
    run_subboot(sub_usb_fault);
    available = false;
    run_subboot(sub_usb_fault);
    available = true;
    link_state.fault = false;
    unplug_in_get = true;
    run_subboot(sub_usb_fault);
    unplug_in_get = false;
    unplug_at_stop = true;
    run_subboot(sub_usb_fault);
    unplug_at_stop = false;
    unplug_at_slot_read = true;
    run_subboot(sub_usb_fault);
    available = false; // No timer or live GET, but the final slot read can still race CDC.
    run_subboot(sub_usb_fault);
    available = true;
    unplug_at_slot_read = false;
}
#endif

#ifdef LAB_USB_RECOVERY
static void sub_quarantine(void)
{
    assert(!trial_usb_restart_allowed());
    trial_begin();
    assert(atomic_load(&state) == PENDING && !trial_usb_restart_allowed());
    trial_checkpoint(true);
    assert(quarantine && link_state.ready && !link_state.fault);
    assert(queries == (int)(quarantine_in_get || quarantine_at_stop));
    assert(caught_after_get == quarantine_in_get);
    assert(!confirms && !locked && !clock_task.active && atomic_load(&state) == FAILED);
    assert(rejects == (int)available && restarts == (int)available);
    assert(!trial_usb_restart_allowed());
}

static void sub_bad_metadata(void)
{
    assert(!trial_usb_restart_allowed());
    trial_begin();
    assert(!trial_usb_restart_allowed());
    if (image == ESP_OTA_IMG_PENDING_VERIFY && !fail_readback && !change_boot_at_confirm)
        boot_part = &other; // Selection changed after the trial started.
    trial_checkpoint(true);
    assert(confirms == (int)(fail_readback || change_boot_at_confirm));
    if (image == ESP_OTA_IMG_PENDING_VERIFY || confirms) assert(atomic_load(&state) == FAILED);
    assert(!rejects && !restarts && !trial_usb_restart_allowed());
}

static void recovery_trials(void)
{
    quarantine = true;
    run_subboot(sub_quarantine);
    available = false;
    run_subboot(sub_quarantine);
    available = true;
    quarantine = false;
    quarantine_in_get = true; // GET succeeds on a ready link after a recovery episode.
    run_subboot(sub_quarantine);
    quarantine_in_get = false;
    quarantine_at_stop = true; // Fault after the post-GET check, before confirmation.
    run_subboot(sub_quarantine);
    quarantine_at_stop = false;

    run_subboot(sub_bad_metadata);
    fail_readback = true;
    run_subboot(sub_bad_metadata);
    fail_readback = false;
    change_boot_at_confirm = true;
    run_subboot(sub_bad_metadata);
    change_boot_at_confirm = false;
    image = ESP_OTA_IMG_VALID;
    fail_second_read = true;
    run_subboot(sub_bad_metadata);
    fail_second_read = false;
    boot_part = &other;
    run_subboot(sub_bad_metadata);
    boot_part = &slot;
    image = ESP_OTA_IMG_PENDING_VERIFY;
}
#endif

static void sub_radio_bad_clock(void)
{
    trial_begin();
    bad_clock_once = true;
    trial_checkpoint(true);
    assert(!bad_clock_once && !locks && !queries && !confirms);
    assert(rejects == 1 && restarts == 1 && atomic_load(&state) == FAILED);
}

static void sub_radio_lost_fallback(void)
{
    trial_begin();
    available = false;
    trial_checkpoint(true);
    assert(!locks && !queries && !confirms && !rejects && !restarts && atomic_load(&state) == FAILED);
}

static void sub_finish_before_begin(void)
{
    trial_finish(true);
    trial_finish(false);
    assert(atomic_load(&state) == NONE);
    assert(!confirms && !rejects && !restarts && !creates && !starts && !stops);
    assert_status("ota_1", "pending_verify", "none", 1, -1, false);
}

static void sub_non_pending_state(esp_ota_img_states_t st, const char *name)
{
    image = st;
    trial_begin();
    trial_begin();
    assert(atomic_load(&state) == NONE);
    assert(!creates && !starts && !stops && !clock_task.fire);
    assert_status("ota_1", name, "none", 1, -1, false);
    trial_finish(true);
    trial_finish(false);
    assert(atomic_load(&state) == NONE);
    assert(!confirms && !rejects && !restarts);
#ifdef LAB_USB_RECOVERY
    trial_checkpoint(true);
    assert(!trial_usb_restart_allowed());
#endif
}

static void sub_state_new(void)
{
    image = ESP_OTA_IMG_NEW;
    trial_begin();
    trial_checkpoint(true);
    assert(atomic_load(&state) == FAILED && !confirms && !creates);
    assert(rejects == (int)available && !restarts);
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
#endif
}
static void sub_state_invalid(void) { sub_non_pending_state(ESP_OTA_IMG_INVALID, "invalid"); }
static void sub_state_aborted(void) { sub_non_pending_state(ESP_OTA_IMG_ABORTED, "aborted"); }
static void sub_state_undefined(void) { sub_non_pending_state(ESP_OTA_IMG_UNDEFINED, "undefined"); }

static void sub_null_partition(void)
{
    running_part = NULL;
    trial_begin();
    trial_begin();
    assert(state_reads == 0);
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
#endif
    assert(atomic_load(&state) == NONE);
    assert(!creates && !starts && !stops && !clock_task.fire);
    assert_status("?", "untracked", "none", 0, -1, false);
    assert(state_reads == 0);
    trial_finish(true);
    trial_finish(false);
    assert(!confirms && !rejects && !restarts);
}

static void sub_null_app_desc(void)
{
    unreadable = true;
    running_desc = NULL;
    trial_begin();
    assert(atomic_load(&state) == NONE);
    assert_status_full("ota_1", "?", "untracked", "none", 1, -1, "?", false);
}

static void sub_ok_near_int64_max(void)
{
    now = INT64_MAX - 50000000;
    trial_begin();
    assert(atomic_load(&state) == PENDING && clock_task.active);
    now = INT64_MAX - 1; // 49.999999 s elapsed (< 120 s)
    assert_status("ota_1", "pending_verify", "pending", 1, 70, false);
    trial_finish(true);
    assert(atomic_load(&state) == VALID);
    assert(confirms == 1 && !rejects && !restarts && stops == 1 && !clock_task.active);
    assert(image == ESP_OTA_IMG_VALID);
}

static void sub_alone_confirm_fail(void)
{
    available = false;
    fail_confirm = true;
    trial_begin();
    assert(atomic_load(&state) == PENDING && !creates);
    trial_finish(true);
    assert(atomic_load(&state) == FAILED);
    assert(confirms == 1 && !rejects && !restarts && !stops);
    assert(image == ESP_OTA_IMG_PENDING_VERIFY);
    assert_status("ota_1", "pending_verify", "failed", 0, -1, false);
    trial_finish(true);
    trial_finish(false);
    assert(confirms == 1 && !rejects && !restarts);
}

// ESP_LOG uses stdout in this harness. Hold that lock across the
// decision and fail the child if a mandatory action waits for output.
static void *start_trial(void *unused)
{
    trial_begin();
    return NULL;
}

static void *fire_deadline(void *unused)
{
    clock_task.active = false;
    now = start_us + TRIAL_DEADLINE_US;
    flash_stalled = true;
    clock_task.fire(NULL);
    return NULL;
}

static void sub_console_stalled(void)
{
    pthread_t startup;
    flockfile(stdout);
    alarm(3);
    assert(pthread_create(&startup, NULL, start_trial, NULL) == 0);
    while (!atomic_load(&armed)) sched_yield();
    // The timer callback runs in a different task from the stalled
    // startup. Use a third thread so it cannot take our recursive lock.
    pthread_t timer_task;
    assert(pthread_create(&timer_task, NULL, fire_deadline, NULL) == 0);
    assert(pthread_join(timer_task, NULL) == 0);
    assert(atomic_load(&state) == EXPIRED && restarts == 1 && !confirms && !rejects);
    funlockfile(stdout);
    assert(pthread_join(startup, NULL) == 0);
    alarm(0);
}

static void *finish_unhealthy(void *unused)
{
    trial_finish(false);
    return NULL;
}

static void sub_console_stalled_at_stop(void)
{
    trial_begin();
    pthread_t worker;
    flockfile(stdout);
    alarm(3);
    assert(pthread_create(&worker, NULL, finish_unhealthy, NULL) == 0);
    assert(pthread_join(worker, NULL) == 0);
    alarm(0);
    funlockfile(stdout);
    assert(!confirms && restarts == 1 && stops == 1);
    assert(rejects == !fire_on_stop);
    assert(atomic_load(&state) == (fire_on_stop ? EXPIRED : FAILED));
}

static void sub_expire_during_start(void)
{
    expire_before_start_returns = true;
    trial_begin();
    assert(creates == 1 && starts == 1 && !clock_task.active);
    assert(atomic_load(&state) == EXPIRED && restarts == 1);
    trial_begin();
    trial_finish(true);
    trial_finish(false);
    clock_task.fire(NULL);
    assert(!confirms && !rejects && !stops && restarts == 1);
    assert(image == ESP_OTA_IMG_PENDING_VERIFY);
    assert_status("ota_1", "pending_verify", "expired", 1, -1, false);
}

static void sub_stop_crosses_deadline(void)
{
    trial_begin();
    now = start_us + 119999999;
    fire_on_stop = true;
    trial_finish(true);
    assert(atomic_load(&state) == EXPIRED);
    clock_task.fire(NULL);
    trial_finish(false);
    assert(!confirms && !rejects && restarts == 1 && stops == 1 && !clock_task.active);
}

static void sub_late_exact_boundary(void)
{
    trial_begin();
    now = start_us + 120000000;
    assert_status("ota_1", "pending_verify", "pending", 1, 0, false);
    trial_finish(true);
    assert(atomic_load(&state) == EXPIRED);
    assert(!confirms && !rejects && restarts == 1 && stops == 1 && !clock_task.active);
    assert_status("ota_1", "pending_verify", "expired", 1, -1, false);
}

static void sub_late_backward_clock(void)
{
    trial_begin();
    now = start_us - 1;
    assert_status("ota_1", "pending_verify", "pending", 1, 0, false);
    trial_finish(true);
    assert(atomic_load(&state) == EXPIRED);
    assert(!confirms && !rejects && restarts == 1 && stops == 1 && !clock_task.active);
}

static void sub_late_lost_fallback(void)
{
    trial_begin();
    available = false;
    now = start_us + 120000000;
    trial_finish(true);
    assert(atomic_load(&state) == EXPIRED);
    assert(!confirms && !rejects && !restarts && stops == 1 && !clock_task.active);
    trial_finish(true);
    trial_finish(false);
    assert(!confirms && !rejects && !restarts);
}

static void sub_late_unhealthy_lost_fallback(void)
{
    trial_begin();
    available = false;
    now = start_us + 120000000;
    trial_finish(false);
    assert(atomic_load(&state) == EXPIRED);
    assert(!confirms && !rejects && !restarts && stops == 1 && !clock_task.active);
}

static void sub_write_lost_fallback(void)
{
    fail_confirm = true;
    trial_begin();
    available = false;
    trial_finish(true);
    assert(atomic_load(&state) == FAILED);
    assert(confirms == 1 && !rejects && !restarts && stops == 1 && !clock_task.active);
    assert_status("ota_1", "pending_verify", "failed", 1, -1, false);
    trial_finish(true);
    trial_finish(false);
    assert(confirms == 1 && !rejects && !restarts);
}

static void sub_create_null_handle(void)
{
    null_create = true;
    trial_begin();
    assert(atomic_load(&state) == FAILED);
    assert(creates == 1 && !starts && !stops && rejects == 1 && restarts == 1 && !timer);
    assert_status("ota_1", "pending_verify", "failed", 1, -1, false);
    trial_finish(true);
    trial_finish(false);
    assert(!confirms && rejects == 1 && restarts == 1);
}

static void sub_create_lost_fallback(void)
{
    fail_create = true;
    lost = true;
    trial_begin();
    assert(atomic_load(&state) == FAILED);
    assert(creates == 1 && !starts && !stops && rejects == 1 && !restarts && !timer);
    assert_status("ota_1", "pending_verify", "failed", 1, -1, false);
}

static void sub_create_rollback_ok(void)
{
    fail_create = true;
    rollback_ok = true;
    if (setjmp(reboot_env)) {
        assert(atomic_load(&state) == FAILED);
        assert(creates == 1 && !starts && !stops && rejects == 1 && !confirms && !restarts);
        assert(image == ESP_OTA_IMG_INVALID);
        return;
    }
    trial_begin();
    assert(0);
}

static void sub_start_lost_fallback(void)
{
    fail_start = true;
    lost = true;
    trial_begin();
    assert(atomic_load(&state) == FAILED);
    assert(creates == 1 && starts == 1 && !stops && rejects == 1 && !restarts && !clock_task.active);
    assert_status("ota_1", "pending_verify", "failed", 1, -1, false);
}

static void sub_start_rollback_ok(void)
{
    fail_start = true;
    rollback_ok = true;
    if (setjmp(reboot_env)) {
        assert(atomic_load(&state) == FAILED);
        assert(creates == 1 && starts == 1 && !stops && rejects == 1 && !confirms && !restarts);
        assert(!clock_task.active && image == ESP_OTA_IMG_INVALID);
        return;
    }
    trial_begin();
    assert(0);
}

static void sub_start_clock_jump(void)
{
    jump_on_start_us = 125000000;
    trial_begin();
    assert(atomic_load(&state) == FAILED);
    assert(creates == 1 && starts == 1 && !stops && rejects == 1 && restarts == 1);
    assert(!clock_task.active && !confirms);
}

static void sub_start_delayed_arm(void)
{
    jump_on_start_us = 30000000;
    trial_begin();
    assert(atomic_load(&state) == PENDING && clock_task.active);
    assert_status("ota_1", "pending_verify", "pending", 1, 90, false);
    trial_finish(true);
    assert(atomic_load(&state) == VALID && !clock_task.active);
    assert(confirms == 1 && stops == 1 && !rejects && !restarts);
}

static void sub_lost_during_rejection(void)
{
    trial_begin();
    lose_during_reject = true;
    trial_finish(false);
    assert(atomic_load(&state) == FAILED && !available);
    assert(rejects == 1 && !confirms && !restarts && stops == 1);
    clock_task.fire(NULL);
    trial_finish(true);
    assert(rejects == 1 && !confirms && !restarts);
}

static void sub_lost_before_rollback(void)
{
    trial_begin();
    available = false;
    trial_finish(false);
    assert(atomic_load(&state) == FAILED);
    assert(!confirms && !rejects && !restarts && stops == 1 && !clock_task.active);
    assert(image == ESP_OTA_IMG_PENDING_VERIFY);
    trial_finish(true);
    assert(!confirms && !rejects && !restarts);
}

static void sub_unconfirmed_alternate(void)
{
    // The SDK image check alone would authorize rollback here.
    assert(available);
    trial_begin();
    assert(!fallback && !starts && !creates && !clock_task.active);
    assert_status("ota_1", "pending_verify", "pending", 0, -1, false);
    trial_checkpoint(false);
    assert(atomic_load(&state) == FAILED && image == ESP_OTA_IMG_PENDING_VERIFY);
    assert(!confirms && !rejects && !restarts && !queries);
}

static void sub_alternate_changed_at_rejection(void)
{
    trial_begin();
    assert(fallback && clock_task.active);
    alternate_state = ESP_OTA_IMG_NEW;
    trial_finish(false);
    assert(atomic_load(&state) == FAILED && image == ESP_OTA_IMG_PENDING_VERIFY);
    assert(!confirms && !rejects && !restarts && stops == 1);
}

#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static void sub_uart_fault(void)
{
    trial_begin();
    if (available) uart_failure_at_stop = true;
    else trial_uart_fault();
    trial_checkpoint(true);
    assert(!trial_uart_restart_allowed() && !confirms && atomic_load(&state) == FAILED);
    assert(queries == (int)available && rejects == (int)available && restarts == (int)available);
}
#endif

#define CASE(s) (!strcmp(argv[1], s))
int main(int argc, char **argv)
{
    assert(argc == 2);
    if (CASE("valid")) {
        run_subboot(sub_finish_before_begin);
        run_subboot(sub_state_new);
        available = false;
        run_subboot(sub_state_new);
        available = true;
        run_subboot(sub_state_invalid);
        run_subboot(sub_state_aborted);
        run_subboot(sub_state_undefined);
        image = ESP_OTA_IMG_VALID;
    }
    if (CASE("unreadable")) {
        run_subboot(sub_null_partition);
        run_subboot(sub_null_app_desc);
    }
    if (CASE("ok")) {
#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        run_subboot(sub_uart_fault);
        available = false;
        run_subboot(sub_uart_fault);
        available = true;
#endif
#ifdef LAB_USB_RECOVERY
        recovery_trials();
#endif
        run_subboot(sub_ok_near_int64_max);
        for (probe = LIVE; probe <= GET_PARSE; probe++) run_subboot(sub_radio);
        probe = LIVE;
        run_subboot(sub_radio_lost_fallback);
        run_subboot(sub_radio_bad_clock);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        usb_faults();
#endif
    }
    if (CASE("alone-ok")) run_subboot(sub_alone_confirm_fail);
    if (CASE("expired")) {
        run_subboot(sub_expire_during_start);
        run_subboot(sub_console_stalled);
        run_subboot(sub_console_stalled_at_stop);
        fire_on_stop = true;
        run_subboot(sub_console_stalled_at_stop);
        fire_on_stop = false;
    }
    if (CASE("late")) {
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        run_subboot(sub_usb_snapshot_deadline);
        expire_in_snapshot = true;
        run_subboot(sub_usb_snapshot_deadline);
        expire_in_snapshot = false;
#endif
        run_subboot(sub_stop_crosses_deadline);
        run_subboot(sub_late_exact_boundary);
        run_subboot(sub_late_backward_clock);
        run_subboot(sub_late_lost_fallback);
        run_subboot(sub_late_unhealthy_lost_fallback);
    }
    if (CASE("write")) run_subboot(sub_write_lost_fallback);
    if (CASE("create")) {
        run_subboot(sub_create_null_handle);
        run_subboot(sub_create_lost_fallback);
        run_subboot(sub_create_rollback_ok);
    }
    if (CASE("start")) {
        run_subboot(sub_start_lost_fallback);
        run_subboot(sub_start_rollback_ok);
        run_subboot(sub_start_clock_jump);
        run_subboot(sub_start_delayed_arm);
    }
    if (CASE("lost")) {
        run_subboot(sub_lost_before_rollback);
        run_subboot(sub_lost_during_rejection);
        run_subboot(sub_alternate_changed_at_rejection);
        alternate_part = NULL;
        run_subboot(sub_unconfirmed_alternate);
        alternate_part = running_part;
        run_subboot(sub_unconfirmed_alternate);
        alternate_part = &other;
        alternate_unreadable = true;
        run_subboot(sub_unconfirmed_alternate);
        alternate_unreadable = false;
        alternate_state = ESP_OTA_IMG_UNDEFINED;
        run_subboot(sub_unconfirmed_alternate);
        alternate_state = ESP_OTA_IMG_VALID;
    }

    unreadable = CASE("unreadable");
    available = !CASE("alone") && !CASE("alone-ok");
    fail_create = CASE("create");
    fail_start = CASE("start");
    fail_confirm = CASE("write");
    lost = CASE("lost");
    rollback_ok = CASE("rollback");
    if (setjmp(reboot_env)) {
        assert(rollback_ok && rejects == 1 && !confirms && !restarts && stops == 1);
        assert(!clock_task.active && atomic_load(&state) == FAILED);
        assert(image == ESP_OTA_IMG_INVALID);
        return 0;
    }

    int64_t boot_now = now;
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
#endif
    trial_begin();
#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    flash_stalled = true;
    assert(trial_uart_restart_allowed() == CASE("valid"));
    flash_stalled = false;
#endif
#ifdef LAB_USB_RECOVERY
    // A verified prior boot must support recovery even if startup parks before checkpoint.
    flash_stalled = true;
    assert(trial_usb_restart_allowed() == CASE("valid"));
    flash_stalled = false;
#endif
    int creates_after_begin = creates, starts_after_begin = starts;
    int rejects_after_begin = rejects, restarts_after_begin = restarts;
    int state_after_begin = atomic_load(&state);
    int64_t start_after_begin = start_us;
    now += 1000;
    trial_begin(); // must be idempotent
    assert(creates == creates_after_begin && starts == starts_after_begin);
    assert(rejects == rejects_after_begin && restarts == restarts_after_begin);
    assert(atomic_load(&state) == state_after_begin && start_us == start_after_begin);
    now = boot_now;

    if (CASE("valid")) {
        assert(atomic_load(&state) == NONE && !creates && !starts && !clock_task.fire);
        assert_status("ota_1", "valid", "none", 1, -1, true);
    } else if (unreadable) {
        assert(atomic_load(&state) == NONE && !creates && !starts && !clock_task.fire);
        assert_status("ota_1", "untracked", "none", 1, -1, true);
    } else if (!available) {
        assert(atomic_load(&state) == PENDING && !creates && !starts && !clock_task.fire);
        assert_status("ota_1", "pending_verify", "pending", 0, -1, true);
    } else if (fail_create || fail_start) {
        assert(atomic_load(&state) == FAILED && creates == 1 && starts == fail_start && !stops);
        assert(!clock_task.active && rejects == 1 && restarts == 1);
        assert_status("ota_1", "pending_verify", "failed", 1, -1, true);
    } else {
        assert(atomic_load(&state) == PENDING && creates == 1 && starts == 1 && clock_task.active);
        assert(start_us == boot_now);
        assert_status("ota_1", "pending_verify", "pending", 1, 120, true);
    }

    if (CASE("ok")) {
        now = boot_now + 119999999; // 1 us before deadline
        assert_status("ota_1", "pending_verify", "pending", 1, 0, false);
    } else if (CASE("alone") || CASE("alone-ok")) {
        now = boot_now + 200000000; // past 120 s; no deadline without fallback
    } else if (CASE("expired")) {
        now = boot_now + 120000000;
        clock_task.active = false;
        clock_task.fire(NULL);
        assert(atomic_load(&state) == EXPIRED && restarts == 1);
    } else if (CASE("late")) {
        now = boot_now + 122500000; // 2.5 s overdue while timer still active
        assert_status("ota_1", "pending_verify", "pending", 1, 0, false);
    }

    trial_checkpoint(!rollback_ok && !CASE("bad") && !CASE("alone") && !lost);
#if !CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    flash_stalled = true;
    assert(trial_uart_restart_allowed() == (CASE("valid") || CASE("ok") || CASE("alone-ok")));
    flash_stalled = false;
#endif
#ifdef LAB_USB_RECOVERY
    flash_stalled = true;
    assert(trial_usb_restart_allowed() == (CASE("valid") || CASE("ok") || CASE("alone-ok")));
    flash_stalled = false;
#endif
    if (!fallback || state_after_begin != PENDING || CASE("bad") || lost) assert(!locks && !queries);
    assert(!rollback_ok);
    trial_finish(true);
    trial_finish(false);
    if (clock_task.fire) clock_task.fire(NULL);

    int expected_state =
        (CASE("valid") || unreadable) ? NONE :
        (CASE("ok") || CASE("alone-ok")) ? VALID :
        (CASE("expired") || CASE("late")) ? EXPIRED : FAILED;
    assert(atomic_load(&state) == expected_state);
    assert(!clock_task.active);

    const char *expected_ota =
        unreadable ? "untracked" :
        (CASE("valid") || CASE("ok") || CASE("alone-ok")) ? "valid" : "pending_verify";
    assert_status("ota_1", expected_ota, names[expected_state], available ? 1 : 0, -1, true);

    assert(confirms == (CASE("ok") || CASE("alone-ok") || fail_confirm));
    assert(rejects == (CASE("bad") || lost || fail_start || fail_create));
    assert(restarts == (CASE("expired") || CASE("late") || CASE("bad") ||
                        fail_start || fail_create || fail_confirm));
    assert(stops == (CASE("ok") || CASE("bad") || CASE("late") || fail_confirm || lost));
    assert(!confirms || fail_confirm || image == ESP_OTA_IMG_VALID);
}
