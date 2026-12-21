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

# Check both staged and unstaged edits, including new source files. The
# OpenThread gitlink deliberately differs from IDF's pin (checked above).
check_clean() {
    local repo=$1 changes
    shift
    changes=$(git -C "$repo" status --porcelain --untracked-files=all --ignore-submodules=none -- . "$@")
    if [[ -n "$changes" ]]; then
        printf 'Unexpected SDK changes in %s\n%s\n' "$repo" "$changes" >&2
        exit 1
    fi
}
check_clean "$idf/components/openthread/openthread"
check_clean "$idf/components/lwip/lwip"
host=components/openthread/src/esp_openthread.cpp
spinel=components/openthread/src/port/esp_openthread_radio_spinel.cpp
check_clean "$idf" ':!components/openthread/openthread' ":!$host" ":!$spinel" \
    ':!components/openthread/src/ncp/esp_openthread_ncp.cpp' ':!components/openthread/srcs_radio.cmake'

# Reconstruct the two patched sources outside the SDK. Reverse-apply alone
# would also accept unrelated modifications elsewhere in the same files.
expected=$(mktemp -d)
trap 'rm -rf "$expected"' EXIT
git -C "$idf" archive HEAD "$host" "$spinel" | tar -xf - -C "$expected"
git -C "$expected" apply --no-index "$PWD/tools/idf62-host.patch"
for file in "$host" "$spinel"; do
    if ! cmp -s "$expected/$file" "$idf/$file"; then
        echo "Expected $file to match the pinned IDF plus tools/idf62-host.patch" >&2
        exit 1
    fi
done
