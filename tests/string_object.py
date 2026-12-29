#!/usr/bin/env python3
"""Link and run the two real x86-64 kernel string objects in a test process."""
import argparse
from ctypes import create_string_buffer
from pathlib import Path
import random
import struct
import subprocess
import tempfile

from stock_memory import BUILD, INTEGER, POINTER, ROOT, SPECS, prepare, vectors


def cases():
    for index, (name, pattern) in enumerate(SPECS.items()):
        result = "uint32_t" if name in INTEGER else "uint64_t"
        params = ", ".join("uint32_t" if c == "c" else "uint64_t" for c in pattern)
        args = ", ".join(pattern)
        yield f"case {index}: {{"
        for prefix in ["ref", "port"]:
            yield f"    extern {result} {prefix}_{name}({params});"
        yield f"    out->value = port ? port_{name}({args}) : ref_{name}({args});"
        if name in POINTER:
            yield "    if (out->value) out->value -= base;"
        yield "    break;\n}"


def rename(obj, where, prefix):
    names = where / (prefix + ".symbols")
    dest = where / (prefix + ".o")
    names.write_text("".join(f"{s} {prefix}_{s}\n" for s in SPECS))
    subprocess.run(["objcopy", "--redefine-syms=" + str(names), obj, dest], check=True)
    return dest


def compare(args):
    rng = random.Random(7311)
    data = create_string_buffer(1024)
    with tempfile.TemporaryDirectory(dir=BUILD) as folder:
        where = Path(folder)
        (where / "functions.h").write_text("\n".join(cases()) + "\n")
        exe = where / "run"
        ref = rename(args.ref, where, "ref")
        port = rename(args.obj, where, "port")
        subprocess.run(["clang-21", "-Wall", "-Wextra", "-Werror", "-O2", "-no-pie", "-I", where,
                        ROOT / "tests/string_object.c", ref, port, args.ctype, "-o", exe], check=True)
        with subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            for i, name in enumerate(SPECS):
                for row in vectors(rng, args.count):
                    a, b, n, c = prepare(name, row, data)
                    proc.stdin.write(struct.pack("<5I", i, a, b, n, c & 0xffffffff) + data.raw)
            proc.stdin.close()
            actual = proc.stdout.read()
            if proc.wait() or int(actual) != args.count * len(SPECS):
                raise ValueError(f"unexpected test count {actual!r}")
        print(f"PASS {len(SPECS)} kernel functions, {int(actual)} object comparisons, {args.obj}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--obj", type=Path, default=BUILD / "blood/lib/string.o")
    p.add_argument("--ref", type=Path, default=BUILD / "arch/lib/string.o")
    p.add_argument("--ctype", type=Path, default=BUILD / "blood/lib/ctype.o")
    p.add_argument("--count", type=int, default=4096)
    args = p.parse_args()
    if args.count < 1:
        p.error("positive count required")
    compare(args)
