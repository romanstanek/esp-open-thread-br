#!/usr/bin/env bash
# macOS host simulation. Resolve a synthetic LocalOnly controller with:
# build-ot-srp/openbr-reverse-discovery --matter-local INSTANCE
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -s) != Darwin || $# != 0 ]]; then
    echo "Run tools/build-matter-lookup.sh without arguments on macOS." >&2
    exit 2
fi
build=${LAB_SRP_BUILD:-build-ot-srp}
if [[ ! -f "$build/build.ninja" ]]; then
    tools/configure-srp.sh
fi
cmake --build "$build" --target openbr-reverse-discovery
