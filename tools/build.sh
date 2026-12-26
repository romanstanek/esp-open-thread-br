#!/usr/bin/env bash
set -euo pipefail
IDF_PATH=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
export IDF_PATH
cd "$(dirname "$0")/.."
# Every board gets one full image. --ota selects the dual-slot partition
# layout with rollback. --diag adds the bench packet recorders. Each
# combination keeps its own build directory.
ota=OFF diag=OFF build_prefix=build
while [[ ${1-} == --* ]]; do
    case $1 in
    --ota) ota=ON build_prefix+=-ota ;;
    --diag) diag=ON build_prefix+=-diag ;;
    *) break ;;
    esac
    shift
done
board=${1-s3}
if [[ $# -gt 1 || ! "$board" =~ ^[a-z0-9_-]+$ || ! -f "boards/$board.defaults" ]]; then
    echo "Usage: tools/build.sh [--ota] [--diag] [profile] (see boards/*.defaults)" >&2
    exit 2
fi
tools/check-sdk.sh
build="$build_prefix-$board"
defaults=(sdkconfig.defaults "boards/$board.defaults")
if [[ $ota == ON ]]; then defaults+=(sdkconfig.ota.defaults); fi
# ESP-IDF preserves cached settings even when the defaults change. Later
# defaults files override earlier ones, as in ESP-IDF.
if [[ -f "$build/sdkconfig" ]] && ! awk '
    NR == FNR { cached[$0] = 1; next }
    /^CONFIG_/ {
        name = $0
        sub(/=.*/, "", name)
        if (sub(/=n$/, "")) $0 = "# " $0 " is not set"
        want[name] = $0
    }
    END { for (name in want) if (!(want[name] in cached)) { print "Expected " want[name]; exit 1 } }
' "$build/sdkconfig" "${defaults[@]}"; then
    echo "Settings changed. Move $build/sdkconfig aside and rebuild." >&2
    exit 1
fi
python3 tools/locked_idf.py -B "$build" -DLAB_BOARD="$board" -DLAB_OTA="$ota" -DLAB_DIAG="$diag" -DSDKCONFIG="$PWD/$build/sdkconfig" build
python3 tools/verify.py "$build"
