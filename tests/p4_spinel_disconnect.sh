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
flags=(-D_DEFAULT_SOURCE -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -I"$tmp" -I"$component" -I"$component/tests" -Imain)
cc -std=c11 -Wall -Wextra -Werror "${flags[@]}" -c tests/p4_spinel_disconnect.c -o "$tmp/fixture.o"
flags+=(-DOPENTHREAD_SPINEL_CONFIG_RCP_RESTORATION_MAX_COUNT=3
        -DOPENTHREAD_FTD=0 -DOPENTHREAD_MTD=0 -DOPENTHREAD_RADIO=0
        -I"$ot/include" -I"$ot/src" -I"$ot/src/core" -I"$ot/src/include"
        -DOPENTHREAD_SPINEL_CONFIG_COPROCESSOR_RESET_FAILURE_CALLBACK_ENABLE=1)
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/spinel/spinel.c" -o "$tmp/spinel.o"
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/platform/exit_code.c" -o "$tmp/exit.o"
c++ -std=c++17 -Wall -Wextra -Werror "${flags[@]}" -include tests/p4_dispatch/stubs.hpp \
    -I"$idf/private_include" -I"$idf/include" \
    -I"$ot/src/lib" -I"$ot/src/lib/hdlc" -I"$ot/src/lib/spinel" \
    "$idf/src/spinel/esp_radio_spinel_custom.cpp" "$ot/src/lib/hdlc/hdlc.cpp" \
    "$ot/src/lib/spinel/"{spinel_driver,radio_spinel,spinel_helper,logger}.cpp "$tmp/spinel.o" "$tmp/exit.o" \
    tests/p4_spinel_disconnect.cpp "$tmp/fixture.o" -o "$tmp/dispatch"
"$tmp/dispatch" healthy
"$tmp/dispatch" reset
status=0
output=$("$tmp/dispatch" unguarded 2>&1) || status=$?
[[ $status == 1 && "$output" == *"RecoverFromRcpFailure() at radio_spinel.cpp:"* ]]
echo "PASS  unguarded second unplug reaches pinned Spinel fatal exit"
"$tmp/dispatch" restore
