#!/usr/bin/env bash
# Opt-in, radio-only Nexus comparison. All generated sources stay in the build tree.
set -euo pipefail
unset OPENBR_WEIGHT_PAYLOAD
unset OPENBR_WITHDRAW_TX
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
targets=(openbr-return-path openbr-weight-register openbr-weight-recovery openbr-weight-restart
         openbr-weight-policy-stock openbr-weight-policy openbr-weight-policy-last openbr-weight-policy-expired
         openbr-weight-policy-wire)
managers=(openbr-manager-loss openbr-manager-recovery openbr-manager-wire openbr-manager-wire-recovery)
cmake --build "$build" --target openbr-wire-checks "${targets[@]}" "${managers[@]}" openbr-manager-wire-contact
"$build/openbr-wire-checks"
OPENBR_WEIGHT_PAYLOAD=1232 "$build/openbr-wire-checks"
OPENBR_WEIGHT_PAYLOAD=small-first "$build/openbr-wire-checks"
OPENBR_WEIGHT_PAYLOAD=large-first "$build/openbr-wire-checks"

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
    if [[ "$target" != openbr-return-path && "$target" != openbr-weight-register && "$target" != openbr-weight-policy-stock ]]; then
        [[ $(grep -c '^notifier aborted ' "$log") == 1 ]]
    fi
done
grep -q '^weighted lwip release_ms=130154 first_id=130 last_id=131 wait_ms=1154$' "$build/openbr-weight-policy-wire.log"
grep -q '^weighted query_restart ' "$build/openbr-weight-restart.log"
grep -q '^weighted register_requested_ms=' "$build/openbr-weight-register.log"
# Compare the first, second and sixth reply times and the routing
# counters. Policy uses real Thread notifications and an assumed LAN.
for target in "${targets[@]}"; do
    grep -E '^weighted (arrival_ms|simulated)=' "$build/$target.log" > "$build/$target.metrics"
done
compare_metrics() {
    diff -u "$build/openbr-$1.metrics" "$build/openbr-$2.metrics"
}
compare_metrics return-path weight-register
compare_metrics return-path weight-policy-stock
compare_metrics weight-restart weight-policy
compare_metrics weight-recovery weight-policy-expired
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

# Use the real routing managers to distinguish favored prefixes from the
# publication visible to the peer. The wire targets also check both lwIP paths.
for target in "${managers[@]}"; do
    log="$build/$target.log"
    if ! "$build/$target" > "$log" 2>&1; then
        tail -30 "$log" >&2
        exit 1
    fi
    echo "$target"
    grep '^manager demote_ms=' "$log"
    grep '^manager local_ms=' "$log"
    grep -Fxq 'PASS  automatic manager leader loss' "$log"
    [[ $(grep -c '^manager reply=' "$log") == 6 ]]
    if [[ "$target" == *-wire* ]]; then
        grep -Fxq 'PASS  automatic manager wired ingress and six Ethernet replies' "$log"
        grep '^weighted lwip ' "$log"
    fi
    if [[ "$target" == *-recovery ]]; then
        [[ $(grep -c '^notifier aborted ' "$log") == 1 ]]
    fi
done
echo "PASS  automatic OMR selection, registration and leader recovery with both lwIP directions"
python3 tests/manager_sweep.py "$build"
python3 tests/manager_timeout.py "$build"
python3 tests/manager_isolation.py "$build"
python3 tests/manager_transit.py "$build"
python3 tests/manager_return.py "$build"
python3 tests/manager_retry.py "$build"
python3 tests/manager_withdraw.py "$build"
python3 tests/withdraw_payload.py "$build"
python3 tests/withdraw_payload.py "$build" --mixed
python3 tests/withdraw_tx.py "$build" 100
python3 tests/withdraw_wait.py "$build" 100
python3 tests/withdraw_four.py "$build" 100
python3 tests/withdraw_refresh.py "$build" 100
python3 tests/withdraw_refresh.py "$build" 100 --early
python3 tests/manager_second.py "$build"
python3 tests/manager_silence.py "$build"
python3 tests/manager_contact_test.py
python3 tests/manager_contact.py "$build"
python3 tests/manager_scan.py "$build"
python3 tests/manager_renumber.py "$build"
