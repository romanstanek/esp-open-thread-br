#!/usr/bin/env bash
# macOS mDNSResponder LocalOnly plus the pinned discovery proxy test platform.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -s) != Darwin || $# != 0 ]]; then
    echo "Run tools/test-mac-discovery.sh without arguments on macOS." >&2
    exit 2
fi
build=${LAB_SRP_BUILD:-build-ot-srp}
if [[ ! -f "$build/build.ninja" ]]; then
    tools/test-srp.sh
fi
cmake --build "$build" --target openbr-reverse-discovery
cc -std=c11 -Wall -Wextra -Werror tools/lan_publisher.c -framework SystemConfiguration \
    -framework CoreFoundation -o "$build/lan-publisher"
python3 tests/mac_reverse.py "$build"
python3 tests/reverse_thread.py
