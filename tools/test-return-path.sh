#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-return
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOT_PROJECT_CONFIG="$ot/tests/nexus/openthread-core-nexus-config.h" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-return-path openbr-mlr
"$build/openbr-return-path" > "$build/return.log"
grep '^PASS  ' "$build/return.log"

# Separate processes reset all firmware singletons and the simulated clock.
mkdir -p "$build/seed-runs"
for seed in {1..100}; do
    log="$build/seed-runs/$seed.log"
    if ! OT_NEXUS_SEED="$seed" "$build/openbr-mlr" >"$log" 2>&1 ||
       ! grep -Fxq 'PASS  sleepy proxy registers with alternate primary and returns after failback' "$log" ||
       ! grep -Fxq 'PASS  automatic group drops queued traffic on OMR replacement and recovers after fresh registration' "$log"; then
        echo "Nexus MLR failure with OT_NEXUS_SEED=$seed" >&2
        cat "$log" >&2
        exit 1
    fi
done
grep '^PASS  ' "$build/seed-runs/1.log"
awk '
    /^(alternate|original) registration observed by / {
        count[$1]++
        if (count[$1] == 1 || $5 < low[$1]) low[$1] = $5
        if ($5 > high[$1]) high[$1] = $5
    }
    END {
        if (count["alternate"] != 100 || count["original"] != 100) exit 1
        printf "PASS  100 Nexus seeds, registration observed by %d-%d ms on alternate and %d-%d ms on return\n",
               low["alternate"], high["alternate"], low["original"], high["original"]
    }
' "$build"/seed-runs/{1..100}.log
