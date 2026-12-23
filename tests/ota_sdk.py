"""Emit selected OTA function definitions verbatim from the pinned ESP-IDF."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys


# ESP-IDF 9675f1c40ed1233502d2764767edf4537dec13e0. Review the extraction
# boundaries again on SDK upgrades. In these files function definitions and
# their final braces start in column zero. Counting braces instead would fail
# on the two conditional branches sharing a closing brace in the boot selector.
SOURCES = {
    "bootloader_utility.c": "c4c3fa44c49d8936590edaf61a925ed792c70b62341f2cfe8d9c92a1c9b79e61",
    "bootloader_common_loader.c": "3ace0acbbc3574424c3e7f5731a488d3145aae6abdb3b58a52b72849fc78d05a",
    "esp_ota_ops.c": "9aa5c0a17a68b933e304256ef97ace10d92b4e44590c7834cbd1f384ea2ed7a8",
}
DEFINITION = re.compile(
    rb"^[A-Za-z_][\w \t*]*[ \t*]([A-Za-z_]\w*)[ \t]*\([^();{}]*\)\s*\{.*?^\}\n",
    re.MULTILINE | re.DOTALL,
)


def extract(path, names):
    source = path.read_bytes()
    if sha256(source).hexdigest() != SOURCES.get(path.name):
        raise ValueError(f"unrecognized or modified SDK source: {path}")
    if len(names) != len(set(names)):
        raise ValueError("duplicate function requested")
    definitions = {}
    for match in DEFINITION.finditer(source):
        definitions.setdefault(match[1].decode("ascii"), []).append(match[0])
    for name in names:
        if len(definitions.get(name, ())) != 1:
            raise ValueError(f"expected exactly one definition of {name} in {path.name}")
    return b"".join(definitions[name][0] for name in names)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("name", nargs="+")
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(extract(args.source, args.name))
    except (ValueError, OSError) as error:
        parser.error(str(error))
