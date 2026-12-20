#!/usr/bin/env bash
# The election adapter uses the private C++ API at this exact revision.
set -euo pipefail
cd "$(dirname "$0")/.."
idf=${IDF_PATH:?Source ESP-IDF first}
check_revision() {
    local actual
    actual=$(git -C "$1" rev-parse HEAD)
    if [[ "$actual" != "$2" ]]; then
        echo "Expected $1 at $2, found $actual. See README build instructions." >&2
        exit 1
    fi
}
check_revision "$idf" 9675f1c40ed1233502d2764767edf4537dec13e0
check_revision "$idf/components/openthread/openthread" 66adc00a6b3ec68a866a63d9b1cb6650a760ffdf
check_revision "$idf/components/lwip/lwip" 1fca0d20768f2339815dbf90dc07532fd630fe17
if ! git -C "$idf" apply --reverse --check "$PWD/tools/idf62-host.patch"; then
    echo "Expected tools/idf62-host.patch to be applied to ESP-IDF." >&2
    exit 1
fi
