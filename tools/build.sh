#!/usr/bin/env bash
set -euo pipefail
IDF_PATH=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
export IDF_PATH
cd "$(dirname "$0")/.."
# --ota opts into the dual OTA layout in its own build directory.
fast_nud=OFF ota=OFF srp=OFF mdns=OFF bbr=OFF btmf=OFF build_prefix=build
if [[ ${1-} == --fast-nud ]]; then
    fast_nud=ON build_prefix=build-fast-nud
    shift
elif [[ ${1-} == --ota ]]; then
    ota=ON build_prefix=build-ota
    shift
elif [[ ${1-} == --btmf ]]; then
    srp=ON mdns=ON bbr=ON btmf=ON build_prefix=build-btmf
    shift
elif [[ ${1-} == --bbr ]]; then
    srp=ON mdns=ON bbr=ON build_prefix=build-bbr
    shift
elif [[ ${1-} == --mdns ]]; then
    srp=ON mdns=ON build_prefix=build-mdns
    shift
elif [[ ${1-} == --srp ]]; then
    srp=ON build_prefix=build-srp
    shift
fi
board=${1-s3}
if [[ $# -gt 1 || ! "$board" =~ ^[a-z0-9_-]+$ || ! -f "boards/$board.defaults" ]]; then
    echo "Usage: tools/build.sh [--fast-nud|--ota|--srp|--mdns|--bbr|--btmf] [profile] (see boards/*.defaults)" >&2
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
python3 tools/locked_idf.py -B "$build" -DLAB_BOARD="$board" -DLAB_FAST_NUD="$fast_nud" -DLAB_OTA="$ota" -DLAB_SRP="$srp" -DLAB_SRP_MDNS="$mdns" -DLAB_BBR="$bbr" -DLAB_BTMF="$btmf" -DSDKCONFIG="$PWD/$build/sdkconfig" build
verify_args=("$build")
if [[ $mdns == ON ]]; then
    verify_args+=(--require-mdns-interpose)
elif [[ $srp == ON ]]; then
    verify_args+=(--require-srp-interpose)
fi
python3 tools/verify.py "${verify_args[@]}"
