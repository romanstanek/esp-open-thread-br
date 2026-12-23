#!/usr/bin/env bash
# Opt-in, radio-only Nexus comparison. All generated sources stay in the build tree.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build="$PWD/build-ot-weight-recovery"
config=nexus-radio.h
timers=OFF
expected=140
if [[ $# == 1 && $1 == --board-timers ]]; then
    config=board-timers.h
    timers=ON
    expected=148
    build="$build-board"
elif [[ $# != 0 ]]; then
    echo "Usage: tools/test-weight-recovery.sh [--board-timers]" >&2
    exit 2
fi
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOPENBR_WEIGHT_BOARD_TIMERS="$timers" -DOPENBR_RADIO_ONLY=ON -DOT_PROJECT_CONFIG="$build/$config" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tools/weight-recovery.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
targets=(openbr-return-path openbr-weight-register openbr-weight-recovery openbr-weight-restart)
cmake --build "$build" --target "${targets[@]}"

# The existing return-path controls use Nexus's deterministic default seed.
unset OT_NEXUS_SEED
for target in "${targets[@]}"; do
    log="$build/$target.log"
    if ! "$build/$target" > "$log" 2>&1; then
        tail -30 "$log" >&2
        exit 1
    fi
    echo "$target"
    grep '^weighted ' "$log"
    grep -E '^(PASS  |first_reply=|promotion_ms=)' "$log" > "$log.controls"
    if [[ "$target" != openbr-return-path ]]; then
        diff -u "$build/openbr-return-path.log.controls" "$log.controls"
    fi
    if [[ "$target" == openbr-weight-recovery || "$target" == openbr-weight-restart ]]; then
        [[ $(grep -c '^notifier aborted ' "$log") == 1 ]]
    fi
done
grep -q '^weighted query_restart ' "$build/openbr-weight-restart.log"
grep -q '^weighted register_requested_ms=' "$build/openbr-weight-register.log"
for mode in return-path weight-register; do
    grep -E '^weighted (arrival_ms|simulated)=' "$build/openbr-$mode.log" > "$build/$mode.metrics"
done
diff -u "$build/return-path.metrics" "$build/weight-register.metrics"
awk -v expected="$expected" '
    /^weighted simulated=/ {
        n++
        for (i = 2; i <= NF; ++i) {
            split($i, pair, "=")
            values[n, pair[1]] = pair[2]
        }
    }
    END {
        if (n != 3 || values[1,"first_reply"] != 169 || values[2,"first_reply"] != expected ||
            values[3,"first_reply"] != 130 || values[2,"registered_ms"] >= values[1,"registered_ms"] ||
            values[2,"registered_ms"] != values[3,"registered_ms"] ||
            values[2,"selected_ms"] != values[3,"selected_ms"]) exit 1
        for (j = 2; j <= n; j++)
            if (values[j,"elected_ms"] != values[1,"elected_ms"] ||
                values[j,"peer_child_ms"] != values[1,"peer_child_ms"]) exit 1
    }
' "$build/openbr-return-path.log" "$build/openbr-weight-recovery.log" "$build/openbr-weight-restart.log"
echo "PASS  matched registration and query recovery with unchanged equal-weight control"
