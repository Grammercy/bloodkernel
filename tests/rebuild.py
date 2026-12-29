#!/usr/bin/env python3
"""Recompile edits in a mount namespace without writing into the source tree."""
from pathlib import Path
import json
import os
import subprocess
import tempfile

from edits import CORDIC, POW, SQRT, ROOT, BUILD, change, digest, rodata

SYS = "kernel/sys.o"
SHIFT = 7311


def shift_uptime(source):
    field = "let v24: u64 = v19 + v23\n                Kernel.write_i64(v24, v0_info)"
    return change(source, field, field.replace("v19 + v23", f"v19 + {SHIFT}u64"))


def overlay_make(tree, edits, *goals, native=True, port=BUILD / "port"):
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        work = Path(temp)
        env = dict(os.environ, BK_TREE=tree, BK_PORT=str(port), BK_OVERLAY=temp,
                   BK_NATIVE=str(int(native)))
        for name, edit in edits.items():
            path = Path(name).with_suffix(".blood")
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(edit((port / "src" / path).read_text()))
        subprocess.run([ROOT / "tools/isolated", *goals], cwd=ROOT, check=True, env=env)


def receipt(tree, obj):
    return json.loads((BUILD / (tree + "-units") / (obj + ".json")).read_text())


def unchanged(source):
    return source


def test():
    name = "test-rebuild"
    tree = BUILD / name
    goals = (CORDIC, POW, SQRT, SYS)
    overlay_make(name, {}, "olddefconfig", native=False)
    overlay_make(name, {}, *goals, native=False)
    edits = {
        CORDIC: lambda text: change(text, "[2949120,", "[2949121,"),
        POW: lambda text: change(text, "v11_result = v10 * v5_result", "v11_result = v10 + v5_result"),
        SYS: shift_uptime,
    }
    before = {obj: digest(tree / obj) for obj in goals}
    other = (tree / SQRT).stat().st_mtime_ns
    if rodata(tree / CORDIC) != 2949120:
        raise AssertionError("unexpected original CORDIC table")
    try:
        overlay_make(name, edits, *goals, native=False)
        for obj in edits:
            if not receipt(name, obj)["edited"] or digest(tree / obj) == before[obj]:
                raise AssertionError(f"missed edit to {obj}")
        if rodata(tree / CORDIC) != 2949121:
            raise AssertionError("unexpected edited CORDIC table")
        print("PASS Kbuild applied arithmetic, table and sysinfo edits", flush=True)
    finally:
        overlay_make(name, dict.fromkeys(edits, unchanged), *goals, native=False)
    for obj in goals:
        if digest(tree / obj) != before[obj] or receipt(name, obj)["edited"]:
            raise AssertionError(f"restoring {obj} did not restore its hash")
    if (tree / SQRT).stat().st_mtime_ns != other:
        raise AssertionError("unrelated square root object was rebuilt")
    print("PASS restored original hashes and left int_sqrt.o untouched")


if __name__ == "__main__":
    test()
