#!/usr/bin/env python3
"""Exercise the module comparison with independent changes to code, data and relocations."""
from io import BytesIO
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from loadable import load, differences

SOURCE = """
.text
.globl probe
.type probe,@function
probe:
    movl $9, %eax
    call external
    call other
    ret
.size probe, .-probe
.data
.quad probe
.quad 17
.bss
.zero 64
.section .modinfo,"a",@progbits
.asciz "srcversion=ABCD"
.section .BTF,"",@progbits
.byte 3
"""


def module(source):
    data = subprocess.check_output(["clang-21", "-c", "-x", "assembler", "-", "-o", "-"], input=source.encode())
    return load(BytesIO(data))


def main():
    baseline = module(SOURCE)
    tests = [
        ("", "", set()),
        ("$9", "$8", {"code"}),
        ("call external\n    call other", "call other\n    call external", {"code_relocations"}),
        (".quad probe", ".quad probe+4", {"data_relocations"}),
        (".quad 17", ".quad 18", {"data"}),
        (".zero 64", ".zero 63", {"data"}),
        (".globl probe", ".weak probe", {"symbols", "data_relocations"}),
        ("ABCD", "DCBA", {"metadata"}),
        (".byte 3", ".byte 7", {"btf"}),
    ]
    for old, new, expected in tests:
        updated = module(SOURCE.replace(old, new))
        actual = differences(baseline, updated)
        if actual.keys() != expected:
            raise ValueError(f"replacing {old!r} with {new!r} gave {actual}, expected {expected}")
        label = " ".join(old.split()) or "unchanged input"
        print(f'PASS {label} -> {",".join(sorted(expected)) or "unchanged"}')


if __name__ == "__main__":
    main()
