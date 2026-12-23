#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-return
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOT_PROJECT_CONFIG="$ot/tests/nexus/openthread-core-nexus-config.h" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-return-path
"$build/openbr-return-path" > "$build/return.log"
grep '^PASS  ' "$build/return.log"
