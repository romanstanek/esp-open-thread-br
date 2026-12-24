#!/usr/bin/env bash
# Isolate Matter.js dependencies from the private controller store.
# Read the complete command list before the long controller trials begin.
{
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
node -e 'if (Number(process.versions.node.split(".")[0]) < 26) process.exit(1)' || {
    echo 'Use Node.js 26 or newer.' >&2
    exit 2
}
case "${1-}" in
    prepare)
        [[ $# == 1 ]] || exit 2
        mkdir -p build-matter-bench
        rm -f build-matter-bench/.ready
        cp tests/matter/{package.json,package-lock.json,bench*.mjs,nexus.mjs} build-matter-bench/
        cd build-matter-bench
        npm ci --ignore-scripts --no-fund --no-audit --prefer-offline
        node --test bench-preflight.test.mjs bench-deadline.test.mjs bench-ethernet.test.mjs bench-publisher-lifecycle.test.mjs bench-config.test.mjs bench-store.test.mjs bench-tree.test.mjs bench-recovery.test.mjs bench-renumber.test.mjs bench-network.test.mjs bench-groups.test.mjs
        node bench-test.mjs
        node bench-test.mjs --lost-response
        node bench-test.mjs --lit
        node bench-test.mjs --lit-cold
        if [[ $(uname -s) == Darwin ]]; then
            cc -std=c11 -Wall -Wextra -Werror ../tools/matter_publisher.c -framework SystemConfiguration \
                -framework CoreFoundation -o matter-publisher
            python3 ../tests/mac_matter_publisher.py ./matter-publisher
            node bench-publisher.test.mjs
            node bench-test.mjs --lit-resolve
        fi
        node bench-test.mjs --commands
        node bench-test.mjs --renumber
        node bench-test.mjs --lit-renumber
        node bench-test.mjs --groups
        node bench-test.mjs --group-renumber
        node bench-test.mjs --group-switch
        node bench-test.mjs --group-recover
        touch .ready
        ;;
    finish-renumber)
        [[ $# == 1 ]] || exit 2
        exec node tests/matter/bench-recover.mjs private/matter-controller
        ;;
    preflight|group-nexus|transit|lost-close|always_on|sleepy|both)
        [[ -f build-matter-bench/.ready ]] || {
            echo 'Run tools/matter-bench.sh prepare first.' >&2
            exit 2
        }
        for path in tests/matter/{package.json,package-lock.json,bench*.mjs,nexus.mjs}; do
            cmp "$path" "build-matter-bench/${path##*/}" >/dev/null || {
                echo 'Controller changed. Run tools/matter-bench.sh prepare first.' >&2
                exit 2
            }
        done
        if [[ $1 == preflight ]]; then
            [[ $# == 1 && $(uname -s) == Darwin ]] || exit 2
            if [[ ! -x build-matter-bench/matter-publisher || tools/matter_publisher.c -nt build-matter-bench/matter-publisher ]]; then
                echo 'Run tools/matter-bench.sh prepare to rebuild the wired helper.' >&2
                exit 2
            fi
            exec node build-matter-bench/bench-preflight.mjs </dev/null
        fi
        if [[ $1 == group-nexus ]]; then
            [[ $# == 1 ]] || exit 2
            bash tests/matter_group.sh
            bash tests/matter_transit.sh
            for build in build-ot-radio build-ot-return; do
                cmake --build "$build" --target openbr-mlr
                radio=OFF
                config="$IDF_PATH/components/openthread/openthread/tests/nexus/openthread-core-nexus-config.h"
                if [[ $build == build-ot-radio ]]; then
                    radio=ON
                    config="$PWD/$build/nexus-radio.h"
                fi
                cache="$build/CMakeCache.txt"
                if ! grep -Eq "^OPENBR_RADIO_ONLY:[^=]+=$radio$" "$cache" ||
                   ! grep -Fxq "OT_PROJECT_CONFIG:STRING=$config" "$cache"; then
                    echo "Unexpected Nexus settings for $build. Reconfigure with tools/test-return-path.sh." >&2
                    exit 2
                fi
                for seed in 1 3 56; do
                    echo "Testing group control with $build seed $seed"
                    OT_NEXUS_SEED="$seed" OPENBR_MLR="$PWD/$build/openbr-mlr" \
                        node build-matter-bench/bench-test.mjs --group-nexus
                done
                echo "Testing group control across a prefix change with $build"
                OT_NEXUS_SEED=3 OPENBR_MLR="$PWD/$build/openbr-mlr" \
                    node build-matter-bench/bench-test.mjs --group-switch-nexus
                echo "Testing a command during primary loss with $build"
                OT_NEXUS_SEED=3 OPENBR_MLR="$PWD/$build/openbr-mlr" \
                    node build-matter-bench/bench-test.mjs --group-outage
                echo "Testing single-listener delivery with $build"
                OT_NEXUS_SEED=3 OPENBR_MLR="$PWD/$build/openbr-mlr" \
                    node build-matter-bench/bench-test.mjs --group-partial
            done
            exit 0
        fi
        if [[ $1 == transit ]]; then
            [[ $# == 1 ]] || exit 2
            bash tests/matter_transit.sh
            bash tests/matter_group.sh
            OPENBR_GRANT_BRIDGE="$PWD/build-host/matter-transit" node build-matter-bench/bench-test.mjs --commands
            node build-matter-bench/bench-test.mjs --group-transit
            node build-matter-bench/bench-test.mjs --group-switch-transit
            node build-matter-bench/bench-test.mjs --transit
            node build-matter-bench/bench-test.mjs --paired-transit
            OPENBR_GRANT_BRIDGE="$PWD/build-host/matter-transit" node build-matter-bench/bench-test.mjs --renumber-transit
            node build-matter-bench/bench-test.mjs --lit-transit
            node build-matter-bench/bench-test.mjs --lit-symmetric-transit
            node build-matter-bench/bench-test.mjs --lit-expiry
            if [[ $(uname -s) == Darwin ]]; then
                bash tools/build-matter-lookup.sh
                OPENBR_LOOKUP="${LAB_SRP_BUILD:-build-ot-srp}/openbr-reverse-discovery" \
                    node build-matter-bench/bench-test.mjs --lit-proxy
            fi
            exit 0
        fi
        if [[ $1 == lost-close ]]; then
            [[ $# == 1 ]] || exit 2
            node build-matter-bench/bench-test.mjs --lost-close
            exec node build-matter-bench/bench-test.mjs --recover-close
        fi
        if [[ $1 == sleepy && ${2-} == status ]]; then
            case "${*:3}" in
                ""|--advertise|--require-check-in|"--advertise --require-check-in"|"--require-check-in --advertise") ;;
                *) exit 2 ;;
            esac
        else
            [[ $# == 2 || ( $# == 3 && $3 == --advertise && $2 != pair ) ]] || exit 2
        fi
        [[ $(uname -s) == Darwin ]] || exit 2
        cc -std=c11 -Wall -Wextra -Werror tools/matter_publisher.c -framework SystemConfiguration \
            -framework CoreFoundation -o build-matter-bench/matter-publisher </dev/null
        exec node build-matter-bench/bench-cli.mjs private/matter-controller "$@"
        ;;
    *)
        echo 'Usage: tools/matter-bench.sh prepare | preflight | finish-renumber | group-nexus | transit | lost-close | {always_on|sleepy} {pair|status|on|off|watch} | sleepy status --require-check-in [--advertise] | both {watch|renumber|enroll-group|group-on|group-off|group-status} [--advertise]' >&2
        exit 2
        ;;
esac
exit
}
