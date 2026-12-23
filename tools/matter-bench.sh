#!/usr/bin/env bash
# Isolate Matter.js dependencies from the private controller store.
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
        cp tests/matter/{package.json,package-lock.json,bench*.mjs} build-matter-bench/
        cd build-matter-bench
        npm ci --ignore-scripts --no-fund --no-audit --prefer-offline
        node --test bench-config.test.mjs bench-network.test.mjs
        node bench-test.mjs
        node bench-test.mjs --lit
        node bench-test.mjs --commands
        node bench-test.mjs --groups
        touch .ready
        ;;
    transit|lost-close|always_on|sleepy|both)
        [[ -f build-matter-bench/.ready ]] || {
            echo 'Run tools/matter-bench.sh prepare first.' >&2
            exit 2
        }
        for path in tests/matter/{package.json,package-lock.json,bench*.mjs}; do
            cmp "$path" "build-matter-bench/${path##*/}" >/dev/null || {
                echo 'Controller changed. Run tools/matter-bench.sh prepare first.' >&2
                exit 2
            }
        done
        if [[ $1 == transit ]]; then
            [[ $# == 1 ]] || exit 2
            bash tests/matter_transit.sh
            bash tests/matter_group.sh
            node build-matter-bench/bench-test.mjs --group-transit
            node build-matter-bench/bench-test.mjs --transit
            node build-matter-bench/bench-test.mjs --lit-transit
            exec node build-matter-bench/bench-test.mjs --lit-expiry
        fi
        if [[ $1 == lost-close ]]; then
            [[ $# == 1 ]] || exit 2
            node build-matter-bench/bench-test.mjs --lost-close
            exec node build-matter-bench/bench-test.mjs --recover-close
        fi
        [[ $# == 2 ]] || exit 2
        exec node build-matter-bench/bench-cli.mjs private/matter-controller "$@"
        ;;
    *)
        echo 'Usage: tools/matter-bench.sh prepare | transit | lost-close | {always_on|sleepy} {pair|status|on|off|watch} | both {watch|enroll-group|group-on|group-off}' >&2
        exit 2
        ;;
esac
