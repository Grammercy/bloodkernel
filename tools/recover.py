#!/usr/bin/env python3
"""Recover pre-existing Clang targets only after reproducing the saved object."""
from pathlib import Path
import json
import os
import shlex
import sys
import tempfile

from translate import BUILD, SCRATCH, digest, publish, run


def recover(obj):
    root, units = BUILD / "arch", BUILD / "arch-units"
    if obj.is_absolute() or ".." in obj.parts or obj.suffix != ".o":
        raise ValueError("expected a target relative to the reference tree")
    name = units / obj
    record = Path(str(name) + ".json")
    if record.exists():
        return
    target = root / obj
    saved = target.parent / ("." + obj.name + ".cmd")
    with saved.open() as stream:
        invocation = stream.readline().split(":=", 1)[1].strip()
    exe, *args = shlex.split(invocation)
    sources = [a for a in args if not a.startswith("-") and a.endswith(".c")]
    if exe != "clang-21" or "-c" not in args or args[args.index("-o") + 1] != str(obj) or len(sources) != 1:
        raise ValueError(f"{obj} does not have a simple saved Clang invocation")
    with tempfile.TemporaryDirectory(prefix="bk-recover-", dir=SCRATCH) as directory:
        temp = Path(directory)
        test = [x for x in args if not x.startswith(("-Wp,-MMD,", "-Wp,-MD,"))]
        test[test.index("-o") + 1] = temp / "test.o"
        run(exe, *test, cwd=root)
        if digest(target) != digest(temp / "test.o"):
            raise ValueError(f"{obj} could not be reproduced")
        test[test.index("-o") + 1] = temp / "unit.bc"
        run(exe, *test, "-emit-llvm", "-Qunused-arguments", cwd=root)
        run("zstd", "-q", "-2", "--single-thread", "unit.bc", cwd=temp)
        data = dict(kind="c", source=sources[0], obj=str(obj), cwd=".", args=args,
                    reference=digest(target), size=target.stat().st_size, recovered=True)
        (temp / "unit.json").write_text(json.dumps(data) + "\n")
        publish(temp / "unit.bc.zst", Path(str(name) + ".bc.zst"))
        publish(temp / "unit.json", record)
        print(f"Recovered {obj} after byte comparison {data['reference']}")


if __name__ == "__main__":
    for argument in sys.argv[1:]:
        recover(Path(argument))
