#!/usr/bin/env bash
# Exercise upstream with its simulated platform, independently of the ESP port.
set -euo pipefail
IDF_PATH=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
export IDF_PATH
cd "$(dirname "$0")/.."
ot="$IDF_PATH/components/openthread/openthread"
build=build-ot-unit
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DOT_BORDER_ROUTER=ON -DOT_BORDER_ROUTING=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target ot-test-routing_manager
"$build/tests/unit/ot-test-routing_manager" > "$build/routing.log"
# The upstream binary exits successfully even when its tests are compiled out.
grep -Fx 'All tests passed' "$build/routing.log"
