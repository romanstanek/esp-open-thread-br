# Source from Bash with LAB pointing to a prepared SDK + toolchain bundle.
export IDF_PATH="${LAB:?Set LAB to the SDK bundle directory}/esp-idf"
export IDF_TOOLS_PATH="$LAB/toolchain"
lab_python=("$IDF_TOOLS_PATH"/python_env/idf6.2_py*_env)
lab_rom=("$IDF_TOOLS_PATH"/tools/esp-rom-elfs/*)
if [[ ${#lab_python[@]} != 1 || ! -x "${lab_python[0]}/bin/python" ||
      ${#lab_rom[@]} != 1 || ! -d "${lab_rom[0]}" ]]; then
    echo "Expected one IDF 6.2 Python environment and one ROM ELF directory. Use ESP-IDF export.sh for other installations." >&2
    return 1
fi
export IDF_PYTHON_ENV_PATH="${lab_python[0]}"
export ESP_ROM_ELF_DIR="${lab_rom[0]}"
export ESP_IDF_VERSION=6.2
for d in "$IDF_TOOLS_PATH"/tools/*/*/*/bin "$IDF_TOOLS_PATH"/tools/*/*/bin "$IDF_TOOLS_PATH"/tools/esp-idf-configdep/*; do
    if [ -d "$d" ]; then export PATH="$d:$PATH"; fi
done
export PATH="$IDF_PYTHON_ENV_PATH/bin:$IDF_PATH/tools:$PATH"
unset lab_python lab_rom
