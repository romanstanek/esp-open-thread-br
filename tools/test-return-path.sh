#!/usr/bin/env bash
# Parse the entire suite before starting the long seed sweeps, as in test.sh.
{
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-return
config="$ot/tests/nexus/openthread-core-nexus-config.h"
radio=OFF
if [[ $# == 1 && $1 == --radio-only ]]; then
    build=build-ot-radio
    config="$PWD/$build/nexus-radio.h"
    radio=ON
elif [[ $# != 0 ]]; then
    echo "Usage: tools/test-return-path.sh [--radio-only]" >&2
    exit 2
fi
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_PING_SENDER=ON -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOPENBR_RADIO_ONLY="$radio" -DOT_PROJECT_CONFIG="$config" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-echo-metrics openbr-return-path openbr-relay-trace openbr-renumber openbr-mlr openbr-srp-handoff openbr-srp-stock openbr-srp-split
"$build/openbr-echo-metrics" > "$build/echo-metrics.log"
grep '^PASS  ' "$build/echo-metrics.log"
OT_NEXUS_SEED=1 "$build/openbr-echo-metrics" --host-echo > "$build/host-echo.log"
grep -Fx 'PASS  locator-only OpenThread echo and simulated host response' "$build/host-echo.log"
python3 tests/host_echo_lwip.py "$build" --seeds 5
python3 tests/echo_alarm.py "$build"
python3 tests/esp_echo_queue.py "$build" --seeds 5
cc -std=c11 -UNDEBUG -Wall -Wextra -Werror -Wno-unused-parameter -fsanitize=address,undefined \
    -fno-sanitize-recover=all -I"$build" tests/echo_queue_faults.c -o "$build/echo-queue-faults"
"$build/echo-queue-faults"
python3 tests/echo_timing_replay.py
echo_seeds=(1 4 16 30 87)
for seed in "${echo_seeds[@]}"; do
    for mode in immediate deadline settled; do
        OT_NEXUS_SEED="$seed" "$build/openbr-echo-metrics" --"$mode" >"$build/echo-$mode-$seed.log"
        grep -Fx 'PASS  echo deadline sweep in both directions' "$build/echo-$mode-$seed.log"
    done
    # Pinned controls for both timer orderings and a missing callback
    # without an accompanying MAC security error.
    if [[ $seed == 1 ]]; then
        grep '^missing delay_us=994500 child_to_router=1 unknown=1$' "$build/echo-deadline-$seed.log"
    elif [[ $seed == 30 ]]; then
        grep -E '^deadline from=A .* tied=6 credited_at_tie=1 ' "$build/echo-deadline-$seed.log"
    elif [[ $seed == 87 ]]; then
        grep '^reorder delayed=request rx_security_errors=0 ' "$build/echo-deadline-$seed.log"
    fi
    OT_NEXUS_SEED="$seed" "$build/openbr-echo-metrics" --loss >"$build/echo-loss-$seed.log"
    grep -Fx 'PASS  both mesh directions distinguish dropped requests, dropped replies and late replies' "$build/echo-loss-$seed.log"
    python3 tests/echo_timing.py "$build/echo-loss-$seed.log"
done
python3 tests/echo_promotion.py "$build" --prefix echo- --require-promotion --seed-list "${echo_seeds[@]}"
python3 tests/echo_promotion_replay.py "$build"
python3 tests/echo_fixed.py "$build"
python3 tests/echo_boundary.py "$build"
python3 tests/echo_edge.py "$build"
python3 tests/echo_dispatch.py "$build"
"$build/openbr-return-path" > "$build/return.log"
grep '^PASS  ' "$build/return.log"
python3 tests/relay_restore.py "$build"
python3 tests/relay_steer.py "$build"
python3 tests/relay_timing.py "$build"
python3 tests/relay_stream.py "$build"
python3 -B tests/relay_duration.py "$build"
python3 tests/relay_neighbor.py "$build"
python3 tests/demotion_controls.py "$build"
python3 tests/cancel_loss.py "$build"
python3 tests/paired_return.py "$build"

python3 tests/renumber_wired_packets.py
python3 tests/renumber_second_packets.py
python3 tests/renumber_report_packets.py
python3 tests/renumber_second_routes_packets.py
if [[ $radio == ON ]]; then
    cmake --build "$build" --target openbr-stop-path openbr-wired-echo
    python3 -B tests/wired_echo.py "$build"
    python3 tests/mesh_load.py "$build"
    python3 -B tests/paired_mtu.py "$build"
    python3 -B tests/paired_mtu_wire.py "$build"
    python3 tests/mesh_load.py "$build" --crossover
    python3 -B tests/nexus_interval.py "$build"
    python3 -B tests/nexus_fragments.py "$build" >"$build/fragments.log"
    tail -1 "$build/fragments.log"
    python3 tests/mesh_cut.py "$build"
    python3 tests/mesh_monitor.py "$build"
    python3 tests/mesh_witness.py "$build"
    python3 tests/mesh_retry.py "$build"
    python3 tests/mesh_retry.py "$build" --spacing
    python3 tests/mesh_retry.py "$build" --followup
    python3 tests/mesh_retry.py "$build" --confirm
    python3 tests/mesh_retry.py "$build" --lan
    python3 tests/mesh_retry.py "$build" --host
    python3 tests/mesh_retry.py "$build" --host-confirm
    python3 tests/mesh_retry.py "$build" --cadence
    python3 tests/mesh_retry.py "$build" --gap
    python3 -B tests/mesh_healthy.py "$build"
    python3 -B tests/mesh_healthy_replay.py "$build"
    python3 tests/mesh_retry.py "$build" --stagger
    python3 tests/mesh_retry.py "$build" --gated
    python3 -B tests/mesh_retry_replay.py "$build"
    python3 tests/mesh_restore.py "$build"
    python3 tests/mesh_deadlines.py "$build"
    python3 tests/cable_polls.py "$build"
    python3 tests/cable_polls.py "$build" --phases
    python3 tests/cable_takeover.py "$build"
    python3 tests/stop_path.py "$build"
    python3 tests/first_rio.py "$build"
    python3 tests/rio_retire.py "$build"
    python3 tests/rio_retire_negative.py "$build"
    python3 tests/stop_controls.py "$build"
    python3 tests/stop_wire.py "$build"
    python3 tests/renumber_restore_packets.py
    python3 tests/renumber_cut_nexus.py "$build/openbr-renumber"
    # Seed 9 delivers a valid echo within the send millisecond.
    python3 tests/renumber_restore.py "$build/openbr-renumber" --seeds 9
    python3 tests/renumber_restore.py "$build/openbr-renumber" --overlap
    python3 tests/renumber_restore.py "$build/openbr-renumber" --wired
    python3 tests/renumber_restore.py "$build/openbr-renumber" --compare
    python3 tests/renumber_restore.py "$build/openbr-renumber" --second-cut
    python3 tests/renumber_restore.py "$build/openbr-renumber" --probe-gap --seeds 5
    python3 tests/renumber_poll.py "$build/openbr-renumber" --seeds 2
    python3 tests/renumber_bounded.py "$build/openbr-renumber" --seeds 2
    python3 tests/renumber_bounded.py "$build/openbr-renumber" --reports --seeds 3
else
    python3 tests/renumber_cut_nexus.py "$build/openbr-renumber" --trel
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel --overlap
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel --wired
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel --compare
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel --second-cut
    python3 tests/renumber_restore.py "$build/openbr-renumber" --trel --probe-gap --seeds 5
    python3 tests/renumber_poll.py "$build/openbr-renumber" --trel --seeds 2
    python3 tests/renumber_bounded.py "$build/openbr-renumber" --trel --seeds 2
    # Seed 34 is the first equal-preference TREL miss at one-second polling.
    python3 tests/renumber_bounded.py "$build/openbr-renumber" --trel --reports --seeds 34
fi

python3 tests/renumber.py "$build" "$@"
python3 tests/bmlr_wire.py "$build/openbr-mlr"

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
python3 tests/mlr_phase_replay.py
python3 tests/mlr_phase.py "$build"
python3 tests/mlr_cadence.py "$build"
python3 tests/matter_mlr.py "$build"
python3 tests/matter_outage.py "$build"
python3 tests/srp_return_measurements.py
python3 tests/srp_pending.py "$build"
if [[ $radio == ON ]]; then python3 tests/srp_reclaim.py "$build"; fi
python3 tests/srp_handoff.py "$build"
python3 tests/srp_grant_age.py "$build" --seeds 5
python3 tests/srp_grant_age_controls.py "$build"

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
for variant in bounded takeover expiry; do
    directory="$build/split-$variant"
    mkdir -p "$directory"
    if [[ "$variant" == bounded ]]; then
        option=--bounded-lease
        marker='PASS  split renewal and sustained absence after explicit lamp removal'
    elif [[ "$variant" == takeover ]]; then
        option=--split-takeover
        marker='PASS  lamp joins desk on survivor and withdraws independently after gateway return'
    else
        option=--takeover-expiry
        marker='PASS  silent lamp expires on survivor while desk renews after gateway return'
    fi
    for seed in {1..100}; do
        log="$directory/$seed.log"
        if ! OT_NEXUS_SEED="$seed" "$build/openbr-srp-split" "$option" >"$log" 2>&1 ||
           ! grep -Fxq "$marker" "$log"; then
            echo "Split $variant failure with OT_NEXUS_SEED=$seed" >&2
            tail -10 "$log" >&2
            exit 1
        fi
    done
    echo "$marker (100 seeds)"
done
python3 tests/split_expiry.py "$build"
python3 tests/split_capture.py "$build"
exit
}
