#!/usr/bin/env bash
# Requires the cached, verified P4 component. Never fetch dependencies.
set -euo pipefail
cd "$(dirname "$0")/.."
component=build-p4-router-project/managed_components/esp_thread_usb_rcp
python3 tools/p4_transport.py "$component"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{freertos,usb}
for h in sdkconfig esp_err esp_check esp_intr_alloc esp_log esp_timer esp_system esp_openthread \
         esp_openthread_transport esp_vfs_eventfd freertos/FreeRTOS freertos/stream_buffer \
         freertos/task usb/cdc_acm_host; do
    echo '#include "stubs.h"' > "$tmp/$h.h"
done
build_recovery() {
cc "$@" -D_DEFAULT_SOURCE -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined \
   -fno-sanitize-recover=all -I"$component" -I"$component/tests" -I"$tmp" -Imain \
   tests/p4_recovery.c -o "$tmp/recovery"
}
build_recovery
"$tmp/recovery" > "$tmp/status"
diff -u - "$tmp/status" <<'STATUS'
usb ready=1 fault=0 halted=0 disconnects=0 errors=0 overflows=0 tx_failures=0 attempts=0 reopens=0 restore_requests=0
usb ready=0 fault=1 halted=0 disconnects=1 errors=0 overflows=0 tx_failures=0 attempts=0 reopens=0 restore_requests=0
usb ready=1 fault=0 halted=0 disconnects=1 errors=0 overflows=0 tx_failures=0 attempts=3 reopens=1 restore_requests=0
usb ready=1 fault=0 halted=0 disconnects=1 errors=0 overflows=0 tx_failures=0 attempts=3 reopens=1 restore_requests=1
usb ready=0 fault=1 halted=1 disconnects=2 errors=0 overflows=0 tx_failures=0 attempts=8 reopens=1 restore_requests=1
STATUS
echo "PASS  P4 USB disconnect, stale RX purge, reopen, restoration request and retry exhaustion"
mixed=(mixed-busy mixed-fault mixed-initial mixed-cancel)
for scenario in delayed halted incompatible gate unsampled blocked fault cancel radio silent query unplug "${mixed[@]}"; do
    "$tmp/recovery" "$scenario"
done
echo "PASS  P4 USB simulated watchdog grace, blocked owner, health recovery and observation mode"
build_recovery -DLAB_OTA=1
for scenario in delayed halted incompatible gate "${mixed[@]}"; do
    "$tmp/recovery" "$scenario"
done
echo "PASS  P4 USB incompatible radio parks for supervised restart and respects OTA validation"
echo "PASS  P4 USB initial CDC wait, retryable setup loss and supervised host halt"
echo "PASS  P4 USB supervisor withheld until validation and granted a fresh restart interval"
echo "PASS  P4 USB mixed fault and busy samples keep the first deadline until healthy"
