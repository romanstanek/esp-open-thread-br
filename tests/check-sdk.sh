#!/usr/bin/env bash
# Full SDK integration test. Never stage or modify files in the developer's SDK.
set -euo pipefail
sdk=$(CDPATH= cd -- "${IDF_PATH:?Source ESP-IDF first}" && pwd -P)
repo=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
(
    cd "$tmp"
    export IDF_PATH=./idf
    git clone -q --no-hardlinks "$sdk" idf
    for sub in components/openthread/openthread components/lwip/lwip; do
        git clone -q --no-hardlinks "$sdk/$sub" "idf/$sub"
        git -C idf submodule init -q "$sub"
    done
    git -C idf apply "$repo/tools/idf62-host.patch"
    "$repo/tools/check-sdk.sh"

    expect_rejection() {
        if "$repo/tools/check-sdk.sh" >check.log 2>&1; then
            echo "Unexpectedly accepted $1" >&2
            exit 1
        fi
        grep -Fq "$1" check.log || { cat check.log; exit 1; }
    }
    for file in components/openthread/srcs_radio.cmake components/openthread/src/ncp/esp_openthread_ncp.cpp; do
        echo '# unexpected edit' >> "idf/$file"
        expect_rejection "$file"
        git -C idf add "$file"
        git -C idf restore --source=HEAD --worktree "$file"
        expect_rejection "$file"
        git -C idf restore --staged "$file"
    done
    for sub in components/openthread/openthread components/lwip/lwip; do
        touch "idf/$sub/unexpected-source.c"
        expect_rejection unexpected-source.c
        rm "idf/$sub/unexpected-source.c"
    done
    file=components/openthread/src/esp_openthread.cpp
    echo '// extra change outside the patch' >> "idf/$file"
    expect_rejection "$file"
    echo 'PASS  relative SDK path and rejection of unexpected SDK edits'
)
