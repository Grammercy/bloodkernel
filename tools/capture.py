#!/usr/bin/env python3
"""Record the actual target compiler invocations and their optimized inputs."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from reference_args import redirect

args = sys.argv[1:]
rust = Path(sys.argv[0]).name == "rustc"
gnu = os.environ.get("BK_GNU_TARGET")
compiler = "rustc" if rust else f"{gnu}-gcc" if gnu else "clang-21"


def direct():
    os.execvp(compiler, [compiler, *args])


if rust:
    obj = next((x.removeprefix("--emit=obj=") for x in args if x.startswith("--emit=obj=")), "")
elif "-c" in args and "-o" in args and "-E" not in args and "-S" not in args:
    obj = args[args.index("-o") + 1]
else:
    direct()
if not obj.endswith(".o") or obj.startswith(("/dev/", "/tmp/")):
    direct()
root = Path(os.environ["BK_OBJ"])
target = Path(obj).resolve()
sources = [x for i, x in enumerate(args)
           if not x.startswith("-") and x.endswith((".c", ".rs", ".S", ".s", ".bc"))
           and (not i or args[i - 1] not in {"-include", "-imacros"})]
if not target.is_relative_to(root) or len(sources) != 1:
    direct()
source = sources[0]
kind = "rust" if rust else "asm" if source.endswith((".S", ".s")) else "c"
unit = target.relative_to(root)
base = Path(os.environ["BK_UNITS"]) / unit
base.parent.mkdir(parents=True, exist_ok=True)
name = str(base)
suffix = ".s" if kind == "asm" or gnu else ".bc"
capture = name + suffix
tmp = capture + ".part"
record = dict(kind=kind, source=source, obj=str(unit), cwd=str(Path.cwd().relative_to(root)), args=args)
if gnu:
    if rust:
        sys.exit("unexpected Rust input in a GNU assembly profile")
    record.update(kind="asm", gnu=gnu, frontend=kind)


def run(cmd):
    res = subprocess.run(cmd)
    if res.returncode:
        sys.exit(res.returncode)


if rust:
    version = subprocess.check_output([compiler, "-vV"], text=True).splitlines()
    record["llvm"] = int(next(line.split()[2].split(".")[0] for line in version if line.startswith("LLVM version: ")))
    run([compiler, *args, "--emit=llvm-bc=" + tmp])
else:
    run([compiler, *args])
    extra = redirect(args, Path.cwd(), tmp)
    if kind == "asm":
        extra[extra.index("-c")] = "-E"
    elif gnu:
        extra[extra.index("-c")] = "-S"
    else:
        extra.append("-emit-llvm")
    run([compiler, *extra, "-w"] if gnu else [compiler, *extra, "-Qunused-arguments", "-w"])
record["reference"] = hashlib.file_digest(target.open("rb"), "sha256").hexdigest()
record["size"] = target.stat().st_size
run(["zstd", "-qf", "-2", "--single-thread", tmp, "-o", tmp + ".zst"])
os.replace(tmp + ".zst", capture + ".zst")
os.unlink(tmp)
Path(name + ".json.part").write_text(json.dumps(record) + "\n")
os.replace(name + ".json.part", name + ".json")
