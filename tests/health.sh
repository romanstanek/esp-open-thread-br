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

cc -std=gnu11 -Wall -Wextra -Werror \
    -I "$repo/tests/health_platform" \
    -I "$ot" \
    -I "$repo/main" \
    "$repo/main/health.c" "$repo/tests/health.c" \
    -o "$tmp/test-health"
"$tmp/test-health"

cc -std=gnu11 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-omit-frame-pointer \
    -I "$repo/tests/health_platform" \
    -I "$ot" \
    -I "$repo/main" \
    "$repo/main/health.c" "$repo/tests/health.c" \
    -o "$tmp/test-health-san"
"$tmp/test-health-san"
"$tmp/test-health-san" --emit-soak > "$tmp/soak.log"
python3 "$repo/tests/endurance.py" "$tmp/soak.log"
