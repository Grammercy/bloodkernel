#!/usr/bin/env python3
"""Check executable edits to arithmetic, data, and three forms of assembler."""
import argparse
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from backend import compile_object
from translate import BIN, BUILD, digest, expand

POW, SQRT, CORDIC = ("lib/math/" + name + ".o" for name in ("int_pow", "int_sqrt", "cordic"))
DELAY, WEIGHT = "arch/x86/lib/delay.o", "arch/x86/lib/hweight.o"


def clone(port, work, name):
    for folder, suffix in (("src", ".blood"), ("abi", ".abi.zst"), ("results", ".json")):
        relative = folder / Path(name).with_suffix(suffix)
        if folder == "abi" and name == WEIGHT:
            continue
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(port / relative, work / relative)
    return work / "src" / Path(name).with_suffix(".blood")


def build(work, name):
    rec = json.loads((BUILD / "arch-units" / (name + ".json")).read_text())
    obj = work / "objects" / name
    compile_object(rec, work, obj, BUILD / "arch", native=False)
    return obj


def execute(work):
    exe = work / "native"
    subprocess.run(["clang-21", "-no-pie", ROOT / "tests/native.c",
                    work / "objects" / POW, work / "objects" / SQRT, "-o", exe], check=True)
    return subprocess.check_output([exe], input="3 5\n", text=True, timeout=5).split()


def expect(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}: {actual} != {expected}")
    print(f"PASS {label} {actual}")


def change(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"expected one occurrence of {before}")
    return text.replace(before, after)


def section(obj, name):
    with obj.open("rb") as f:
        return ELFFile(f).get_section_by_name(name).data()


def rodata(obj):
    return struct.unpack_from("<I", section(obj, ".rodata"))[0]


def popcount(work):
    obj = build(work, WEIGHT)
    exe = work / "count"
    source = """
        extern unsigned __sw_hweight32(unsigned);
        asm(".text\\n.globl __x86_return_thunk\\n__x86_return_thunk:\\nret");
        int main(void) { return __sw_hweight32(~0U); }
    """
    subprocess.run(["clang-21", "-no-pie", obj, "-x", "c", "-", "-o", exe],
                   text=True, input=source, check=True)
    return subprocess.run([exe], timeout=5).returncode


def assembler(port, work, exponent, original):
    exponent.write_text(change(original, r'\x22GPL\x22', r'\x22BKT\x22'))
    data = section(build(work, POW), ".export_symbol")
    expect(data[:4], b"BKT\0", "module assembler changed the export tag")
    exponent.write_text(original)
    expect(section(build(work, POW), ".export_symbol")[:4], b"GPL\0", "original export tag")

    delay = clone(port, work, DELAY)
    first = section(build(work, DELAY), ".text")
    delay.write_text(change(delay.read_text(), 'text_asm_pause: str = "pause"',
                            'text_asm_pause: str = "nop; nop"'))
    last = section(build(work, DELAY), ".text")
    expect(first.count(b"\xf3\x90"), 1, "one pause instruction")
    expect(last == first.replace(b"\xf3\x90", b"\x90\x90"), True, "inline assembler changed pause to two nops")

    weight = clone(port, work, WEIGHT)
    expect(popcount(work), 32, "assembled hweight32 of all ones")
    weight.write_text(change(weight.read_text(), '["$$24", "%eax"]', '["$$25", "%eax"]'))
    expect(popcount(work), 16, "assembled hweight32 with one more right shift")


def test(port, work):
    exponent = clone(port, work, POW)
    clone(port, work, SQRT)
    table = clone(port, work, CORDIC)
    original = exponent.read_text()
    build(work, SQRT)
    original_hash = digest(build(work, POW))
    expect(execute(work), ["243", "1"], "generated power and square root")
    exponent.write_text(change(original, "v11_result = v10 * v5_result", "v11_result = v10 + v5_result"))
    build(work, POW)
    expect(execute(work), ["86", "1"], "edited multiply to add")
    exponent.write_text(original)
    expect(digest(build(work, POW)), original_hash, "restored object")
    expect(execute(work), ["243", "1"], "restored behavior")
    arctan = table.read_text()
    expect(rodata(build(work, CORDIC)), 2949120, "original arctangent entry")
    table.write_text(change(arctan, "[2949120,", "[2949121,"))
    expect(rodata(build(work, CORDIC)), 2949121, "edited arctangent entry")
    assembler(port, work, exponent, original)
    abi = work / "pow.abi"
    expand(work / "abi/lib/math/int_pow.abi.zst", abi)
    for before, after in [("v11_result = v10 * v5_result", "v11_result = v10 ** v5_result"),
                          ("v11_result = v10 * v5_result", ""), ("continue(15, 2)", "continue(15, 3)")]:
        exponent.write_text(change(original, before, after))
        result = subprocess.run([BIN / "lower", exponent, abi, work / "invalid.ll"],
                                text=True, capture_output=True)
        if result.returncode != 1 or (work / "invalid.ll").exists():
            raise AssertionError(f"invalid edit was accepted: {after}")
        print("PASS rejected", result.stderr.strip().split(": ", 1)[-1])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=Path, default=BUILD / "port")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        test(args.port.resolve(), Path(temp))
