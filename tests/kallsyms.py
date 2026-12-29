#!/usr/bin/env python3
"""Check generated names, offsets, order, compression and final x86 object bytes."""
from pathlib import Path
import random
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ksyms
from translate import BUILD, SCRATCH, digest, run

MAP = BUILD / "headers/usr/lib/modules/7.3.11-arch1-2/build/System.map"
ORACLE = BUILD / "arch/scripts/kallsyms"
FLAGS = ["-g", "-gdwarf-5", "-m64", "-Wa,-mrelax-relocations=no"]


def ties(path):
    lines = ["00000000000000ff A ignored", "0000000000000100 T _text", "0000000000000110 n local"]
    for kind in "twWT":
        for name in ("a", "_a", "__start_data", "__data_end", "__a", "same"):
            lines.append(f"00000000000000fe {kind} {name}")
            lines.append(f"0000000000000101 {kind} {name}")
    rng = random.Random(73)
    for i in range(1024):
        name = "".join(rng.choices("abcdefghijklmnopqrstuvwxyz_1234567890", k=400 if i < 21 else 32))
        lines.append(f"{i + 256:016x} T {name}")
    rng.shuffle(lines)
    path.write_text("\n".join(lines) + "\n")


def check(name, data):
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        work = Path(folder)
        obj = Path(".tmp_vmlinux2.kallsyms.o")
        source = obj.with_suffix(".S")
        symbols = work / ".tmp_vmlinux2.syms"
        data(symbols)
        with (work / source).open("wb") as stream:
            run(ORACLE, "--all-symbols", "--pc-relative", symbols, cwd=work, stdout=stream)
        program = work / "generator.blood"
        program.write_text(ksyms.program())
        output = work / "translated.s"
        ksyms.render(obj, work, program, output, work)
        raw = output.read_bytes().partition(b"\n")[2]
        if raw != (work / source).read_bytes():
            raise ValueError(f"symbol table mismatch for {name}")
        run("clang-21", *FLAGS, "-c", source, "-o", "ref.o", cwd=work)
        run("clang-21", *FLAGS, "-x", "assembler", "-c", output, "-o", obj, cwd=work)
        if digest(work / "ref.o") != digest(work / obj):
            raise ValueError(f"symbol object mismatch for {name}")
        print(f"PASS {name} {len(symbols.read_bytes().splitlines())} rows, {len(raw)} assembly bytes, identical object", flush=True)


check("empty", lambda path: path.touch())
check("ties, unsigned wrap and long names", ties)
check("signed package map", lambda path: shutil.copyfile(MAP, path))
