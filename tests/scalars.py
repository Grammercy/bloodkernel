#!/usr/bin/env python3
"""Compare generated arithmetic under stock Blood with independently extracted LLVM functions."""
import argparse
from collections import Counter
import ctypes as ct
from dataclasses import dataclass
from itertools import product
from pathlib import Path
import random
import json
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from translate import BLOOD, BUILD, PACKAGE, SCRATCH, run

PURE = re.compile(r'^@overflow\(wrap\)\npub fn (k_\w+)\(([^()]*)\) -> (u8|u16|u32|u64|bool) \{\n(.*?)^\}',
                  re.M | re.S | re.ASCII)
TYPES = {"bool": ct.c_bool, "u8": ct.c_uint8, "u16": ct.c_uint16, "u32": ct.c_uint32, "u64": ct.c_uint64}


@dataclass
class Candidate:
    unit: Path
    symbol: str
    params: str
    args: list[str]
    result: str
    body: str

    def declaration(self, index):
        return (f'@overflow(wrap)\n@export("bk_{index}")\n'
                f'pub fn export_{index}({self.params}) -> {self.result} {{\n{self.body}}}\n')


def collect(port, units):
    base = port / "src"
    files = [base / Path(name).with_suffix(".blood") for name in units] if units else sorted(base.rglob("*.blood"))
    for src in files:
        unit = src.relative_to(base).with_suffix(".o")
        for name, args, result, body in PURE.findall(src.read_text()):
            if not args or "Kernel." in body or not re.search(r"\bv\d+(?:_\w+)?\b", body):
                continue
            types = [v.split(": ")[1] for v in args.split(", ")]
            if not all(v in TYPES for v in types):
                continue
            yield Candidate(unit, name, args, types, result, body)


def vectors(types, seed):
    widths = [1 if ty == "bool" else int(ty[1:]) for ty in types]
    if sum(widths) <= 16:
        yield from product(*(range(1 << width) for width in widths))
        return
    ranges = [list(dict.fromkeys(x % (1 << b) for x in
                                 (0, 1, 2, 3, 4, 7, 8, 9, 10, 15, 16, 31, 32, 63, 64, 99, 100,
                                  127, 128, 255, 256, 4095, 4096, (1 << (b-1)) - 1, 1 << (b-1), -2, -1)))
              for b in widths]
    if len(ranges) <= 2:
        yield from product(*ranges)
    else:
        for i, row in enumerate(ranges):
            for value in row:
                yield tuple(value if j == i else 0 for j in range(len(widths)))
    rng = random.Random(seed)
    for _ in range(1024):
        yield tuple(rng.getrandbits(w) for w in widths)


def reference(records, tree, path):
    rows = []
    versions = set()
    for i, rec in enumerate(records):
        file = BUILD / (tree + "-units") / (str(rec.unit) + ".bc.zst")
        versions.add(json.loads(file.with_suffix("").with_suffix(".json").read_text()).get("llvm", 21))
        rows.append(f"{file}\t{rec.symbol}\tref_{i}\n")
    oracle = BUILD / ("llvm23" if 23 in versions else "") / "scalar-oracle"
    with path.open("wb") as stream:
        subprocess.run([oracle], input="".join(rows).encode(), stdout=stream, check=True)
    return [int(n) for n in re.findall(rb"^define .*? @ref_(\d+)\(", path.read_bytes(), re.M)]


def compare(records, ids, ref, directory, details):
    project = directory / "project"
    project.mkdir()
    (project / "package.blood").write_text(PACKAGE)
    code = "namespace linux_unit\n\n" + "\n".join(records[i].declaration(i) for i in ids)
    (project / "pure.blood").write_text(code)
    library = directory / "stock.so"
    run(BLOOD, "build", "linux_unit", "--emit", "cdylib", "-o", library, cwd=project)
    stock = ct.CDLL(str(library))
    trap = stock.blood_last_trap_code
    trap.restype = ct.c_int
    counts = Counter()
    for i in ids:
        rec = records[i]
        a = getattr(ref, f"ref_{i}")
        b = getattr(stock, f"bk_{i}")
        a.argtypes = b.argtypes = [TYPES[x] for x in rec.args]
        a.restype = b.restype = TYPES[rec.result]
        n = 0
        for args in vectors(rec.args, 7311 + i):
            expected, actual = a(*args), b(*args)
            status = trap()
            if status or expected != actual:
                raise AssertionError(f"{rec.unit} {rec.symbol}{args}: stock {actual}, trap {status}, reference {expected}")
            n += 1
        counts["functions"] += 1
        counts["comparisons"] += n
        counts["has_branches"] += "match pc" in rec.body
        details.write(f"{rec.unit}\t{rec.symbol}\t{n}\n")
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=Path, default=BUILD / "port")
    parser.add_argument("--tree", default="arch")
    parser.add_argument("--out", type=Path, default=BUILD / "scalar-tests.tsv")
    parser.add_argument("--batch", type=int, default=80)
    parser.add_argument("units", nargs="*")
    args = parser.parse_args()
    candidates = list(collect(args.port, args.units))
    print(f"Candidate functions with scalar expressions and arguments: {len(candidates)}", flush=True)
    with tempfile.TemporaryDirectory(dir=SCRATCH) as temp, args.out.open("w") as details:
        d = Path(temp)
        details.write("object\tfunction\tcomparisons\n")
        selected = reference(candidates, args.tree, d / "ref.ll")
        if not selected:
            raise ValueError("no eligible scalar functions")
        print(f"Eligible integer-only reference functions: {len(selected)}", flush=True)
        run("clang-21", "-Wno-override-module", "-O0", "-shared", "-fPIC", "-x", "ir", d / "ref.ll",
            "-o", d / "ref.so")
        ref = ct.CDLL(str(d / "ref.so"))
        total = Counter()
        for start in range(0, len(selected), args.batch):
            folder = d / str(start)
            folder.mkdir()
            total.update(compare(candidates, selected[start:start + args.batch], ref, folder, details))
            details.flush()
            print("PASS", dict(total), flush=True)


if __name__ == "__main__":
    main()
