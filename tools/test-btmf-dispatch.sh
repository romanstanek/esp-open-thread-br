#!/usr/bin/env bash
# Link the same adapted UDP implementation as the optional BTMF firmware.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-btmf
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/btmf_dispatch.cmake" \
    -DCMAKE_C_FLAGS=-DOPENTHREAD_CONFIG_PLATFORM_UDP_ENABLE=1 \
    -DCMAKE_CXX_FLAGS=-DOPENTHREAD_CONFIG_PLATFORM_UDP_ENABLE=1 \
    -DOT_BORDER_ROUTER=ON -DOT_BACKBONE_ROUTER=ON -DOT_BACKBONE_ROUTER_MULTICAST_ROUTING=ON \
    -DOT_MLR=ON -DOT_SERVICE=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-btmf-dispatch openbr-btmf-stack openbr-group-stack
"$build/openbr-btmf-dispatch" | tee "$build/dispatch.log"
grep -Fxq 'PASS  Backbone TMF uses platform UDP while ordinary sockets stay internal' "$build/dispatch.log"
"$build/openbr-btmf-stack" | tee "$build/stack.log"
grep -Fxq 'btmf requested=1 prepared=1 owned=1 subscribed=1 tx=2 rx=2 drops=0' "$build/stack.log"
"$build/openbr-group-stack"
