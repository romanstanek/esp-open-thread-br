#!/usr/bin/env bash
# Reuse the pinned dependencies and generated SDK build trees from the host suites.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -d build-matter/node_modules || ! -f build-ot-radio/build.ninja || ! -f build-ot-return/build.ninja ]]; then
    echo "Run tools/test-return-path.sh with and without --radio-only, then tools/test-matter.sh first." >&2
    exit 2
fi
bash tests/matter_transit.sh
bash tests/matter_group.sh
cp tests/matter/{controller,group,nexus}.mjs build-matter/
for build in build-ot-radio build-ot-return; do
    cmake --build "$build" --target openbr-mlr
    for seed in 1 3 56; do
        echo "Matter group trial with $build seed $seed"
        OT_NEXUS_SEED="$seed" OPENBR_MLR="$PWD/$build/openbr-mlr" node build-matter/controller.mjs group
    done
done
