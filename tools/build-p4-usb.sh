#!/usr/bin/env bash
# Keep P4-only dependencies, sdkconfig and component lock out of the UART builds.
set -euo pipefail
cd "$(dirname "$0")/.."
tools/check-sdk.sh
# IDF can reuse the previous Git revision even after updating manifest_hash.
python3 - experiments/p4-router <<'PYTHON'
import re
import sys
from pathlib import Path
import yaml

root = Path(sys.argv[1])
name = "esp_thread_usb_rcp"
dep = yaml.safe_load((root / "idf_component.yml").read_text())["dependencies"][name]
lock = yaml.safe_load((root / "dependencies.esp32p4.lock").read_text())["dependencies"][name]
if (not re.fullmatch("[0-9a-f]{40}", dep["version"]) or lock["version"] != dep["version"]
        or lock["source"]["git"] != dep["git"]):
    raise SystemExit("USB transport pin mismatch. Regenerate the P4 lock from a clean project.")
PYTHON
project="$PWD/build-p4-router-project"
out="$PWD/build-p4-router"
mkdir -p "$project/main" "$project/boards"
cp CMakeLists.txt partitions.csv "$project/"
cp main/*.{c,cpp,h} main/CMakeLists.txt "$project/main/"
cp experiments/p4-router/dependencies.esp32p4.lock "$project/"
cp experiments/p4-router/idf_component.yml "$project/main/"
cp experiments/p4-router/p4.defaults "$project/boards/"
grep -vE '^CONFIG_(ESP_CONSOLE_USB_SERIAL_JTAG|OPENTHREAD_RADIO_SPINEL_UART|OPENTHREAD_TASK_SIZE|ETH_USE_SPI_ETHERNET|ETHERNET_SPI_)' sdkconfig.defaults > "$project/sdkconfig.defaults"
idf.py -C "$project" -B "$out" -DIDF_TARGET=esp32p4 -DLAB_BOARD=p4 -DSDKCONFIG="$out/sdkconfig" build
cmp experiments/p4-router/dependencies.esp32p4.lock "$project/dependencies.esp32p4.lock"
python3 tools/verify.py "$out"
