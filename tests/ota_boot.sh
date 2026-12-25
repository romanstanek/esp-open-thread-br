#!/usr/bin/env bash
# Compile the pinned SDK's OTA decisions against two RAM sectors.
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# )) && [[ $# != 3 || $1 != --retained ]]; then
    echo "Usage: tests/ota_boot.sh [--retained FIRST_CHECKOUT SECOND_CHECKOUT]" >&2
    exit 2
fi
retained=("${@:2}")
sdk="${IDF_PATH:?Source ESP-IDF first}/components"
bs="$sdk/bootloader_support"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# The harness supplies platform types and links the actual SDK functions.
touch "$tmp"/{esp_err,esp_types,esp_ota_ops}.h
python3 tests/ota_sdk.py "$bs/src/bootloader_common_loader.c" \
    bootloader_common_ota_select_crc bootloader_common_ota_select_invalid \
    bootloader_common_ota_select_valid bootloader_common_select_otadata \
    bootloader_common_get_active_otadata >"$tmp/ota_common.inc"
python3 tests/ota_sdk.py "$bs/src/bootloader_utility.c" \
    bootloader_common_read_otadata write_otadata bootloader_utility_get_selected_boot_partition \
    set_actual_ota_seq >"$tmp/ota_boot.inc"
python3 tests/ota_sdk.py "$sdk/app_update/esp_ota_ops.c" \
    is_ota_partition read_otadata image_validate set_new_state_otadata rewrite_ota_seq \
    compute_ota_seq_for_target_slot esp_ota_get_app_partition_count esp_rewrite_ota_data \
    find_default_boot_partition esp_ota_get_boot_partition esp_ota_get_next_update_partition \
    esp_ota_check_rollback_is_possible esp_ota_current_ota_is_workable \
    esp_ota_mark_app_valid_cancel_rollback esp_ota_mark_app_invalid_rollback \
    esp_ota_mark_app_invalid_rollback_and_reboot esp_ota_get_state_partition >"$tmp/ota_app.inc"
run_selection_tests() {
    local scenarios=(confirm reject timeout interrupted erase write reject-erase reject-write
                     boot-erase double-erase boot-write abort-erase corrupt lost-write persisted-error no-fallback
                     pending-alternate new-alternate late-pending spinel-restore
                     boot-failed restore-task radio-not-ready radio-timeout late-checkpoint)
    local profile=$1
    shift
    if [[ $profile != uart ]]; then scenarios+=(usb-late-fault); fi
    if [[ $profile == recovery ]]; then scenarios+=(usb-reopen); fi
    cc "$@" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -fsanitize=address,undefined \
        -fno-sanitize-recover=all -I"$tmp" -Itests/trial -Itests/platform -I"$bs/include" \
        -I"$sdk/openthread/openthread/include" tests/ota_boot.c -lz -o "$tmp/test"
    for slot in 0 1; do
        for scenario in "${scenarios[@]}"; do
            "$tmp/test" "$slot" "$scenario" 0
            "$tmp/test" "$slot" "$scenario" 1
        done
    done
    python3 -E tests/ota_result.py "$tmp/test" "$profile" ${retained[@]+"${retained[@]}"}
}
run_selection_tests uart
run_selection_tests usb -DLAB_OTA=1 -DCONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM=1
run_selection_tests recovery -DLAB_OTA=1 -DLAB_USB_RECOVERY=1 -DCONFIG_OPENTHREAD_RADIO_SPINEL_CUSTOM=1
