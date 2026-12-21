#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
LAB=$(mktemp -d)
trap 'rm -rf "$LAB"' EXIT
export IDF_PATH=old-idf IDF_TOOLS_PATH=old-tools IDF_PYTHON_ENV_PATH=old-python
export ESP_ROM_ELF_DIR=old-rom ESP_IDF_VERSION=old-version
original_path=$PATH
expect_failure() {
    if source tools/lab-env.sh 2>/dev/null; then exit 1; fi
    [[ $IDF_PATH == old-idf && $IDF_TOOLS_PATH == old-tools &&
       $IDF_PYTHON_ENV_PATH == old-python && $ESP_ROM_ELF_DIR == old-rom &&
       $ESP_IDF_VERSION == old-version && $PATH == "$original_path" ]]
    ! declare -F openbr_load_bundle >/dev/null || exit 1
}
expect_failure
py="$LAB/toolchain/python_env/idf6.2_py3.13_env"
rom="$LAB/toolchain/tools/esp-rom-elfs"
mkdir -p "$LAB/esp-idf/tools" "$py/bin" "$rom/first" "$rom/second"
touch "$LAB/esp-idf/tools/idf.py" "$py/bin/python"
chmod +x "$LAB/esp-idf/tools/idf.py" "$py/bin/python"
expect_failure
rmdir "$rom/second"
source tools/lab-env.sh
[[ $IDF_PATH == "$LAB/esp-idf" && $IDF_PYTHON_ENV_PATH == "$py" && $ESP_ROM_ELF_DIR == "$rom/first" ]]
echo "PASS  invalid lab bundles leave caller environment intact"
