#!/usr/bin/env bash
# Optional online dependency install. Keep npm artifacts out of the source tree.
set -euo pipefail
cd "$(dirname "$0")/.."
bash tests/matter_transit.sh
bash tests/matter_group.sh
mkdir -p build-matter
cp tests/matter/{controller.mjs,delayed.mjs,resolution.mjs,bench.mjs,bench-config.mjs,group.mjs,nexus.mjs,package.json,package-lock.json} build-matter/
cd build-matter
npm ci --ignore-scripts --no-fund --no-audit --prefer-offline
node controller.mjs
node controller.mjs reports
node controller.mjs matter
node controller.mjs dual
node controller.mjs delayed
node controller.mjs unanswered
node controller.mjs unconfirmed
node controller.mjs restart
node controller.mjs rebind
node controller.mjs group
