#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
ot="${IDF_PATH:?Source ESP-IDF first}/components/openthread/openthread"
mkdir -p build-host
cc -std=gnu11 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
    -fno-omit-frame-pointer -I "$ot/include" -I main tests/group_tx.c main/group_tx.c -o build-host/test-group-tx
build-host/test-group-tx
