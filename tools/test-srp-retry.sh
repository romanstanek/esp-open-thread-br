#!/usr/bin/env bash
# Isolated Nexus experiment. No change to the board or stock publisher builds.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
if (( $# > 1 )) || [[ $# == 1 && $1 != --leases && $1 != --edits ]]; then
    echo "Usage: tools/test-srp-retry.sh [--leases|--edits]" >&2
    exit 2
fi
configure() {
    local build=$1
    shift
    cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=nexus -DOT_THREAD_VERSION=1.4 \
        -DOT_APP_CLI=OFF -DOT_PING_SENDER=ON -DOT_APP_NCP=OFF -DOT_APP_RCP=OFF -DOT_NEXUS_BUILD_TESTS=OFF \
        -DOPENBR_RADIO_ONLY=ON -DOT_PROJECT_CONFIG="$PWD/$build/nexus-radio.h" \
        -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/return_path.cmake" -DOT_COMPILE_WARNING_AS_ERROR=OFF \
        "$@"
    cmake --build "$build" --target openbr-srp-handoff -j 6
}
build=build-ot-srp-retry
configure "$build" \
    -DCMAKE_C_FLAGS=-DOPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST=0 \
    -DCMAKE_CXX_FLAGS=-DOPENTHREAD_CONFIG_SRP_CLIENT_DISALLOW_SERVER_SWITCH_WITH_REGISTERED_HOST=0
if [[ ${1-} == --edits ]]; then
    configure build-ot-radio
    python3 tests/srp_edit_retry.py build-ot-radio "$build" --seeds 100
    python3 tests/srp_edit_return.py build-ot-radio "$build" --seeds 100
    python3 tests/srp_edit_expiry.py build-ot-radio "$build" --seeds 100
    python3 tests/srp_edit_goodbye.py build-ot-radio "$build" --seeds 100
    python3 tests/srp_reclaim.py build-ot-radio "$build" --sweep
elif [[ $# == 1 ]]; then
    configure build-ot-radio
    python3 tests/srp_lease_measurements.py
    python3 tests/srp_lease.py build-ot-radio "$build"
else
    python3 tests/srp_handoff.py "$build" --retry
fi
