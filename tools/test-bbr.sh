#!/usr/bin/env bash
# Isolate the Backbone Router feature flags from firmware and SRP simulations.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=${LAB_BBR_BUILD:-build-ot-bbr}
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/bbr.cmake" \
    -DOT_BORDER_ROUTER=ON -DOT_BACKBONE_ROUTER=ON -DOT_BACKBONE_ROUTER_MULTICAST_ROUTING=ON \
    -DOT_MLR=ON -DOT_SERVICE=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-bbr ot-test-multicast_listeners_table
"$build/tests/unit/ot-test-multicast_listeners_table" > "$build/table.log"
grep -Fxq 'All tests passed.' "$build/table.log"
"$build/openbr-bbr" | tee "$build/observer.log"
grep -Fxq 'PASS  OpenThread BBR subscriptions, silent renewal, expiry and role loss' "$build/observer.log"
grep -Fxq 'PASS  simulated BBR and MLDv2 gate UDP in both directions across detach, expiry and silence' "$build/observer.log"
grep -Fxq 'PASS  BBR mailbox rejects late tables and recovers after demotion, expiry and overflow' "$build/observer.log"
