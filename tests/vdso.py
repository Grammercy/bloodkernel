#!/usr/bin/env python3
"""Compare complete vDSOs except for build IDs and check their embedded copies."""
import argparse
from pathlib import Path
from elftools.elf.elffile import ELFFile

BUILD = Path(__file__).resolve().parents[1] / "build"
VDSO = Path("arch/x86/entry/vdso")


def without_id(path):
    data = path.read_bytes()
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        note, = (n for n in elf.get_section_by_name(".note").iter_notes()
                 if n["n_type"] == "NT_GNU_BUILD_ID" and n["n_name"] == "GNU")
        key = bytes.fromhex(note["n_desc"])
        if len(key) != 20 or data.count(key) != 1:
            raise ValueError(f"unexpected GNU build ID in {path}")
        return data.replace(key, bytes(20)), key.hex()


def extract(elf, name):
    symbol, = elf.get_section_by_name(".symtab").get_symbol_by_name(name)
    section = elf.get_section(symbol["st_shndx"])
    start = symbol["st_value"] - section["sh_addr"]
    return section.data()[start:start + symbol["st_size"]]


def compare(base, tree, name):
    dest = ("vdso32" if name == "vdso32" else "vdso64") + "/" + name
    ref, reference_id = without_id(base / VDSO / (dest + ".so"))
    image = tree / VDSO / (dest + ".so")
    actual, actual_id = without_id(image)
    if actual != ref:
        raise ValueError(f"{name} changed outside the GNU build ID")
    data = image.read_bytes()
    with image.with_suffix(".so.dbg").open("rb") as debug, image.with_name(name + "-image.o").open("rb") as stream:
        linked = ELFFile(debug)
        obj = ELFFile(stream)
        raw = extract(obj, "raw_data")
        if raw != data.ljust((len(data) + 4095) & ~4095, b"\0"):
            raise ValueError(f"{name} was not embedded with correct padding")
        exceptions = linked.get_section_by_name("__ex_table")
        if exceptions and extract(obj, "extable") != exceptions.data():
            raise ValueError(f"{name} embedded exception table mismatch")
    print(f"PASS {name} {len(data)} bytes match except build IDs {reference_id} and {actual_id}")
    print(f"PASS {name} embeds this link output with correct padding and exception table")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", nargs="?", default="blood")
    parser.add_argument("--ref", default="arch")
    args = parser.parse_args()
    for flavor in ("vdso32", "vdso64", "vdsox32"):
        compare(BUILD / args.ref, BUILD / args.tree, flavor)
