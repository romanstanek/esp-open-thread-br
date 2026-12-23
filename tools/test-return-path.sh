#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-return
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOT_PROJECT_CONFIG="$ot/tests/nexus/openthread-core-nexus-config.h" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-return-path openbr-renumber openbr-mlr openbr-srp-handoff openbr-srp-stock openbr-srp-split
"$build/openbr-return-path" > "$build/return.log"
grep '^PASS  ' "$build/return.log"

mkdir -p "$build/renumber"
for seed in {1..100}; do
    log="$build/renumber/$seed.log"
    if ! OT_NEXUS_SEED="$seed" "$build/openbr-renumber" >"$log" 2>&1 ||
       ! grep -Fxq 'PASS  two border routers replace the OMR, withdraw RIOs and renumber a sleepy child' "$log" ||
       ! grep -Fxq 'PASS  sleepy child answers both OMR addresses during overlap and only the new address after expiry' "$log"; then
        echo "Nexus renumbering failure with OT_NEXUS_SEED=$seed" >&2
        cat "$log" >&2
        exit 1
    fi
done
grep '^PASS  ' "$build/renumber/1.log"
awk '
    /^renumber ms / {
        for (i = 3; i <= NF; i++) {
            split($i, f, "=")
            key = f[1]
            value = f[2] + 0
            if (!seen[key] || value < low[key]) low[key] = value
            if (!seen[key] || value > high[key]) high[key] = value
            seen[key]++
        }
    }
    END {
        n = split("withdrawal new_rio old_rio_low old_rio_zero new_slaac old_slaac_low old_slaac_gone", keys)
        for (i = 1; i <= n; i++) {
            key = keys[i]
            if (seen[key] != 100) exit 1
            printf "PASS  100 Nexus seeds, %s at %d-%d ms after stop\n", key, low[key], high[key]
        }
    }
' "$build"/renumber/{1..100}.log

# Separate processes reset all firmware singletons and the simulated clock.
mkdir -p "$build/seed-runs"
for seed in {1..100}; do
    log="$build/seed-runs/$seed.log"
    if ! OT_NEXUS_SEED="$seed" "$build/openbr-mlr" >"$log" 2>&1 ||
       ! grep -Fxq 'PASS  sleepy proxy registers with alternate primary and returns after failback' "$log" ||
       ! grep -Fxq 'PASS  six wired probes reach awake and sleepy subscribers twice each and skip the control' "$log" || \
       ! grep -Fxq 'PASS  standby expires with a queued packet while the primary and listener stay live' "$log" ||
       ! grep -Fxq 'PASS  automatic group drops queued traffic on OMR replacement and recovers after fresh registration' "$log"; then
        echo "Nexus MLR failure with OT_NEXUS_SEED=$seed" >&2
        cat "$log" >&2
        exit 1
    fi
done
grep '^PASS  ' "$build/seed-runs/1.log"
awk '
    /^standby joined by / {
        joined++
        if (joined == 1 || $4 < first) first = $4
        if ($4 > last) last = $4
    }
    /^standby delivered by / {
        delivered++
        if (delivered == 1 || $4 < fast) fast = $4
        if ($4 > slow) slow = $4
    }
    /^(alternate|original) registration observed by / {
        count[$1]++
        if (count[$1] == 1 || $5 < low[$1]) low[$1] = $5
        if ($5 > high[$1]) high[$1] = $5
    }
    END {
        if (count["alternate"] != 100 || count["original"] != 100 || joined != 100 || delivered != 100) exit 1
        printf "PASS  100 Nexus seeds, sleepy child received by %d-%d ms after withdrawal\n", fast, slow
        printf "PASS  100 Nexus seeds, standby joined Ethernet by %d-%d ms after withdrawal\n", first, last
        printf "PASS  100 Nexus seeds, registration observed by %d-%d ms on alternate and %d-%d ms on return\n",
               low["alternate"], high["alternate"], low["original"], high["original"]
    }
' "$build"/seed-runs/{1..100}.log

# Match the same power cuts with one and two probing neighbors. Require
# expiry, power return and the healthy and one-way radio controls.
python3 tests/mlr_recovery.py "$build"
python3 tests/srp_handoff.py "$build"

# Compare the same devices and traffic with the SDK responder and with
# the opt-in native mDNS responder used on the four candidate builds.
for variant in stock split; do
    directory="$build/$variant-browse"
    mkdir -p "$directory"
    if [[ "$variant" == stock ]]; then
        marker='PASS  pinned Thread browsers see only their local registration'
    else
        marker='PASS  split registrations merge on both routers and withdrawals clear remote answers'
    fi
    for seed in {1..100}; do
        log="$directory/$seed.log"
        if ! OT_NEXUS_SEED="$seed" "$build/openbr-srp-$variant" >"$log" 2>&1 ||
           ! grep -Fxq "$marker" "$log"; then
            echo "Nexus $variant browse failure with OT_NEXUS_SEED=$seed" >&2
            cat "$log" >&2
            exit 1
        fi
    done
    echo "$marker (100 seeds)"
done
