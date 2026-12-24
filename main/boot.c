#include <stdio.h>
#include <string.h>
#include "boot.h"
#include "infra.h"
#include "forward.h"
#include "policy.h"
#include "freertos/FreeRTOS.h"
#include "esp_openthread.h"
#include "esp_openthread_lock.h"
#include "nvs.h"
#include "openthread/border_routing.h"
#include "openthread/ip6.h"
#include "psa/crypto.h"

// Byte fields only: no compiler-dependent enum size or padding in NVS.
struct profile {
    uint8_t version, custom;
    int8_t omr_preference, rio;
    uint8_t prefix[8], dataset_hash[32];
};
_Static_assert(sizeof(struct profile) == 44, "change the NVS format version");
enum { VERSION = 1, DYNAMIC_RIO = 2 };
static struct profile saved;

static bool valid(const struct profile *p)
{
    return p->version == VERSION && p->custom <= 1 &&
           p->omr_preference >= -1 && p->omr_preference <= 1 &&
           p->rio >= -1 && p->rio <= DYNAMIC_RIO &&
           (!p->custom || p->prefix[0] == 0xfd || (p->prefix[0] & 0xe0) == 0x20);
}

static bool lab_name(otInstance *ot)
{
    return !strcmp(otThreadGetNetworkName(ot), LAB_NAME);
}

static bool lab_dataset(otInstance *ot)
{
    return otDatasetIsCommissioned(ot) && lab_name(ot);
}

// Bind to the entire commissioned dataset, without copying credentials to NVS.
static otError fingerprint(otInstance *ot, uint8_t out[32], bool require_session)
{
    otOperationalDatasetTlvs tlvs;
    size_t length = 0;

    otError err = otDatasetGetActiveTlvs(ot, &tlvs);
    bool ok = err == OT_ERROR_NONE &&
              tlvs.mLength && tlvs.mLength <= sizeof(tlvs.mTlvs) &&
              (!require_session || infra_matches_session(ot, &tlvs)) &&
              psa_hash_compute(PSA_ALG_SHA_256, tlvs.mTlvs, tlvs.mLength, out, 32, &length)
                  == PSA_SUCCESS && length == 32;
    // Clear even a partially written dataset on failure.
    volatile unsigned char *bytes = (volatile unsigned char *)&tlvs;
    for (size_t i = 0; i < sizeof(tlvs); i++) bytes[i] = 0;
    if (err != OT_ERROR_NONE) return err;
    return ok ? OT_ERROR_NONE : OT_ERROR_FAILED;
}

static bool matches_saved(otInstance *ot, bool retry_miss)
{
    uint8_t hash[32];
    if (!ot || !valid(&saved) || !lab_name(ot)) return false;
    for (;;) {
        otError err = otDatasetIsCommissioned(ot) ? fingerprint(ot, hash, false) : OT_ERROR_NOT_FOUND;
        if (err == OT_ERROR_NONE) return !memcmp(hash, saved.dataset_hash, sizeof(hash));
        if (!retry_miss || err != OT_ERROR_NOT_FOUND) return false;
        retry_miss = false;
    }
}

bool boot_matches(otInstance *ot)
{
    // During role/carrier polling the pinned settings backend can report
    // a transient miss on either read. Repeat the pair once under the
    // same lock. Joining and applying the profile remain single attempts.
    return matches_saved(ot, true);
}

static esp_err_t read_profile(struct profile *p)
{
    nvs_handle_t handle;
    esp_err_t err = nvs_open("openbr", NVS_READONLY, &handle);
    if (err != ESP_OK) return err;
    size_t size = sizeof(*p);
    err = nvs_get_blob(handle, "boot", p, &size);
    nvs_close(handle);
    if (err == ESP_OK && (size != sizeof(*p) || !valid(p))) return ESP_ERR_INVALID_STATE;
    return err;
}

static esp_err_t write_profile(const struct profile *p)
{
    nvs_handle_t handle;
    esp_err_t err = nvs_open("openbr", NVS_READWRITE, &handle);
    if (err != ESP_OK) return err;
    err = p ? nvs_set_blob(handle, "boot", p, sizeof(*p)) : nvs_erase_key(handle, "boot");
    if (!p && err == ESP_ERR_NVS_NOT_FOUND) err = ESP_OK;
    if (err == ESP_OK) err = nvs_commit(handle);
    nvs_close(handle);
    return err;
}

static bool capture(otInstance *ot, struct profile *p)
{
    if (!ot || !lab_enabled() || otBorderRoutingGetState(ot) != OT_BORDER_ROUTING_STATE_RUNNING ||
        !lab_role_allowed(otThreadGetDeviceRole(ot), true) || !lab_dataset(ot) ||
        fingerprint(ot, p->dataset_hash, true) != OT_ERROR_NONE)
        return false;
    otIp6Prefix omr = {0};
    otRoutePreference preference = OT_ROUTE_PREFERENCE_MED;
    otBorderRoutingOmrConfig mode = otBorderRoutingGetOmrConfig(ot, &omr, &preference);
    if (mode == OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM && omr.mLength == 64) {
        p->custom = 1;
        p->omr_preference = preference;
        memcpy(p->prefix, omr.mPrefix.mFields.m8, sizeof(p->prefix));
    } else if (mode != OT_BORDER_ROUTING_OMR_CONFIG_AUTO) {
        return false;
    }
    return valid(p);
}

// Compare the current NVS record, not the boot task's startup snapshot.
// capture() also verifies the dataset still belongs to the routing session.
static bool check_profile(bool automatic)
{
    struct profile stored;
    struct profile live = { .version = VERSION, .rio = DYNAMIC_RIO };
    // A running manager can lack usable routes during DAD or OMR loss.
    // A direct prefix swap can also leave both readiness samples true.
    unsigned epoch = lab_discovery_epoch();
    if (!automatic || !lab_auto_ready() || read_profile(&stored) != ESP_OK || psa_crypto_init() != PSA_SUCCESS ||
        !esp_openthread_lock_acquire(pdMS_TO_TICKS(2000)))
        return false;

    otInstance *ot = esp_openthread_get_instance();
    bool match = capture(ot, &live) &&
                 !memcmp(live.dataset_hash, stored.dataset_hash, sizeof(live.dataset_hash)) &&
                 live.custom == stored.custom &&
                 (!live.custom || (live.omr_preference == stored.omr_preference &&
                                   !memcmp(live.prefix, stored.prefix, sizeof(live.prefix))));
    if (match) {
        // A router or leader advertises medium when the preference is dynamic.
        int expected = stored.rio == DYNAMIC_RIO ? OT_ROUTE_PREFERENCE_MED : stored.rio;
        match = otBorderRoutingGetRouteInfoOptionPreference(ot) == expected &&
                lab_auto_ready() && lab_discovery_epoch() == epoch;
    }
    esp_openthread_lock_release();
    return match;
}

int boot_command(int argc, char **argv, bool automatic)
{
    struct profile p = { .version = VERSION, .rio = DYNAMIC_RIO };
    esp_err_t err;
    if (argc == 2) {
        err = read_profile(&p);
        if (err == ESP_ERR_NVS_NOT_FOUND) {
            puts("Next boot: idle");
            return 0;
        }
        if (err == ESP_OK) {
            printf("Next boot: automatic, OMR=%s RIO=%s (requires matching dataset)\n",
                   p.custom ? "custom" : "auto", (const char *[]){"low","med","high","auto"}[p.rio + 1]);
            return 0;
        }
    } else if (argc == 3 && !strcmp(argv[2], "check")) {
        bool match = check_profile(automatic);
        puts(match ? "boot_check=match" : "boot_check=unverified");
        return match ? 0 : 1;
    } else if (argc == 3 && !strcmp(argv[2], "off")) {
        err = write_profile(NULL);
    } else if (argc == 4 && !strcmp(argv[2], "save")) {
        if (!strcmp(argv[3], "low")) p.rio = -1;
        else if (!strcmp(argv[3], "med")) p.rio = 0;
        else if (!strcmp(argv[3], "high")) p.rio = 1;
        else if (strcmp(argv[3], "auto")) goto usage;
        if (!automatic || psa_crypto_init() != PSA_SUCCESS ||
            !esp_openthread_lock_acquire(pdMS_TO_TICKS(2000))) {
            puts("Start lab auto and wait for routing before saving.");
            return 1;
        }
        bool ok = capture(esp_openthread_get_instance(), &p);
        esp_openthread_lock_release();
        if (!ok) {
            puts("Wait for active automatic routing on the commissioned lab network.");
            return 1;
        }
        err = write_profile(&p);
    } else {
usage:
        puts("Usage: lab boot | boot check | boot off | boot save auto|low|med|high");
        return 1;
    }
    if (err != ESP_OK) {
        printf("Boot profile error: %s\n", esp_err_to_name(err));
        return 1;
    }
    puts("Next boot setting updated. Current routing unchanged.");
    return 0;
}

// Caller holds the OT lock. Only an intentional idle boot or successful
// Thread startup may pass the OTA boot-profile checkpoint.
static enum boot_result join_saved(otInstance *ot)
{
    uint8_t hash[32];
    if (!ot) return BOOT_FAILED;
    // The pinned stack also reports an uncommissioned dataset on a
    // settings read error. Recheck a negative while still holding the OT
    // lock. Contradictory reads cannot certify an intentional idle boot.
    if (!otDatasetIsCommissioned(ot))
        return otDatasetIsCommissioned(ot) ? BOOT_FAILED : BOOT_IDLE;
    if (fingerprint(ot, hash, false) != OT_ERROR_NONE) return BOOT_FAILED;
    if (memcmp(hash, saved.dataset_hash, sizeof(hash))) return BOOT_IDLE;
    // MLE restore can ignore a failed settings read. Commissioning and
    // fingerprint checks reread storage, but the name is live state. If
    // storage still matches this lab profile, a different live name is
    // evidence of a startup failure.
    if (!lab_name(ot)) return BOOT_FAILED;
    if (otIp6SetEnabled(ot, true) != OT_ERROR_NONE) return BOOT_FAILED;
    if (otThreadSetEnabled(ot, true) == OT_ERROR_NONE) return BOOT_JOINED;
    if (otIp6SetEnabled(ot, false) != OT_ERROR_NONE) puts("Could not disable Thread IPv6");
    return BOOT_FAILED;
}

enum boot_result boot_join(void)
{
    esp_err_t err = read_profile(&saved);
    if (err == ESP_ERR_NVS_NOT_FOUND) return BOOT_IDLE;
    if (err != ESP_OK || psa_crypto_init() != PSA_SUCCESS) {
        puts("Cannot validate boot profile. Staying idle.");
        return BOOT_FAILED;
    }
    if (!esp_openthread_lock_acquire(portMAX_DELAY)) return BOOT_FAILED;
    enum boot_result result = join_saved(esp_openthread_get_instance());
    esp_openthread_lock_release();
    if (result == BOOT_IDLE) puts("Dataset mismatch. Routing stays idle.");
    if (result == BOOT_FAILED) puts("Boot restore failed. Routing stays idle.");
    return result;
}

otError boot_apply(otInstance *ot)
{
    if (!matches_saved(ot, false)) return OT_ERROR_INVALID_STATE;
    otIp6Prefix omr = { .mLength = 64 };
    memcpy(omr.mPrefix.mFields.m8, saved.prefix, sizeof(saved.prefix));
    otError err = otBorderRoutingSetOmrConfig(ot, saved.custom ? OT_BORDER_ROUTING_OMR_CONFIG_CUSTOM :
                                             OT_BORDER_ROUTING_OMR_CONFIG_AUTO, &omr, saved.omr_preference);
    if (err != OT_ERROR_NONE) return err;
    if (saved.rio == DYNAMIC_RIO) otBorderRoutingClearRouteInfoOptionPreference(ot);
    else otBorderRoutingSetRouteInfoOptionPreference(ot, saved.rio);
    return OT_ERROR_NONE;
}
