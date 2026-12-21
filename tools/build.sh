#!/usr/bin/env bash
set -euo pipefail
IDF_PATH=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
export IDF_PATH
cd "$(dirname "$0")/.."
board=${1-s3}
if [[ $# -gt 1 || ! "$board" =~ ^[a-z0-9_-]+$ || ! -f "boards/$board.defaults" ]]; then
    echo "Usage: tools/build.sh [profile] (see boards/*.defaults)" >&2
    exit 2
fi
tools/check-sdk.sh
build="build-$board"
# ESP-IDF preserves cached settings even when the defaults change.
if [[ -f "$build/sdkconfig" ]] && ! awk '
    NR == FNR { cached[$0] = 1; next }
    /^CONFIG_/ {
        if (sub(/=n$/, "")) $0 = "# " $0 " is not set"
        if (!($0 in cached)) { print "Expected " $0; exit 1 }
    }
' "$build/sdkconfig" sdkconfig.defaults "boards/$board.defaults"; then
    echo "Settings changed. Move $build/sdkconfig aside and rebuild." >&2
    exit 1
fi
idf.py -B "$build" -DLAB_BOARD="$board" -DSDKCONFIG="$PWD/$build/sdkconfig" build
python3 tools/verify.py "$build"
