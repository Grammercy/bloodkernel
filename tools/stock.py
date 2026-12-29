#!/usr/bin/env python3
"""Extract pure functions from the release Blood compiler's executable IR."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
NATIVE = ROOT / "native"
OUTPUT = Path(os.environ.get("BK_NATIVE_DIR", BUILD / "native"))
FUNCTIONS = {
    "int_pow": ("i64", "i64", "i32"),
    "int_sqrt": ("i64", "i64"),
    "cordic_calc_iq": ("i64", "i32"),
}


def body(shard, symbol, name):
    bitcode = subprocess.check_output(["llvm-extract-21", "--func=" + symbol, shard, "-o", "-"])
    ir = subprocess.check_output(["opt-21", "-passes=default<O2>,strip", "-S"], input=bitcode).decode()
    match = re.search(r'^define [^\n]* (i\d+) @"?blood\$[^\n(]+\(([^\n)]*)\).*?\{\n(.*?)^}', ir, re.M | re.S)
    if not match:
        raise ValueError("missing optimized definition for " + symbol)
    result, args, code = match.groups()
    sig = (result, *(p.split()[0] for p in args.split(", ") if p))
    types = FUNCTIONS[name]
    if sig != types:
        raise ValueError(f"ABI mismatch in {symbol}: {sig} vs {types}")
    if name == "cordic_calc_iq":
        constants = set(re.findall(r"@qconst_val_[a-f0-9]+", code))
        if len(constants) != 1:
            raise ValueError("expected one CORDIC lookup table")
        key = constants.pop()
        match = re.search("^" + key + r" = .*constant \[18 x i32\] (\[i32 -?\d+(?:, i32 -?\d+){17}\])",
                          shard.read_text(), re.M)
        if not match:
            raise ValueError("CORDIC table does not fit the kernel layout")
        code = "@arctan_table = " + match[1] + "\n" + code.replace(key, "@arctan_table")
    if re.search(r"@(?!(?:llvm\.ctlz\.i64|arctan_table)\b)|[!#]|\basm\b|\balloca\b", code):
        raise ValueError(f"unexpected outside dependency or unchecked stack use in {symbol}\n{code}")
    return code


def compile_stock():
    OUTPUT.mkdir(exist_ok=True, parents=True)
    blood = os.environ.get("BLOOD", str(Path.home() / ".blood/bin/blood"))
    with tempfile.TemporaryDirectory(dir=OUTPUT) as temp:
        dest = Path(temp) / "ir"
        project = Path(temp) / "native"
        shutil.copytree(NATIVE, project, ignore=shutil.ignore_patterns(".blood"))
        subprocess.run([blood, "build", "linux_native.main", "--emit", "ir", "-o", dest],
                       cwd=project, check=True, env=dict(os.environ, BLOOD_CPU="generic", BLOOD_JOBS="1"))
        found = set()
        for shard in dest.glob("*.ll"):
            for symbol, name in re.findall(r'^define [^\n]* @(blood\$linux_native_linux_native\.(\w+)\$\w+)\(', shard.read_text(), re.M):
                if name not in FUNCTIONS:
                    continue
                if name in found:
                    raise ValueError(f"multiple definitions of {name}")
                code = body(shard, symbol, name)
                fragment = OUTPUT / (name + ".body")
                if not fragment.is_file() or fragment.read_text() != code:
                    fragment.write_text(code)
                print(f"{name}  {symbol}")
                found.add(name)
        if found != FUNCTIONS.keys():
            raise ValueError(f"unreachable native definitions: {FUNCTIONS.keys() - found}")


if __name__ == "__main__":
    compile_stock()
