#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z ${IDF_PATH:-} ]]; then source tools/lab-env.sh; fi
ot="$IDF_PATH/components/openthread/openthread"
build=${LAB_SPINEL_RESET_BUILD:-build-host/spinel-reset}
mkdir -p "$build"
flags=(-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer
       -I "$ot/include" -I "$ot/src" -I "$ot/src/core" -I "$ot/src/include"
       -DOPENTHREAD_SPINEL_CONFIG_COPROCESSOR_RESET_FAILURE_CALLBACK_ENABLE=1)
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/spinel/spinel.c" -o "$build/spinel.o"
cc -std=gnu11 "${flags[@]}" -c "$ot/src/lib/platform/exit_code.c" -o "$build/exit_code.o"
build_reset() {
    c++ -std=c++17 -UNDEBUG "${flags[@]}" "$@" tests/spinel_reset.cpp "$ot/src/lib/spinel/"{spinel_driver,logger}.cpp \
        "$build/spinel.o" "$build/exit_code.o" -o "$build/test"
}
build_reset
"$build/test" software
"$build/test" hardware
# The pinned driver exits the process on a missing hardware reset notification.
status=0
output=$("$build/test" silent) || status=$?
if [[ $status != 1 || "$output" != "reset failure callback" ]]; then
    echo "Unexpected silent RCP result (status $status) $output" >&2
    exit 1
fi
echo "PASS  silent Spinel RCP invokes the failure callback once and exits with OT_EXIT_FAILURE"
# Confirm the unhooked driver exit codes and the post-startup boundary.
check_exit() {
    local expected=$1 status=0 output
    shift
    output=$("$build/test" "$@") || status=$?
    [[ $status == "$expected" && -z $output ]]
}
check_exit 1 protocol-silent --stock
check_exit 3 protocol-mismatch --stock
check_exit 2 invalid-iid
check_exit 1 post-init
echo "PASS  unhandled protocol failures, invalid startup arguments and post-init exit retain driver status"
check_restart() {
    local scenario output
    output=$("$build/test" protocol-silent)
    [[ $output == $'UART OpenThread startup failed. Forwarding disabled. Waiting 30 seconds.\r\nuart_restart start_us=2000000 elapsed_us=30000000\r\nPASS  silent UART restarted' ]]
    output=$("$build/test" protocol-mismatch)
    [[ $output == $'UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\nuart_restart start_us=0 elapsed_us=30000000\r\nPASS  incompatible UART restarted' ]]
    echo "PASS  Spinel protocol timeout and early mismatch trigger distinct startup diagnostics and delayed restart"
    output=$("$build/test" incompatible)
    [[ $output == $'UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\nuart_restart start_us=4000000 elapsed_us=30000000\r\nPASS  incompatible UART restarted' ]]
    echo "PASS  incompatible UART restarts with distinct diagnostic after a successful reset"
    for scenario in restart timeout busy uninstalled; do
        output=$("$build/test" "$scenario")
        if [[ $scenario == busy || $scenario == uninstalled ]]; then
            [[ $output == "PASS  silent UART restarted" ]]
        else
            [[ $output == $'UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.\r\nuart_restart start_us=4000000 elapsed_us=30000000\r\nPASS  silent UART restarted' ]]
        fi
        echo "PASS  silent UART restarted, console scenario $scenario"
    done
}
check_restart
build_reset -DLAB_OTA=1
check_restart
output=$("$build/test" protocol-silent-park)
[[ $output == $'UART OpenThread startup failed. Forwarding disabled. Waiting 30 seconds.\r\nUART restart withheld. No confirmed running slot.\r\nPASS  silent UART parked' ]]
output=$("$build/test" protocol-mismatch-park)
[[ $output == $'UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\nUART restart withheld. No confirmed running slot.\r\nPASS  incompatible UART parked' ]]
echo "PASS  protocol timeout and early mismatch park during pending OTA"
output=$("$build/test" incompatible-park)
[[ $output == $'UART RCP incompatible. Forwarding disabled. Waiting 30 seconds.\r\nUART restart withheld. No confirmed running slot.\r\nPASS  incompatible UART parked' ]]
echo "PASS  incompatible UART respects pending OTA restart guard"
output=$("$build/test" park)
[[ $output == $'UART RCP reset failed. Forwarding disabled. Waiting 30 seconds.\r\nUART restart withheld. No confirmed running slot.\r\nPASS  silent UART parked' ]]
for scenario in park-busy park-uninstalled; do
    [[ $("$build/test" "$scenario") == "PASS  silent UART parked" ]]
done
echo "PASS  silent UART parked with connected, busy and missing consoles"
