#!/usr/bin/env bash
# Keep P4-only dependencies, sdkconfig and component lock out of the UART builds.
set -euo pipefail
cd "$(dirname "$0")/.."
profile=p4-router
mdns=OFF
btmf=OFF
recovery=OFF
ota=OFF
ota_recovery=OFF
if [[ $# == 1 && $1 == --mdns ]]; then
    profile=p4-mdns
    mdns=ON
elif [[ $# == 1 && $1 == --btmf ]]; then
    profile=p4-btmf
    mdns=ON
    btmf=ON
elif [[ $# == 1 && $1 == --usb-recovery ]]; then
    profile=p4-recovery
    recovery=ON
elif [[ $# == 1 && $1 == --ota ]]; then
    profile=p4-ota
    ota=ON
elif [[ $# == 1 && $1 == --ota-recovery ]]; then
    profile=p4-ota-recovery
    ota=ON
    recovery=ON
    ota_recovery=ON
elif [[ $# != 0 ]]; then
    echo "Usage: tools/build-p4-usb.sh [--mdns|--btmf|--usb-recovery|--ota|--ota-recovery]" >&2
    exit 2
fi
tools/check-sdk.sh
# IDF can reuse the previous Git revision even after updating manifest_hash.
python3 tools/p4_transport.py
project="$PWD/build-$profile-project"
out="$PWD/build-$profile"
# Prune staged sources without touching cached managed_components.
rm -rf "$project/main" "$project/boards" "$project/partitions-ota.csv" "$project/sdkconfig.ota.defaults"
mkdir -p "$project/main" "$project/boards"
cp CMakeLists.txt partitions.csv "$project/"
if [[ $ota == ON ]]; then
    cp partitions-ota.csv sdkconfig.ota.defaults "$project/"
fi
cp main/*.{c,cpp,h} main/CMakeLists.txt "$project/main/"
cp experiments/p4-router/dependencies.esp32p4.lock "$project/"
cp experiments/p4-router/idf_component.yml "$project/main/"
if [[ $mdns == ON ]]; then
    cp boards/split_browse.cmake "$project/boards/"
fi
if [[ $btmf == ON ]]; then
    cp boards/btmf.cmake boards/btmf_udp.cmake boards/first_ra.cmake boards/echo_reply.cmake boards/echo_queue.cmake boards/frag_timeouts.cmake "$project/boards/"
fi
cp experiments/p4-router/p4.defaults "$project/boards/"
grep -vE '^CONFIG_(ESP_CONSOLE_USB_SERIAL_JTAG|OPENTHREAD_RADIO_SPINEL_UART|OPENTHREAD_TASK_SIZE|ETH_USE_SPI_ETHERNET|ETHERNET_SPI_)' sdkconfig.defaults > "$project/sdkconfig.defaults"
idf.py -C "$project" -B "$out" -DIDF_TARGET=esp32p4 -DLAB_BOARD=p4 -DLAB_SRP="$mdns" -DLAB_SRP_MDNS="$mdns" \
    -DLAB_BBR="$btmf" -DLAB_BTMF="$btmf" -DLAB_USB_RECOVERY="$recovery" -DLAB_OTA="$ota" -DLAB_FAST_NUD=OFF \
    -DLAB_OTA_RECOVERY="$ota_recovery" -DSDKCONFIG="$out/sdkconfig" build
cmp experiments/p4-router/dependencies.esp32p4.lock "$project/dependencies.esp32p4.lock"
python3 tools/p4_transport.py "$project/managed_components/esp_thread_usb_rcp"
verify_args=("$out")
if [[ $mdns == ON ]]; then
    verify_args+=(--require-mdns-interpose)
fi
python3 tools/verify.py "${verify_args[@]}"
