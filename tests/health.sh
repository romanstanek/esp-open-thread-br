#!/usr/bin/env bash
set -euo pipefail
repo=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
idf="${IDF_PATH:?Source ESP-IDF first}"
ot="$idf/components/openthread/openthread/include"
if [[ ! -f "$ot/openthread/message.h" ]]; then
    echo "OpenThread headers not found under $ot (set IDF_PATH)" >&2
    exit 1
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

build() {
    local out=$1
    shift
    cc -std=gnu11 -Wall -Wextra -Werror "$@" \
        -I "$repo/tests/health_platform" \
        -I "$ot" \
        -I "$repo/main" \
        "$repo/main/health.c" "$repo/tests/health.c" \
        -o "$out"
}
san=(-fsanitize=address,undefined -fno-omit-frame-pointer)

# W5500 and UART Spinel boards (C3, S3, Waveshare).
build "$tmp/test-health"
"$tmp/test-health"
build "$tmp/test-health-san" "${san[@]}"
"$tmp/test-health-san"
"$tmp/test-health-san" --emit-soak > "$tmp/soak.log"

# ESP32-P4 with internal EMAC, IP101 and USB CDC-ACM Spinel.
build "$tmp/test-health-p4" -DLAB_HEALTH_TEST_P4
"$tmp/test-health-p4"
p4=(-DLAB_HEALTH_TEST_P4)
component="$repo/build-p4-router-project/managed_components/esp_thread_usb_rcp"
if [[ -d "$component" ]]; then
    (cd "$repo" && python3 tools/p4_transport.py "$component")
    p4+=(-I "$component")
fi
build "$tmp/test-health-p4-san" "${p4[@]}" "${san[@]}"
"$tmp/test-health-p4-san"
"$tmp/test-health-p4-san" --emit-soak > "$tmp/p4.log"

# Verify the extra outcome history on both BTMF host families.
build "$tmp/test-health-btmf" -DLAB_BTMF=1 "${san[@]}"
"$tmp/test-health-btmf"
build "$tmp/test-health-p4-btmf" -DLAB_BTMF=1 "${p4[@]}" "${san[@]}"
"$tmp/test-health-p4-btmf"
for profile in test-health-btmf test-health-p4-btmf; do
    "$tmp/$profile" --emit-echo > "$tmp/$profile.log"
    PYTHONPATH="$repo/tools" python3 -B - "$tmp/$profile.log" <<'CHECK'
import sys
from pathlib import Path
from endurance import snapshots

lines = Path(sys.argv[1]).read_text().splitlines()
records = list(snapshots(lines))
assert [r["echo32_attempts"] for r in records] == [0, 20, 40]
for r in records:
    assert r["echo32_outcomes"] == [f"{seq:04x}q" for seq in r["echo_history"]["req_seq"]]
assert max(len(line.encode()) + 2 for line in lines if "ot_counters" in line) <= 1536
CHECK
done

# The opt-in recovery image adds the independent USB supervisor.
build "$tmp/test-health-recovery" "${p4[@]}" -DLAB_USB_RECOVERY=1 "${san[@]}"
"$tmp/test-health-recovery"
"$tmp/test-health-recovery" --emit-soak > "$tmp/recovery.log"
"$tmp/test-health-san" --emit-echo > "$tmp/echo.log"
python3 "$repo/tests/endurance.py" "$tmp/soak.log" "$tmp/p4.log" "$tmp/recovery.log" "$tmp/echo.log"
