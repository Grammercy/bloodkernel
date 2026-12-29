#!/usr/bin/env python3
"""Exercise every distinct fixed-point input and check the two-field x86 ABI."""
from pathlib import Path
import random
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def evaluate(obj, cases):
    with tempfile.TemporaryDirectory() as work:
        exe = Path(work) / "cordic"
        subprocess.run(["clang-21", "-no-pie", HERE / "cordic.c", obj, "-o", exe], check=True)
        return subprocess.check_output([exe], text=True, timeout=30,
                                       input="".join(f"{d}\n" for d in cases)).splitlines()


def main(argv):
    if len(argv) < 2:
        sys.exit("usage: cordic.py reference.o translated.o ...")
    rng = random.Random(7311)
    cases = list(range(-32768, 32768))
    cases.extend([-(2**31), 2**31 - 1])
    cases.extend(rng.randrange(-(2**31), 2**31) for _ in range(10000))
    expected = evaluate(argv[0], cases)
    for obj in argv[1:]:
        actual = evaluate(obj, cases)
        for d, a, b in zip(cases, actual, expected, strict=True):
            if a != b:
                sys.exit(f"{obj} {d} degrees: {a} differs from {b}")
        print(f"PASS {obj} matched {argv[0]} on all {len(cases)} inputs")


if __name__ == "__main__":
    main(sys.argv[1:])
