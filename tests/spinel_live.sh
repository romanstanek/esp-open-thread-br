#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z ${IDF_PATH:-} ]]; then source tools/lab-env.sh; fi
ot="$IDF_PATH/components/openthread/openthread"
build=build-host/spinel-live
mkdir -p "$build"
flags=(-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -I "$ot/include" -I "$ot/src" -I "$ot/src/core" -I "$ot/src/include"
       -DOPENTHREAD_FTD=0 -DOPENTHREAD_MTD=0 -DOPENTHREAD_RADIO=0
       -DOPENTHREAD_SPINEL_CONFIG_RCP_RESTORATION_MAX_COUNT=3)
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/spinel/spinel.c" -o "$build/spinel.o"
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/platform/exit_code.c" -o "$build/exit_code.o"
c++ -std=c++17 -UNDEBUG "${flags[@]}" tests/spinel_live.cpp \
    "$ot/src/lib/spinel/"{spinel_driver,radio_spinel,spinel_helper,logger}.cpp \
    "$build/spinel.o" "$build/exit_code.o" -o "$build/test"
"$build/test"
"$build/test" --disabled
"$build/test" --timeout-in-get
"$build/test" --reset-in-get
"$build/test" --idle-timeout
