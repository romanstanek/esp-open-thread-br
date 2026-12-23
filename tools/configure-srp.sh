#!/usr/bin/env bash
# Native simulation only. The proxy test supplies its own fake DNS-SD platform.
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
build=${LAB_SRP_BUILD:-build-ot-srp}
selection=-DOPENTHREAD_CONFIG_PLATFORM_DNSSD_ALLOW_RUN_TIME_SELECTION=1
# INFO logs put the SRP client's actual tx jitter draws in the saved traces.
# Logging draws no random numbers and simulated time does not depend on it.
cmake -S "$ot" -B "$build" -G Ninja -DOT_PLATFORM=simulation -DOT_LOG_LEVEL=INFO \
    -DCMAKE_PROJECT_openthread_INCLUDE="$PWD/tests/srp_lifecycle.cmake" \
    -DOT_BORDER_ROUTER=ON -DOT_BORDER_ROUTING=ON -DOT_COMPILE_WARNING_AS_ERROR=OFF \
    -DOT_SERVICE=ON -DOT_SRP_SERVER=ON -DOT_SRP_CLIENT=ON -DOT_ECDSA=ON -DOT_SRP_ADV_PROXY=ON \
    -DOT_DNS_CLIENT=ON -DOT_DNSSD_SERVER=ON -DOT_DNSSD_DISCOVERY_PROXY=ON \
    -DOT_MDNS=ON -DOT_PLATFORM_DNSSD=ON \
    -DCMAKE_C_FLAGS="$selection" -DCMAKE_CXX_FLAGS="$selection"
