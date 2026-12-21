# Source from Bash with LAB pointing to a prepared SDK + toolchain bundle.
openbr_load_bundle() {
    local root=${LAB:-} d search=$PATH
    local -a python_envs rom_dirs
    if [[ -z "$root" || ! -x "$root/esp-idf/tools/idf.py" ]]; then
        echo "Set LAB to the SDK bundle containing esp-idf and toolchain." >&2
        return 1
    fi
    local tools="$root/toolchain"
    python_envs=("$tools"/python_env/idf6.2_py*_env)
    rom_dirs=("$tools"/tools/esp-rom-elfs/*)
    if [[ ${#python_envs[@]} != 1 || ! -x "${python_envs[0]}/bin/python" ||
          ${#rom_dirs[@]} != 1 || ! -d "${rom_dirs[0]}" ]]; then
        echo "Expected one IDF 6.2 Python environment and one ROM ELF directory. Use ESP-IDF export.sh for other installations." >&2
        return 1
    fi
    for d in "$tools"/tools/*/*/*/bin "$tools"/tools/*/*/bin "$tools"/tools/esp-idf-configdep/*; do
        if [[ -d "$d" ]]; then search="$d:$search"; fi
    done
    export IDF_PATH="$root/esp-idf" IDF_TOOLS_PATH="$tools"
    export IDF_PYTHON_ENV_PATH="${python_envs[0]}" ESP_ROM_ELF_DIR="${rom_dirs[0]}"
    export ESP_IDF_VERSION=6.2
    export PATH="$IDF_PYTHON_ENV_PATH/bin:$IDF_PATH/tools:$search"
}
if ! openbr_load_bundle; then
    unset -f openbr_load_bundle
    return 1
fi
unset -f openbr_load_bundle
