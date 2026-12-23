#!/usr/bin/env bash
# Isolated Nexus experiment. No change to the board or stock publisher builds.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=build-ot-srp-retry
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
    -DOT_APP_CLI=OFF -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
    -DOPENBR_RADIO_ONLY=ON -DOT_PROJECT_CONFIG="$PWD/$build/nexus-radio.h" \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF \
    -DCMAKE_C_FLAGS=-DOPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST=0 \
    -DCMAKE_CXX_FLAGS=-DOPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST=0
cmake --build "$build" --target openbr-srp-handoff -j 6
python3 tests/srp_handoff.py "$build" --retry
