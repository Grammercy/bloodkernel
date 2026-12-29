#!/usr/bin/env python3
"""Exercise the stock compiler option, its kernel objects, and its rebuild scope."""
import os
import subprocess

from rebuild import ROOT, BUILD, digest, receipt
from stock_calls import UNITS

NAME = "test-stock"
TREE = BUILD / NAME
UNCHANGED = "lib/ctype.o"


def compile_set(enabled, *targets):
    env = dict(os.environ, BK_TREE=NAME, BK_STOCK_LIB=str(int(enabled)), BK_NATIVE="1")
    subprocess.run([ROOT / "tools/isolated", *targets], cwd=ROOT, env=env, check=True)


def build(enabled):
    compile_set(enabled, UNCHANGED, *sorted(UNITS))
    for name in UNITS:
        status = receipt(NAME, name)
        want = "stock:" + name if enabled else None
        if status["edited"] or status["native"] != want:
            raise ValueError(f"{name} used {status['native']}, expected {want}")
    return {name: digest(TREE / name) for name in UNITS}


def main():
    compile_set(False, "olddefconfig")
    before = build(False)
    timestamp = (TREE / UNCHANGED).stat().st_mtime_ns
    try:
        active = build(True)
        if active == before:
            raise AssertionError("enabling the stock compiler had no effect")
        subprocess.run([ROOT / "tests/string_object.py", "--count", "8192", "--obj", TREE / "lib/string.o",
                        "--ctype", TREE / UNCHANGED], check=True)
        subprocess.run([ROOT / "tests/math_objects.py", "--tree", TREE], check=True)
    finally:
        restored = build(False)
    if restored != before or (TREE / UNCHANGED).stat().st_mtime_ns != timestamp:
        raise AssertionError("compiler toggle did not restore its initial state or rebuilt an unrelated object")
    print(f"PASS stock compiler built {sum(UNITS.values())} definitions in {len(UNITS)} objects and restored all hashes")


if __name__ == "__main__":
    main()
