#!/usr/bin/env python3
"""Move one LLVM 23 assembly section by editing its Blood declaration."""
import argparse
from compression import zstd
import io
import json
from pathlib import Path
import tempfile

from elftools.elf.elffile import ELFFile

from edits import BUILD, build, change, clone, digest
from sources import inspect

UNIT = "drivers/android/binder/rust_binder_main.o"


def entry(path, phase):
    with path.open("rb") as handle:
        elf = ELFFile(handle)
        name = f".initcall{phase}.init"
        if elf.get_section_by_name(name)["sh_size"] != 4:
            raise ValueError("expected a single relative initcall")
        if elf.get_section_by_name(f".initcall{13 - phase}.init") is not None:
            raise ValueError("the other registration section survived")
        table = elf.get_section_by_name(".rela" + name)
        symbols = elf.get_section(table["sh_link"])
        item, = table.iter_relocations()
        symbol = symbols.get_symbol(item["r_info_sym"])
        if symbol.name != "__rust_binder_init" or item["r_offset"] or item["r_addend"]:
            raise ValueError("registration lost its target")
        print(f"PASS {name} references {symbol.name}", flush=True)


def exercise(port, work):
    source = clone(port, work, UNIT)
    obj = Path(UNIT)
    data = source.read_bytes()
    abi = zstd.decompress((work / "abi" / obj.with_suffix(".abi.zst")).read_bytes())
    stamp = json.loads((work / "results" / obj.with_suffix(".json")).read_text())
    metrics = inspect(abi, data, stamp, io.StringIO())
    if metrics["assembly_groups"] != 1 or metrics["module_asm"] != 7:
        raise ValueError("expected all seven lines of the Binder assembly group")
    group, = [row for row in abi.split(b"\n") if row.startswith(b"@T\t")]
    for replacement, expected in [(b"module asm(", "incomplete separation"),
                                  (group + b"\n" + group, "empty assembly group"),
                                  (b"", "assembler line without a target")]:
        try:
            inspect(abi.replace(group, replacement, 1), data, stamp, io.StringIO())
        except ValueError as error:
            if expected not in str(error):
                raise
            print(f"PASS rejected {error}", flush=True)
        else:
            raise AssertionError(f"accepted malformed ABI, expected {expected}")
    first = build(work, UNIT)
    entry(first, 6)
    original = digest(first)
    source.write_text(change(data.decode(), ".initcall6.init", ".initcall7.init"))
    entry(build(work, UNIT), 7)
    source.write_bytes(data)
    if digest(build(work, UNIT)) != original:
        raise AssertionError("restored object differs")
    print("PASS restoring Binder source restored the complete object", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=Path, default=BUILD / "port")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=BUILD) as folder:
        exercise(args.port.resolve(), Path(folder))
