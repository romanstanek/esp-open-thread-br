// Each process models one application launch. A fresh process can boot
// the saved sectors. Hardware and image verification are simulated.
#include <assert.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <sys/param.h>
#include <zlib.h>
#include "esp_log.h"
#define ESP_LOGD(tag, ...) ((void)0)
#define CONFIG_BOOTLOADER_APP_ROLLBACK 1
#define SPI_SEC_SIZE 4096
#define FLASH_SECTOR_SIZE SPI_SEC_SIZE
#define FACTORY_INDEX (-1)
#define INVALID_INDEX (-99)
typedef int esp_err_t;
enum { ESP_OK, ESP_FAIL, ESP_ERR_OTA_ROLLBACK_FAILED, ESP_ERR_NOT_FOUND, ESP_ERR_INVALID_ARG };
#include "esp_flash_partitions.h"
_Static_assert(sizeof(esp_ota_select_entry_t) == 32, "Unexpected metadata format");
static uint8_t metadata[8192];
static bool bootable[2] = {true, true};
static unsigned running, restarts, candidate_sector;
static bool corrupt_during_probe;
static bool boot_fail_erase, boot_fail_write, ota_has_initial_contents;
typedef struct {
    esp_partition_pos_t ota_info, factory;
    unsigned app_count;
} bootloader_state_t;
static const bootloader_state_t layout = {.ota_info = {0xf000, sizeof(metadata)}, .app_count = 2};

static uint32_t esp_rom_crc32_le(uint32_t init, const uint8_t *p, size_t n)
{
    return (uint32_t)crc32(init, p, (uInt)n);
}
static bool esp_efuse_is_flash_encryption_enabled(void) { return false; }
static const void *bootloader_mmap(uint32_t offset, size_t len)
{
    assert(offset == layout.ota_info.offset && len == sizeof(metadata));
    return metadata;
}
static void bootloader_munmap(const void *p) { assert(p == metadata); }
static unsigned sector(uint32_t addr)
{
    unsigned off = addr - layout.ota_info.offset;
    assert(off == 0 || off == SPI_SEC_SIZE);
    return off;
}
static esp_err_t bootloader_flash_erase_sector(unsigned index)
{
    unsigned off = sector(index * SPI_SEC_SIZE);
    if (boot_fail_erase) {
        boot_fail_erase = false;
        return ESP_FAIL;
    }
    memset(metadata + off, 0xff, SPI_SEC_SIZE);
    return ESP_OK;
}
static esp_err_t bootloader_flash_write(uint32_t offset, const void *p, size_t n, bool encrypted)
{
    unsigned off = sector(offset);
    assert(!encrypted && n == sizeof(esp_ota_select_entry_t));
    if (boot_fail_write) {
        boot_fail_write = false;
        return ESP_FAIL;
    }
    memcpy(metadata + off, p, n);
    return ESP_OK;
}
#include "ota_common.inc"
#include "ota_boot.inc"
void esp_restart(void) { restarts++; }
#include "ota_app_shim.h"
const char *esp_err_to_name(esp_err_t err);
#include "../main/spinel_metrics.h"
#include "../main/trial.c"
#include "../main/boot.h"

static bool restore_during_probe, radio_timeout;
static struct lab_spinel_metrics radio_metrics;
static unsigned metric_reads;
void lab_spinel_metrics(struct lab_spinel_metrics *out)
{
    metric_reads++;
    *out = radio_metrics;
}

#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
static bool disconnect_at_stop, queried, disconnected;
usb_rcp_link_state_t usb_rcp_get_link_state(void)
{
    return (usb_rcp_link_state_t){.ready = true, .fault = disconnected};
}
#endif
#ifdef LAB_USB_RECOVERY
static bool recover_during_probe, interrupted;
bool lab_usb_trial_ready(void) { return !interrupted; }
#endif

static struct fake_timer { void (*fire)(void *); bool active; } deadline_timer;
static int64_t now = 1000;
static esp_app_desc_t app = {.version = "host"};

static void read_descriptor(esp_app_desc_t *desc)
{
    assert(fread(desc->version, sizeof(desc->version), 1, stdin) == 1);
    assert(fread(desc->app_elf_sha256, sizeof(desc->app_elf_sha256), 1, stdin) == 1);
}

const esp_app_desc_t *esp_app_get_description(void) { return &app; }
const char *esp_err_to_name(esp_err_t err) { return "simulated"; }
int64_t esp_timer_get_time(void) { return now; }
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    deadline_timer.fire = args->callback;
    *out = &deadline_timer;
    return ESP_OK;
}
esp_err_t esp_timer_start_once_at(esp_timer_handle_t t, uint64_t us)
{
    assert(us == (uint64_t)now + TRIAL_DEADLINE_US);
    t->active = true;
    return ESP_OK;
}
bool esp_timer_is_active(esp_timer_handle_t t) { return t->active; }
esp_err_t esp_timer_stop(esp_timer_handle_t t)
{
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    if (disconnect_at_stop) {
        assert(queried && !disconnected && t->active);
        disconnected = true;
    }
#endif
    t->active = false;
    return ESP_OK;
}
bool esp_openthread_lock_acquire(unsigned timeout) { return true; }
void esp_openthread_lock_release(void) {}
otInstance *esp_openthread_get_instance(void) { return (otInstance *)&deadline_timer; }
otError otPlatRadioGetTransmitPower(otInstance *instance, int8_t *power)
{
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
    queried = true;
#endif
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
    if (recover_during_probe) interrupted = true;
#endif
    if (corrupt_during_probe) {
        // Lose the candidate metadata after the last fallback check.
        metadata[candidate_sector * SPI_SEC_SIZE + offsetof(esp_ota_select_entry_t, crc)] ^= 1;
        corrupt_during_probe = false;
    }
    if (restore_during_probe) {
        // The SDK recovered the RCP and retried the read transparently.
        assert(metric_reads == 1 && radio_metrics.restore == 0);
        radio_metrics.restore++;
    }
    if (radio_timeout) return OT_ERROR_RESPONSE_TIMEOUT;
    *power = -7;
    return OT_ERROR_NONE;
}

static esp_ota_img_states_t slot_state(unsigned slot)
{
    esp_ota_img_states_t result;
    esp_err_t err = esp_ota_get_state_partition(&ota_slots[slot], &result);
    if (err == ESP_OK) return result;
    assert(err == ESP_ERR_NOT_FOUND);
    return ESP_OTA_IMG_UNDEFINED;
}

static int select_slot(void)
{
    ota_has_initial_contents = false;
    int index = bootloader_utility_get_selected_boot_partition(&layout);
    assert(index == 0 || index == 1);
    assert(bootable[index]);
    set_actual_ota_seq(&layout, index);
    return index;
}

// Simulate loss of power during a sequential write to an erased sector.
// Replay only persistent bytes, never the write's return path. The exact
// record for each transition comes from the SDK, including the CRC bytes.
static void prefix_resets(int baseline, esp_ota_img_states_t phase, bool erased_tail)
{
    uint8_t complete[sizeof(metadata)];
    memcpy(complete, metadata, sizeof(complete));
    unsigned off = candidate_sector * SPI_SEC_SIZE, other = SPI_SEC_SIZE - off;
    int candidate = 1 - baseline;
    assert(slot_state(candidate) == phase && slot_state(baseline) == ESP_OTA_IMG_VALID);
    unsigned rewrites = 0, selected = 0;
    for (unsigned n = 1; n < sizeof(esp_ota_select_entry_t); ++n) {
        memset(metadata + off, 0xff, SPI_SEC_SIZE);
        memcpy(metadata + off, complete + off, n);
        // A write can already be complete if its last byte was erased.
        bool identical = !memcmp(metadata + off, complete + off, SPI_SEC_SIZE);
        assert(identical == (erased_tail && n == 31));
        bool new_trial = identical && phase == ESP_OTA_IMG_NEW;
        bool confirmed = identical && phase == ESP_OTA_IMG_VALID;
        assert(select_slot() == (new_trial || confirmed ? candidate : baseline));
        assert(!memcmp(metadata + other, complete + other, SPI_SEC_SIZE));
        selected += new_trial || confirmed;
        if (new_trial) assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
        if (!identical && phase == ESP_OTA_IMG_PENDING_VERIFY && n >= 28) {
            // The bootloader marks PENDING as ABORTED before validating
            // the sequence CRC. An incomplete record remains unselectable.
            esp_ota_select_entry_t entry;
            memcpy(&entry, metadata + off, sizeof(entry));
            assert(entry.ota_state == ESP_OTA_IMG_ABORTED && entry.crc != bootloader_common_ota_select_crc(&entry));
            ++rewrites;
        }
        assert(select_slot() == (confirmed ? candidate : baseline));
        assert(!memcmp(metadata + other, complete + other, SPI_SEC_SIZE));
        assert(slot_state(baseline) == ESP_OTA_IMG_VALID);
        esp_ota_img_states_t final = new_trial || phase == ESP_OTA_IMG_PENDING_VERIFY ? ESP_OTA_IMG_ABORTED : phase;
        assert(slot_state(candidate) == (identical ? final : ESP_OTA_IMG_UNDEFINED));
    }
    assert(rewrites == (phase == ESP_OTA_IMG_PENDING_VERIFY ? 4u - erased_tail : 0u));
    assert(selected == (unsigned)(erased_tail && (phase == ESP_OTA_IMG_NEW || phase == ESP_OTA_IMG_VALID)));
    memcpy(metadata, complete, sizeof(metadata));
}

static void prefix_experiment(int baseline)
{
    uint8_t initial[sizeof(metadata)];
    memcpy(initial, metadata, sizeof(initial));
    unsigned prior = running;
    int candidate = 1 - baseline;
    running = baseline;
    for (unsigned pass = 0; pass < 2; ++pass) {
        // Also exercise the first later upgrade in this direction for which
        // the most significant CRC byte already has its erased value.
        unsigned off = candidate_sector * SPI_SEC_SIZE;
        esp_ota_select_entry_t staged;
        for (;;) {
            assert(esp_rewrite_ota_data(ota_slots[candidate].subtype) == ESP_OK);
            memcpy(&staged, metadata + off, sizeof(staged));
            assert(staged.ota_state == ESP_OTA_IMG_NEW && staged.ota_seq <= 1000);
            if (!pass || metadata[off + sizeof(staged) - 1] == 0xff) break;
            for (int slot = candidate; ; slot = baseline) {
                assert(select_slot() == slot);
                running = slot;
                assert(esp_ota_mark_app_valid_cancel_rollback() == ESP_OK);
                if (slot == baseline) break;
                assert(esp_rewrite_ota_data(ota_slots[baseline].subtype) == ESP_OK);
            }
        }
        prefix_resets(baseline, ESP_OTA_IMG_NEW, pass);
        assert(select_slot() == candidate);
        running = candidate;
        prefix_resets(baseline, ESP_OTA_IMG_PENDING_VERIFY, pass);
        uint8_t pending[sizeof(metadata)];
        memcpy(pending, metadata, sizeof(pending));
        assert(esp_ota_mark_app_valid_cancel_rollback() == ESP_OK);
        prefix_resets(baseline, ESP_OTA_IMG_VALID, pass);
        memcpy(metadata, pending, sizeof(metadata));
        assert(esp_ota_mark_app_invalid_rollback() == ESP_OK);
        prefix_resets(baseline, ESP_OTA_IMG_INVALID, pass);
        memcpy(metadata, pending, sizeof(metadata));
        assert(select_slot() == baseline);
        prefix_resets(baseline, ESP_OTA_IMG_ABORTED, pass);
        printf("PASS  OTA prefix resets slot=%d sector=%u seq=%" PRIu32 " cases=155 complete=%u\n",
               candidate, candidate_sector, staged.ota_seq, pass * 5);
        memcpy(metadata, initial, sizeof(metadata));
        running = baseline;
    }
    running = prior;
}

static void snapshot(const char *label)
{
    if (!getenv("OPENBR_METADATA_FIXTURE")) return;
    printf("%s ", label);
    for (size_t i = 0; i < sizeof(metadata); i++) printf("%02x", metadata[i]);
    puts("");
}

#define CASE(name) (!strcmp(argv[2], name))
int main(int argc, char **argv)
{
    if (argc == 2 && !strcmp(argv[1], "--resume")) {
        esp_app_desc_t slots[2];
        read_descriptor(&slots[0]);
        read_descriptor(&slots[1]);
        assert(fread(metadata, sizeof(metadata), 1, stdin) == 1 && getchar() == EOF);
        running = select_slot();
        app = slots[running];
        trial_begin();
        assert(atomic_load(&state) == NONE && !deadline_timer.active && !restarts);
        trial_status();
        snapshot("resumed");
        return 0;
    }
    assert(argc == 4);
    if (getenv("OPENBR_TRIAL_DESCRIPTOR")) read_descriptor(&app);
    int baseline = atoi(argv[1]);
    assert(baseline == 0 || baseline == 1);
    int candidate = 1 - baseline;
    memset(metadata, 0xff, sizeof(metadata));
    int first = atoi(argv[3]);
    assert(first == 0 || first == 1);
    // With blank metadata the selector tries slot 0 first. Model either
    // image being the first to load successfully. Its record always goes
    // into sector 0, so a slot number need not equal its sector number.
    assert(bootloader_utility_get_selected_boot_partition(&layout) == 0);
    set_actual_ota_seq(&layout, first);
    assert(select_slot() == first && slot_state(first) == ESP_OTA_IMG_VALID);
    unsigned baseline_sector = first != baseline;
    candidate_sector = 1 - baseline_sector;
    if (first != baseline) {
        assert(esp_rewrite_ota_data(ota_slots[baseline].subtype) == ESP_OK);
        assert(select_slot() == baseline);
        running = baseline;
        assert(esp_ota_mark_app_valid_cancel_rollback() == ESP_OK);
        assert(select_slot() == baseline);
    }
    uint8_t saved[SPI_SEC_SIZE];
    memcpy(saved, metadata + baseline_sector * SPI_SEC_SIZE, sizeof(saved));
    if (CASE("confirm") && !getenv("OPENBR_METADATA_FIXTURE")) prefix_experiment(baseline);
    snapshot("before");
    assert(esp_rewrite_ota_data(ota_slots[candidate].subtype) == ESP_OK);
    assert(slot_state(candidate) == ESP_OTA_IMG_NEW);
    boot_fail_erase = CASE("boot-erase") || CASE("double-erase");
    ota_fail_erase = CASE("double-erase");
    boot_fail_write = CASE("boot-write");
    assert(select_slot() == candidate);
    running = candidate;
    bool damaged = CASE("pending-alternate") || CASE("new-alternate") || CASE("late-pending");
    esp_ota_img_states_t alternate = CASE("new-alternate") ? ESP_OTA_IMG_NEW : ESP_OTA_IMG_PENDING_VERIFY;
    uint8_t *baseline_state = metadata + baseline_sector * SPI_SEC_SIZE + offsetof(esp_ota_select_entry_t, ota_state);
    if (damaged && !CASE("late-pending")) memcpy(baseline_state, &alternate, sizeof(alternate));
    if (CASE("no-fallback")) bootable[baseline] = false;
    trial_begin();
#ifdef LAB_USB_RECOVERY
    assert(!trial_usb_restart_allowed());
#endif
    int expected = baseline;
    if (damaged) {
        // The SDK checks the sequence CRC and image, but accepts an
        // unconfirmed alternate. A pending record is aborted at next boot.
        assert(fallback == CASE("late-pending") && deadline_timer.active == fallback);
        if (CASE("late-pending")) memcpy(baseline_state, &alternate, sizeof(alternate));
        assert(slot_state(baseline) == alternate && esp_ota_check_rollback_is_possible());
        uint8_t before[sizeof(metadata)];
        memcpy(before, metadata, sizeof(before));
        trial_checkpoint(CASE("late-pending"));
        assert(atomic_load(&state) == FAILED && !deadline_timer.active && !restarts);
        assert(!memcmp(before, metadata, sizeof(before)));
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        assert(!queried);
#endif
        // Only external repair makes the subsequent manual reset safe.
        memcpy(metadata + baseline_sector * SPI_SEC_SIZE, saved, sizeof(saved));
    } else if (CASE("double-erase")) {
        assert(atomic_load(&state) == FAILED && !restarts && !ota_fail_erase);
        assert(slot_state(candidate) == ESP_OTA_IMG_NEW);
        // Manual reset once writes work again retries NEW. An interrupted
        // retry now has a durable pending marker and can fall back.
        assert(select_slot() == candidate);
        assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
    } else if (CASE("boot-erase") || CASE("boot-write")) {
        assert(!deadline_timer.active && atomic_load(&state) == (CASE("boot-erase") ? FAILED : NONE));
        assert(slot_state(candidate) == (CASE("boot-erase") ? ESP_OTA_IMG_INVALID : ESP_OTA_IMG_UNDEFINED));
        trial_checkpoint(true);
        assert(restarts == CASE("boot-erase"));
    } else if (CASE("no-fallback")) {
        assert(!fallback && !deadline_timer.active);
        trial_checkpoint(false);
        assert(!restarts && atomic_load(&state) == FAILED);
        assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
        // Model external repair of the fallback before a manual reset.
        bootable[baseline] = true;
    } else {
        assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
        assert(atomic_load(&state) == PENDING && deadline_timer.active && fallback);
#if CONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM
        if (CASE("usb-late-fault")) {
            disconnect_at_stop = true;
            trial_checkpoint(true);
            assert(disconnected && !deadline_timer.active && restarts == 1);
            assert(atomic_load(&state) == FAILED && slot_state(candidate) == ESP_OTA_IMG_INVALID);
        } else
#endif
#ifdef LAB_USB_RECOVERY
        if (CASE("usb-reopen")) {
            recover_during_probe = true;
            trial_checkpoint(true);
            assert(interrupted && !deadline_timer.active && restarts == 1);
            assert(atomic_load(&state) == FAILED && slot_state(candidate) == ESP_OTA_IMG_INVALID);
        } else
#endif
        if (CASE("boot-failed") || CASE("restore-task") || CASE("radio-not-ready") ||
            CASE("radio-timeout") || CASE("late-checkpoint")) {
            radio_timeout = CASE("radio-timeout");
            if (CASE("late-checkpoint")) now += TRIAL_DEADLINE_US;
            trial_checkpoint(boot_checkpoint(CASE("boot-failed") ? BOOT_FAILED : BOOT_JOINED,
                                             !CASE("radio-not-ready"), !CASE("restore-task")));
            assert(metric_reads == (radio_timeout ? 2u : 0u));
            assert(!deadline_timer.active && restarts == 1);
            if (CASE("late-checkpoint")) {
                assert(atomic_load(&state) == EXPIRED);
                assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
            } else {
                assert(atomic_load(&state) == FAILED && slot_state(candidate) == ESP_OTA_IMG_INVALID);
            }
        } else if (CASE("spinel-restore")) {
            restore_during_probe = true;
            trial_checkpoint(true);
            assert(radio_metrics.restore == 1 && metric_reads == 2);
            assert(!deadline_timer.active && restarts == 1);
            assert(atomic_load(&state) == FAILED && slot_state(candidate) == ESP_OTA_IMG_INVALID);
        } else if (CASE("timeout")) {
            now += TRIAL_DEADLINE_US;
            deadline_timer.active = false;
            deadline_timer.fire(NULL);
            assert(restarts == 1 && atomic_load(&state) == EXPIRED);
        } else if (CASE("corrupt") || CASE("lost-write") || CASE("persisted-error")) {
            corrupt_during_probe = CASE("corrupt");
            ota_drop_write = CASE("lost-write");
            ota_error_after_write = CASE("persisted-error");
            trial_checkpoint(true);
            assert(!corrupt_during_probe && !ota_drop_write && !ota_error_after_write);
            assert(atomic_load(&state) == FAILED && restarts == CASE("persisted-error"));
            if (CASE("persisted-error")) {
                assert(slot_state(candidate) == ESP_OTA_IMG_VALID);
                expected = candidate;
            } else {
                assert(slot_state(candidate) == ESP_OTA_IMG_UNDEFINED);
            }
        } else if (CASE("interrupted") || CASE("abort-erase")) {
            boot_fail_erase = CASE("abort-erase");
        } else {
            ota_fail_erase = CASE("erase") || CASE("reject-erase");
            ota_fail_write = CASE("write") || CASE("reject-write");
            trial_checkpoint(CASE("confirm") || CASE("erase") || CASE("write"));
            assert(!deadline_timer.active && !ota_fail_erase && !ota_fail_write);
            if (CASE("confirm")) {
                assert(atomic_load(&state) == VALID && !restarts);
                assert(slot_state(candidate) == ESP_OTA_IMG_VALID);
                expected = candidate;
            } else {
                assert(atomic_load(&state) == FAILED);
                assert(restarts == !(CASE("write") || CASE("reject-write")));
                if (CASE("reject")) assert(slot_state(candidate) == ESP_OTA_IMG_INVALID);
            }
        }
    }
#ifdef LAB_USB_RECOVERY
    assert(trial_usb_restart_allowed() == CASE("confirm"));
#endif
    if (getenv("OPENBR_TRIAL_DESCRIPTOR")) {
        trial_status();
        snapshot("pre_reset");
    }
    assert(select_slot() == expected);
    if (CASE("abort-erase")) {
        assert(slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
        assert(select_slot() == baseline);
    }
    if (CASE("timeout") || CASE("interrupted") || CASE("late-checkpoint") || CASE("abort-erase") ||
        CASE("erase") || CASE("reject-erase"))
        assert(slot_state(candidate) == ESP_OTA_IMG_ABORTED);
    if (CASE("write") || CASE("reject-write")) assert(slot_state(candidate) == ESP_OTA_IMG_UNDEFINED);
    assert(select_slot() == expected);
    assert(!memcmp(saved, metadata + baseline_sector * SPI_SEC_SIZE, sizeof(saved)));
    assert(slot_state(baseline) == ESP_OTA_IMG_VALID);
    snapshot("after");
    if (CASE("reject") || CASE("interrupted")) {
        // A second staging from the same baseline reuses the sequence.
        // Observe the intermediate state, then compare both whole sectors.
        uint8_t previous[sizeof(metadata)];
        memcpy(previous, metadata, sizeof(previous));
        running = baseline;
        assert(esp_rewrite_ota_data(ota_slots[candidate].subtype) == ESP_OK);
        assert(slot_state(candidate) == ESP_OTA_IMG_NEW);
        running = select_slot();
        assert(running == (unsigned)candidate && slot_state(candidate) == ESP_OTA_IMG_PENDING_VERIFY);
        if (CASE("reject")) assert(esp_ota_mark_app_invalid_rollback_and_reboot() == ESP_OK);
        assert(select_slot() == baseline);
        assert(!memcmp(previous, metadata, sizeof(previous)));
    }
    printf("PASS  SDK OTA %d -> %d %s, sector %u, next selection %d\n",
           baseline, candidate, argv[2], candidate_sector, expected);
    return 0;
}
