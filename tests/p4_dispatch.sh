#!/usr/bin/env bash
# Compile the SDK's custom Spinel interface and HDLC with the cached USB driver.
set -euo pipefail
cd "$(dirname "$0")/.."
idf="${IDF_PATH:?Source ESP-IDF first}/components/openthread"
ot="$idf/openthread"
component=build-p4-router-project/managed_components/esp_thread_usb_rcp
python3 tools/p4_transport.py "$component"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{freertos,usb,driver,soc}
for h in sdkconfig esp_err esp_check esp_intr_alloc esp_log esp_timer esp_system esp_openthread \
         esp_openthread_transport esp_vfs_eventfd freertos/FreeRTOS freertos/stream_buffer \
         freertos/task usb/cdc_acm_host esp_openthread_types esp_ieee802154_types driver/uart soc/gpio_num; do
    echo '#include "stubs.h"' > "$tmp/$h.h"
done
# Keep the component's original mock CDC implementation. Redirect the
# driver's call site only so the test can observe the bytes at the CDC API.
cat > "$tmp/usb_rcp_transport.c" <<'EOF'
#define cdc_acm_host_data_tx_blocking dispatch_cdc_tx
#include_next "usb_rcp_transport.c"
#undef cdc_acm_host_data_tx_blocking
EOF
flags=(-D_DEFAULT_SOURCE -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -I"$tmp" -I"$component" -I"$component/tests" -Imain)
cc -std=c11 -Wall -Wextra -Werror "${flags[@]}" -I"$ot/include" -I"$ot/src" -c tests/p4_dispatch.c -o "$tmp/fixture.o"
flags+=(-I"$ot/include" -I"$ot/src" -I"$ot/src/core" -I"$ot/src/include"
        -DOPENTHREAD_SPINEL_CONFIG_COPROCESSOR_RESET_FAILURE_CALLBACK_ENABLE=1)
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/spinel/spinel.c" -o "$tmp/spinel.o"
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/platform/exit_code.c" -o "$tmp/exit.o"
c++ -std=c++17 -Wall -Wextra -Werror "${flags[@]}" -include tests/p4_dispatch/stubs.hpp \
    -I"$idf/private_include" -I"$idf/include" \
    -I"$ot/src/lib" -I"$ot/src/lib/hdlc" -I"$ot/src/lib/spinel" \
    "$idf/src/spinel/esp_radio_spinel_custom.cpp" "$ot/src/lib/hdlc/hdlc.cpp" \
    "$ot/src/lib/spinel/"{spinel_driver,logger}.cpp "$tmp/spinel.o" "$tmp/exit.o" \
    main/usb_notice.cpp tests/p4_dispatch.cpp "$tmp/fixture.o" -o "$tmp/dispatch"
"$tmp/dispatch" | tee "$tmp/success"
grep -Eq '^usb_timing boot=00000000000000cd tx_max_us=999000 tx_failures=0 tx_bytes=[1-9][0-9]*$' "$tmp/success"
"$tmp/dispatch" notice
"$tmp/dispatch" fresh
"$tmp/dispatch" tx-failure | tee "$tmp/failure"
grep -Fxq 'usb_timing boot=00000000000000ab tx_max_us=1000000 tx_failures=1 tx_bytes=0' "$tmp/failure"
for phase in tx rx; do
    status=0
    output=$("$tmp/dispatch" "startup-$phase-control" 2>&1) || status=$?
    [[ $status == 1 && "$output" == *"Init() at spinel_driver.cpp:"* ]] || {
        echo "Unexpected unguarded startup result: $status $output" >&2
        exit 1
    }
    "$tmp/dispatch" "startup-$phase"
done
# A CDC connection can remain ready while the first property query times
# out or reports an incompatible protocol. Exercise actual SDK fatal exits.
for phase in silent incompatible; do
    code=1
    site=Init
    if [[ $phase == incompatible ]]; then code=3; site=CheckSpinelVersion; fi
    status=0
    output=$("$tmp/dispatch" "startup-$phase-control" 2>&1) || status=$?
    [[ $status == "$code" && $output == *"$site() at spinel_driver.cpp:"* ]]
    output=$("$tmp/dispatch" "startup-$phase" 2>&1)
    [[ $output == *"$site() at spinel_driver.cpp:"*"PASS  supervised Spinel startup exit $code with CDC still open" ]]
    echo "PASS  supervised Spinel startup $phase with CDC still open"
done
for phase in before-query unrelated; do
    code=1
    if [[ $phase == unrelated ]]; then code=2; fi
    status=0
    output=$("$tmp/dispatch" "startup-$phase" 2>&1) || status=$?
    [[ $status == "$code" && -z $output ]]
done
echo "PASS  unrelated and pre-query fatal exits keep their SDK status"
status=0
result=$("$tmp/dispatch" silent) || status=$?
[[ $status == 1 && "$result" == "reopened but no fresh reset notification" ]]
echo "PASS  stale HDLC reset before disconnect cannot validate a silent reopened radio"

# Exercise another unplug after a successful reopen during native PHY restoration.
bash tests/p4_spinel_disconnect.sh
