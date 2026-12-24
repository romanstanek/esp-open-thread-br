#!/usr/bin/env bash
# Compare the ESP address query timers in a separate radio-only Nexus build.
{
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
# Reuse the digest-checked radio-only timer configuration. The renumber
# executable links the stock OT library, without the weight trial overrides.
build="$PWD/build-ot-weight-recovery-board"
for dir in build-btmf-{s3,waveshare,mp10} build-p4-btmf; do
    for setting in 'TIMEOUT 3' 'RETRY_DELAY 15' 'MAX_RETRY_DELAY 120'; do
        grep -Fxq "#define CONFIG_OPENTHREAD_ADDRESS_QUERY_$setting" "$dir/config/sdkconfig.h" || {
            echo "Check address query settings in $dir" >&2
            exit 1
        }
    done
done
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOPENBR_WEIGHT_BOARD_TIMERS=ON -DOPENBR_RADIO_ONLY=ON -DOT_PROJECT_CONFIG="$build/board-timers.h" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tools/weight-recovery.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-renumber --parallel 4
python3 tests/renumber_bounded.py "$build/openbr-renumber" --board-timers --seeds 2
python3 tests/renumber_bounded.py "$build/openbr-renumber" --board-timers --reports --seeds 3
python3 tests/cable_takeover.py "$build" --board-timers "$@"
exit
}
