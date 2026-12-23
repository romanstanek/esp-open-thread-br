#!/usr/bin/env bash
# Inspect real OpenThread mesh queue entries before running radio tasklets.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-mpl
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/mpl.cmake" \
    -DOT_BORDER_ROUTER=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF
cmake --build "$build" --target openbr-mpl
"$build/openbr-mpl"
