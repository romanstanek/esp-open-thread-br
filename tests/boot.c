// Exercise the firmware boot path with simulated persistence and Thread state.
#include <assert.h>
#include "../main/boot.c"

static struct profile disk;
static struct otInstance { int unused; } instance;
static bool missing_instance;
static size_t bytes;
static bool locked, ipv6, fail_start, custom, running, wrong_name;
static bool fail_ip, fail_hash, fail_read, fail_crypto, fail_lock;
static unsigned thread_starts, commission_reads, write_opens;
static bool miss_next_read;
static unsigned tlv_misses;
static uint8_t identity = 1, session_identity = 1;
static int rio = 99, applied;
static bool routes_ready, swap_on_read, swap_on_rio, lose_on_rio;
static unsigned route_epoch;

int lab_auto_ready(void) { return routes_ready; }
unsigned lab_discovery_epoch(void) { return route_epoch; }

bool esp_openthread_lock_acquire(unsigned timeout) { assert(!locked); if (fail_lock) return false; locked = true; return true; }
void esp_openthread_lock_release(void) { assert(locked); locked = false; }
otInstance *esp_openthread_get_instance(void) { assert(locked); return missing_instance ? NULL : &instance; }
bool infra_matches_session(otInstance *ot, const otOperationalDatasetTlvs *dataset)
{
    assert(locked);
    return running && dataset->mLength == 1 && dataset->mTlvs[0] == session_identity;
}
bool lab_enabled(void) { return running; }
const char *esp_err_to_name(esp_err_t e) { return "fixture"; }
esp_err_t nvs_open(const char *name, int mode, nvs_handle_t *h)
{
    assert(!locked && !strcmp(name, "openbr"));
    if (mode == NVS_READWRITE) write_opens++;
    *h = 1;
    return ESP_OK;
}
void nvs_close(nvs_handle_t h) { assert(!locked); }
esp_err_t nvs_commit(nvs_handle_t h) { assert(!locked); return ESP_OK; }
esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *out, size_t *len)
{
    assert(!strcmp(key, "boot") && *len >= bytes);
    if (swap_on_read) route_epoch++;
    if (fail_read) return ESP_ERR_INVALID_STATE;
    if (!bytes) return ESP_ERR_NVS_NOT_FOUND;
    memcpy(out, &disk, bytes);
    *len = bytes;
    return ESP_OK;
}
esp_err_t nvs_set_blob(nvs_handle_t h, const char *key, const void *src, size_t len)
{
    assert(!strcmp(key, "boot") && len == sizeof(disk));
    memcpy(&disk, src, len);
    bytes = len;
    return ESP_OK;
}
esp_err_t nvs_erase_key(nvs_handle_t h, const char *key)
{
    assert(!strcmp(key, "boot"));
    bytes = 0;
    return ESP_OK;
}

int psa_crypto_init(void) { return fail_crypto ? -1 : PSA_SUCCESS; }
int psa_hash_compute(int alg, const uint8_t *in, size_t len, uint8_t *out, size_t size, size_t *written)
{
    // A distinct fixture value per simulated dataset. No actual credentials.
    assert(alg == PSA_ALG_SHA_256 && len == 1 && size == 32);
    if (fail_hash) return -1;
    memset(out, in[0], size);
    *written = size;
    return PSA_SUCCESS;
}
bool otDatasetIsCommissioned(otInstance *ot)
{
    assert(locked && ot == &instance);
    commission_reads++;
    if (miss_next_read) {
        miss_next_read = false;
        return false; // Pinned settings reads can report a transient miss.
    }
    return identity != 0;
}
const char *otThreadGetNetworkName(otInstance *ot) { return wrong_name ? "other" : LAB_NAME; }
otError otDatasetGetActiveTlvs(otInstance *ot, otOperationalDatasetTlvs *tlvs)
{
    assert(locked && ot == &instance);
    if (tlv_misses) {
        tlv_misses--;
        return OT_ERROR_NOT_FOUND;
    }
    tlvs->mLength = 1;
    tlvs->mTlvs[0] = identity;
    return OT_ERROR_NONE;
}
otError otIp6SetEnabled(otInstance *ot, bool on) {
    assert(locked);
    if (on && fail_ip) return OT_ERROR_FAILED;
    ipv6 = on;
    return OT_ERROR_NONE;
}
otError otThreadSetEnabled(otInstance *ot, bool on)
{
    assert(locked && ipv6 && on);
    thread_starts++;
    return fail_start ? OT_ERROR_FAILED : OT_ERROR_NONE;
}
otBorderRoutingState otBorderRoutingGetState(otInstance *ot)
{
    assert(ot == &instance);
    return OT_BORDER_ROUTING_STATE_RUNNING;
}
otDeviceRole otThreadGetDeviceRole(otInstance *ot) { return OT_DEVICE_ROLE_ROUTER; }
otBorderRoutingOmrConfig otBorderRoutingGetOmrConfig(otInstance *ot, otIp6Prefix *p, otRoutePreference *pref)
{
    if (!custom) return OT_BORDER_ROUTING_OMR_CONFIG_AUTO;
    p->mLength = 64;
    p->mPrefix.mFields.m8[0] = 0xfd;
    p->mPrefix.mFields.m8[7] = 5;
    *pref = OT_ROUTE_PREFERENCE_LOW;
    return OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM;
}
otError otBorderRoutingSetOmrConfig(otInstance *ot, otBorderRoutingOmrConfig mode,
                                     const otIp6Prefix *p, otRoutePreference pref)
{
    assert(locked && p->mLength == 64);
    if (custom) {
        assert(mode == OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM && pref == OT_ROUTE_PREFERENCE_LOW);
        assert(p->mPrefix.mFields.m8[0] == 0xfd && p->mPrefix.mFields.m8[7] == 5);
    } else assert(mode == OT_BORDER_ROUTING_OMR_CONFIG_AUTO);
    applied++;
    return OT_ERROR_NONE;
}
void otBorderRoutingSetRouteInfoOptionPreference(otInstance *ot, otRoutePreference pref) { rio = pref; }
void otBorderRoutingClearRouteInfoOptionPreference(otInstance *ot) { rio = DYNAMIC_RIO; }
otRoutePreference otBorderRoutingGetRouteInfoOptionPreference(otInstance *ot)
{
    assert(locked && ot == &instance);
    if (swap_on_rio) route_epoch++;
    if (lose_on_rio) routes_ready = false;
    return rio == DYNAMIC_RIO ? OT_ROUTE_PREFERENCE_MED : (otRoutePreference)rio;
}

static void expect_check(bool automatic, bool match)
{
    char *check[] = {"lab", "boot", "check"};
    struct profile stored = disk, startup = saved;
    unsigned writes = write_opens, starts = thread_starts;
    size_t length = bytes;
    int omr_before = applied, rio_before = rio;
    assert((boot_command(3, check, automatic) == 0) == match);
    assert(!locked && writes == write_opens && starts == thread_starts);
    assert(omr_before == applied && rio_before == rio && bytes == length);
    assert(!memcmp(&disk, &stored, sizeof(disk)) && !memcmp(&saved, &startup, sizeof(saved)));
}

static void test_boot_check(void)
{
    assert(custom && rio == OT_ROUTE_PREFERENCE_HIGH);
    // The manager can be running before DAD or while the favored OMR is absent.
    expect_check(true, false);
    routes_ready = true;
    // A direct prefix replacement leaves a ready pair at both endpoints.
    swap_on_read = true;
    expect_check(true, false);
    swap_on_read = false;
    swap_on_rio = true;
    expect_check(true, false);
    swap_on_rio = false;
    lose_on_rio = true;
    expect_check(true, false);
    assert(!routes_ready);
    lose_on_rio = false;
    routes_ready = true;
    expect_check(true, true);
    puts("PASS  boot check requires ready routes unchanged from storage read through final RIO");
    expect_check(false, false);
    bool *faults[] = {&fail_read, &fail_crypto, &fail_lock, &fail_hash, &missing_instance, &wrong_name};
    for (size_t i = 0; i < sizeof(faults) / sizeof(faults[0]); i++) {
        *faults[i] = true;
        expect_check(true, false);
        *faults[i] = false;
    }
    running = false;
    expect_check(true, false);
    running = true;
    session_identity = 2;
    expect_check(true, false); // Active dataset and NVS agree, routing belongs to another session.
    identity = 2;
    expect_check(true, false); // The session matches now, but NVS still belongs to dataset 1.
    identity = session_identity = 1;
    bytes--;
    expect_check(true, false);
    bytes++;
    disk.prefix[7]++;
    expect_check(true, false);
    disk.prefix[7]--;
    disk.omr_preference = OT_ROUTE_PREFERENCE_MED;
    expect_check(true, false);
    disk.omr_preference = OT_ROUTE_PREFERENCE_LOW;
    custom = false;
    expect_check(true, false);
    custom = true;
    rio = OT_ROUTE_PREFERENCE_LOW;
    expect_check(true, false);
    // A later save can change the next boot without replacing the startup copy.
    disk.rio = OT_ROUTE_PREFERENCE_LOW;
    expect_check(true, true);
    disk.rio = DYNAMIC_RIO;
    expect_check(true, false);
    rio = OT_ROUTE_PREFERENCE_MED;
    expect_check(true, true);
    disk = saved;
    rio = OT_ROUTE_PREFERENCE_HIGH;
    puts("PASS  boot check verifies fresh storage, session, OMR and effective RIO without mutation");
}

static void expect_poll(bool match, unsigned reads)
{
    commission_reads = 0;
    assert(boot_matches(&instance) == match);
    assert(commission_reads == reads && !tlv_misses && !miss_next_read);
}

static void test_waiting_reads(void)
{
    miss_next_read = true;
    expect_poll(true, 2);
    tlv_misses = 1;
    expect_poll(true, 2);
    tlv_misses = 2;
    expect_poll(false, 2);
    miss_next_read = true;
    tlv_misses = 1;
    expect_poll(false, 2);

    identity = 0;
    expect_poll(false, 2);
    identity = 2;
    tlv_misses = 1;
    expect_poll(false, 2);
    expect_poll(false, 1);
    identity = 1;
    wrong_name = true;
    expect_poll(false, 0);
    wrong_name = false;
    fail_hash = true;
    expect_poll(false, 1);
    fail_hash = false;

    commission_reads = 0;
    tlv_misses = 1;
    assert(boot_apply(&instance) == OT_ERROR_INVALID_STATE && !applied && commission_reads == 1);
    puts("PASS  restore polling tolerates one settings miss and rejects changed identities");
}

int main(void)
{
    assert(boot_checkpoint(BOOT_IDLE, true, false));
    assert(!boot_checkpoint(BOOT_IDLE, false, false));
    assert(!boot_checkpoint(BOOT_FAILED, true, false));
    assert(!boot_checkpoint(BOOT_FAILED, true, true));
    assert(!boot_checkpoint(BOOT_JOINED, false, true));
    assert(!boot_checkpoint(BOOT_JOINED, true, false));
    assert(boot_checkpoint(BOOT_JOINED, true, true));
    puts("PASS  OTA boot checkpoint requires radio and requested restore task");
    char *save[] = {"lab", "boot", "save", "high"};
    char *off[] = {"lab", "boot", "off"};
    assert(boot_join() == BOOT_IDLE && !ipv6 && !commission_reads);
    assert(boot_command(4, save, false) && !bytes);
    assert(boot_command(4, save, true) && !bytes);
    running = custom = true;
    assert(!boot_command(4, save, true));
    // A dataset replacement can precede its asynchronous state callback.
    // Do not save the previous routing settings against the new dataset.
    struct profile original = disk;
    identity = 2;
    assert(boot_command(4, save, true) && !memcmp(&disk, &original, sizeof(disk)));
    identity = 1;
    missing_instance = true;
    assert(boot_command(4, save, true) && !locked);
    enum boot_result result = boot_join();
    assert(result == BOOT_FAILED && !boot_checkpoint(result, true, true));
    assert(!locked && !ipv6 && !thread_starts && !memcmp(&disk, &original, sizeof(disk)));
    esp_openthread_lock_acquire(0);
    assert(!boot_matches(NULL) && boot_apply(NULL) == OT_ERROR_INVALID_STATE && !applied);
    esp_openthread_lock_release();
    missing_instance = false;
    puts("PASS  missing OpenThread instance rejects profile save, join and restore");
    bytes--;
    assert(boot_join() == BOOT_FAILED);
    bytes++;
    disk.version++;
    assert(boot_join() == BOOT_FAILED);
    disk.version--;
    identity = 0;
    commission_reads = 0;
    result = boot_join();
    assert(result == BOOT_IDLE && boot_checkpoint(result, true, false) && commission_reads == 2);
    identity = 2;
    commission_reads = 0;
    result = boot_join();
    assert(result == BOOT_IDLE && boot_checkpoint(result, true, false) && commission_reads == 1);
    identity = 1;
    commission_reads = 0;
    miss_next_read = true;
    result = boot_join();
    assert(result == BOOT_FAILED && !boot_checkpoint(result, true, false) && commission_reads == 2);
    assert(!locked && !ipv6 && !thread_starts && !memcmp(&disk, &original, sizeof(disk)));
    puts("PASS  contradictory commissioning reads reject OTA confirmation and preserve the profile");
    // A settings miss in MLE restore can leave the live network name at
    // its default even though subsequent dataset reads succeed.
    wrong_name = true;
    result = boot_join();
    assert(result == BOOT_FAILED && !boot_checkpoint(result, true, false));
    assert(!locked && !ipv6 && !thread_starts && !memcmp(&disk, &original, sizeof(disk)));
    // Replacing the actual dataset with a different network still means idle.
    identity = 2;
    result = boot_join();
    assert(result == BOOT_IDLE && boot_checkpoint(result, true, false));
    assert(!locked && !ipv6 && !thread_starts && !memcmp(&disk, &original, sizeof(disk)));
    identity = 1;
    wrong_name = false;
    puts("PASS  a matching stored dataset requires the restored live network name");
    bool *faults[] = {&fail_read, &fail_crypto, &fail_lock, &fail_hash, &fail_ip};
    for (size_t i = 0; i < sizeof(faults) / sizeof(faults[0]); i++) {
        *faults[i] = true;
        assert(boot_join() == BOOT_FAILED && !locked && !ipv6 && !thread_starts);
        *faults[i] = false;
    }
    fail_start = true;
    assert(boot_join() == BOOT_FAILED && !locked && !ipv6 && thread_starts == 1);
    assert(!memcmp(&disk, &original, sizeof(disk)));
    puts("PASS  boot faults are distinct from idle and preserve the saved profile");
    fail_start = false;
    assert(boot_join() == BOOT_JOINED && ipv6);
    esp_openthread_lock_acquire(0);
    test_waiting_reads();
    identity++;
    assert(boot_apply(&instance) == OT_ERROR_INVALID_STATE && !applied);
    identity--;
    assert(boot_apply(&instance) == OT_ERROR_NONE && applied == 1 && rio == 1);
    esp_openthread_lock_release();
    test_boot_check();
    save[3] = "auto";
    custom = false;
    assert(!boot_command(4, save, true) && boot_join() == BOOT_JOINED);
    esp_openthread_lock_acquire(0);
    assert(boot_apply(&instance) == OT_ERROR_NONE && applied == 2 && rio == DYNAMIC_RIO);
    esp_openthread_lock_release();
    expect_check(true, true);
    assert(!boot_command(3, off, true) && boot_join() == BOOT_IDLE);
    expect_check(true, false);
    puts("PASS  opt-in boot, dataset binding, failed join, routing preferences and disable");
}
