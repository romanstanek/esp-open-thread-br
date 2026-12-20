# Source from bash. Point LAB at the existing isolated 6.2 beta SDK + tools.
export IDF_PATH="${LAB:?Set LAB to the SDK bundle directory}/esp-idf"
export IDF_TOOLS_PATH="$LAB/toolchain"
export IDF_PYTHON_ENV_PATH="$IDF_TOOLS_PATH/python_env/idf6.2_py3.13_env"
export ESP_ROM_ELF_DIR="$IDF_TOOLS_PATH/tools/esp-rom-elfs/20260528"
export ESP_IDF_VERSION=6.2
for d in "$IDF_TOOLS_PATH"/tools/*/*/*/bin "$IDF_TOOLS_PATH"/tools/*/*/bin "$IDF_TOOLS_PATH"/tools/esp-idf-configdep/*; do
    if [ -d "$d" ]; then export PATH="$d:$PATH"; fi
done
export PATH="$IDF_PYTHON_ENV_PATH/bin:$IDF_PATH/tools:$PATH"
