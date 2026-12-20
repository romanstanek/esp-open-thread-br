#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${IDF_PATH:?Source ESP-IDF first}"
idf.py -B build-s3 -DIDF_TARGET=esp32s3 -DSDKCONFIG="$PWD/build-s3/sdkconfig" build
python3 tools/verify.py build-s3
