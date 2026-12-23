"""Exercise MP10 source replacement with a synthetic SDK and no compiler."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PORT = Path("components/openthread/src/port/esp_openthread_radio_spinel.cpp")
SOURCE = """// @untouched@
static unsigned caps = OT_RADIO_CAPS_RECEIVE_TIMING    |
                       OT_RADIO_CAPS_TRANSMIT_TIMING;
"""
PROJECT = """cmake_minimum_required(VERSION 3.22)
project(adapter NONE)
set(CONFIG_ETHERNET_SPI_DEV0_CH390 ON)
set(CONFIG_OPENTHREAD_FTD ON)
set(ot_lib ot)
set(spinel_metrics "// cached Spinel metrics accessor")
add_library(ot OBJECT stub.cpp ${ports})
include("${profile}")
get_target_property(result ot SOURCES)
if(NOT result STREQUAL "stub.cpp;${CMAKE_BINARY_DIR}/mp10_radio_spinel.cpp")
    message(FATAL_ERROR "Unexpected sources: ${result}")
endif()
"""

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    port = root / PORT
    port.parent.mkdir(parents=True)
    (root / "CMakeLists.txt").write_text(PROJECT)
    (root / "stub.cpp").touch()
    for label, paths, source, error in (
        ("ok", str(port), SOURCE, None),
        ("missing", "", SOURCE, "exactly one"),
        ("duplicate", f"{port};{port}", SOURCE, "exactly one"),
        ("no_tx", str(port), SOURCE.replace("TRANSMIT_TIMING", "OTHER"), "changed ESP-IDF"),
        ("extra_rx", str(port), SOURCE * 2, "changed ESP-IDF"),
    ):
        port.write_text(source)
        build = root / label
        result = subprocess.run(
            ["cmake", "-S", str(root), "-B", str(build), "-Dports=" + paths,
             "-Dprofile=" + str(ROOT / "boards/mp10.cmake")],
            env={**os.environ, "IDF_PATH": str(root)}, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if error:
            assert result.returncode and error in result.stdout, result.stdout
            continue
        assert result.returncode == 0, result.stdout
        output = (build / "mp10_radio_spinel.cpp").read_text()
        assert output.startswith(SOURCE.replace("OT_RADIO_CAPS_RECEIVE_TIMING    |", ""))
        assert "#if OPENTHREAD_CONFIG_MAC_CSL_RECEIVER_ENABLE" in output
        assert output.count("// cached Spinel metrics accessor") == 1
        assert output.rstrip().endswith("#endif\n// cached Spinel metrics accessor")
        assert port.read_text() == SOURCE
print("PASS  MP10 replaces exactly one SDK adapter and preserves TX timing and literal source")
