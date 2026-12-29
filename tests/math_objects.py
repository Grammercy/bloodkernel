#!/usr/bin/env python3
"""Test actual x86-64 objects with both states of the GCD static key."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
UNITS = ["lib/math/" + s for s in ("gcd", "lcm", "div64", "int_log", "rational", "polynomial", "reciprocal_div")]
UNITS.append("kernel/time/timeconv")
SYMBOLS = """gcd efficient_ffs_key lcm lcm_not_zero iter_div_u64_rem intlog2 intlog10
rational_best_approximation reciprocal_value reciprocal_value_adv polynomial_calc
__pfx_polynomial_calc time64_to_tm""".split()


def enable_fast_path(src, dst):
    data = bytearray(src.read_bytes())
    with src.open("rb") as stream:
        elf = ELFFile(stream)
        jumps = elf.get_section_by_name(".rela__jump_table")
        symbols = elf.get_section(jumps["sh_link"])
        start, dest, key = list(jumps.iter_relocations())
        code = elf.get_section_index(".text")
        if any(symbols.get_symbol(r["r_info_sym"])["st_shndx"] != code for r in [start, dest]):
            raise ValueError("unexpected jump table sections")
        if not symbols.get_symbol(key["r_info_sym"]).name.endswith("_efficient_ffs_key"):
            raise ValueError("unexpected static key")
        at = elf.get_section(code)["sh_offset"] + start["r_addend"]
    width = {0xeb: 2, 0xe9: 5}.get(data[at])
    if not width or int.from_bytes(data[at+1:at+width], "little", signed=True) + start["r_addend"] + width != dest["r_addend"]:
        raise ValueError("jump instruction does not match its relocation pair")
    data[at:at+width] = b"\x90" * width
    dst.write_bytes(data)


def objects(where, prefix, base, shards):
    mapping = where / (prefix + ".map")
    mapping.write_text("".join(f"{s} {prefix}_{s}\n" for s in SYMBOLS))
    files = {}
    for name in UNITS:
        source = (base / name / "bound.o") if shards else (base / (name + ".o"))
        path = where / (prefix + "_" + Path(name).name + ".o")
        subprocess.run(["objcopy", "--redefine-syms=" + str(mapping), source, path], check=True)
        files[name] = path
    return files


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ref", type=Path, default=BUILD / "arch")
    p.add_argument("--tree", type=Path, default=BUILD / "blood")
    p.add_argument("--shards", action="store_true")
    p.add_argument("--count", type=int, default=65536)
    args = p.parse_args()
    if not 81 <= args.count < 2**32:
        p.error("choose at least 81 inputs and fewer than 2^32")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        where = Path(tmp)
        ref = objects(where, "ref", args.ref, False)
        port = objects(where, "port", args.tree, args.shards)
        for enabled in (False, True):
            if enabled:
                for tree in (ref, port):
                    current = tree["lib/math/gcd"]
                    enabled_obj = current.with_suffix(".fast.o")
                    enable_fast_path(current, enabled_obj)
                    tree["lib/math/gcd"] = enabled_obj
            exe = where / "run"
            subprocess.run(["clang-21", "-O2", "-Wall", "-Wextra", "-Werror", "-no-pie",
                            ROOT / "tests/math_objects.c", *ref.values(), *port.values(), "-o", exe], check=True)
            print(f"efficient_ffs={enabled}", flush=True)
            subprocess.run([exe, str(args.count)], check=True, timeout=120)


if __name__ == "__main__":
    main()
