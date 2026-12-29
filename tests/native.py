#!/usr/bin/env python3
"""Execute the kernel objects with no-op tracing and return thunks on the host."""
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile

here = Path(__file__).resolve().parent
seed = random.Random(7311)
cases = [(n, exp) for n in [0, 1, 2, 3, 5, 64, 2**32, 2**64 - 1]
         for exp in [0, 1, 2, 3, 5, 63, 64, 2**32 - 1]]
cases += [(n**2 + d, 7) for n in [2, 3, 4, 9, 16, 46340, 65535, 2**32 - 1] for d in [-1, 0, 1]]
cases += [(seed.getrandbits(64), seed.getrandbits(32)) for _ in range(10000)]
if len(sys.argv) != 3:
    sys.exit("usage: native.py int_pow.o int_sqrt.o")
for obj in sys.argv[1:]:
    symbols = subprocess.check_output(["llvm-nm-21", "--undefined-only", obj], text=True)
    undefined = {s.split()[-1] for s in symbols.splitlines()}
    if undefined - {"__fentry__", "__x86_return_thunk"}:
        sys.exit(f"unexpected kernel dependencies in {obj}: {undefined}")
    if "TLS" in subprocess.check_output(["readelf", "-Wr", obj], text=True):
        sys.exit(f"unexpected thread-local storage in {obj}")
with tempfile.TemporaryDirectory() as work:
    exe = Path(work) / "native"
    subprocess.run(["clang-21", "-no-pie", here / "native.c", *sys.argv[1:], "-o", exe], check=True)
    lines = subprocess.check_output([exe], text=True, timeout=30,
                                    input="".join(f"{x} {y}\n" for x, y in cases)).splitlines()
    for (x, y), line in zip(cases, lines, strict=True):
        expect = f"{pow(x, y, 2**64)} {math.isqrt(x)}"
        if line != expect:
            sys.exit(f"input {x} {y}: {line} differs from {expect}")
print(f"PASS {len(cases)} cases each for int_pow and int_sqrt in {' '.join(sys.argv[1:])}")
