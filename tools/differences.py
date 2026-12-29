#!/usr/bin/env python3
"""Separate compiler serialization differences from changes introduced by the port."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from backend import codegen, compile_object, llvm_tool
from inventory import records
from reference_args import redirect
from translate import BUILD, ROOT, SCRATCH, digest, expand, run


def rebuild_reference(rec, tree, dest):
    cwd = tree / rec["cwd"]
    if rec["kind"] == "c":
        args = redirect(rec["args"], cwd, dest)
        run("clang-21", *args, cwd=cwd)
    elif rec["kind"] == "rust":
        rustc = ROOT / "tools/arch-bin/rustc" if rec.get("llvm", 21) == 23 else "rustc"
        obj = tree / rec["obj"]
        cmd = obj.with_name("." + obj.name + ".cmd").read_text().splitlines()[0]
        env = dict(os.environ, RUSTC_BOOTSTRAP="1", OBJTREE=str(tree))
        if match := re.search(r"\bRUST_MODFILE=([^ ]+)", cmd):
            env["RUST_MODFILE"] = match[1]
        args = [x for x in rec["args"] if not x.startswith("--emit=")]
        proc = subprocess.run([rustc, *args, "--emit=obj=" + str(dest), "--emit=llvm-bc=" + str(dest.with_suffix(".bc"))],
                              cwd=cwd, capture_output=True, env=env, timeout=600)
        if proc.returncode:
            raise ValueError(proc.stderr.decode(errors="replace")[:1300])
    else:
        raise ValueError("use the assembler hash check for assembly")
    if digest(dest) != rec["reference"]:
        raise ValueError("repeated compiler invocation did not reproduce the captured reference hash")


def sections(path):
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        return {(index, part.name): (part["sh_type"], part["sh_flags"], part["sh_size"],
                                     part["sh_addralign"], part.data() if part["sh_type"] != "SHT_NOBITS" else b"")
                for index, part in enumerate(elf.iter_sections())}


def categorize(left, right, work):
    if digest(left) == digest(right):
        return "identical", []
    a, b = sections(left), sections(right)
    names = sorted({key[1] for key in a.keys() | b.keys() if a.get(key) != b.get(key)})
    stripped = []
    for path in [left, right]:
        dest = work / (path.name + ".stripped")
        run("llvm-objcopy-21", "--strip-debug", path, dest)
        stripped.append(digest(dest))
    return ("debug" if stripped[0] == stripped[1] else "different"), names


def investigate_assembly(rec, tree, port, rebuilt, expected, work):
    name = rec["obj"]
    left, right = work / "reference.o", work / "blood.o"
    for root, path, sha in [(tree, left, rec["reference"]), (rebuilt, right, expected)]:
        status = compile_object(rec, port, path, root, native=False)
        if status["dependencies"] or status["edited"]:
            raise ValueError("expected static, unedited assembly")
        if sha and sha != status["object_hash"]:
            raise ValueError(f"cannot reproduce assembler output in {root.name}")
    raw, changed = categorize(left, right, work)
    processed, sections = categorize(tree / name, rebuilt / name, work)
    if "different" in (raw, processed):
        raise ValueError(f"assembly changed outside debug data: {changed[:10]}, postprocessing: {sections[:10]}")
    return raw, "assembly", "unneeded", ",".join(changed)


def investigate(rec, tree, port, expected, rebuilt):
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="bk-compare-") as directory:
        work = Path(directory)
        if rec["kind"] == "asm":
            return investigate_assembly(rec, tree, port, rebuilt, expected, work)
        original, lowered, direct = (work / name for name in ("original.o", "lowered.o", "direct.o"))
        status = compile_object(rec, port, lowered, tree, native=False)
        if status["edited"] or (expected and expected != status["object_hash"]):
            raise ValueError("source or rebuilt output differs from the recorded build")
        if status["object_hash"] == rec["reference"]:
            return "identical", "unneeded", "unneeded", ""
        rebuild_reference(rec, tree, original)
        raw, changed = categorize(original, lowered, work)
        archive = BUILD / (tree.name + "-units") / (rec["obj"] + ".bc.zst")
        bc = work / "captured.bc"
        expand(archive, bc)
        codegen(rec, bc, direct, tree)
        binary, binary_sections = categorize(direct, lowered, work)
        text = "unneeded"
        if binary != "identical":
            disassembled = work / "independent.ll"
            run(llvm_tool("llvm-dis", rec.get("llvm", 21)), "-preserve-ll-uselistorder", bc, "-o", disassembled)
            codegen(rec, disassembled, direct, tree)
            text, text_sections = categorize(direct, lowered, work)
            if text == "different":
                raise ValueError(f"machine difference from independent LLVM text: {text_sections[:10]}")
        return raw, binary, text, ",".join(changed)


def variants(directory, units):
    with (directory / "validation.tsv").open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            if row["state"] not in ("identical", "compiled"):
                raise ValueError(row["object"])
            if row["state"] != "identical" and (not units or row["object"] in units):
                yield row["object"], row["sha256_or_error"]


def selected(options, captures):
    if options.units:
        for name in options.units:
            yield name, None
    elif options.variant:
        yield from variants(options.port, set())
    else:
        for record in records(options.tree):
            name = record["obj"]
            if name not in captures or record["edited"]:
                raise ValueError(f"unmatched or edited receipt for {name}")
            if record["dependencies"] or record["native"]:
                continue
            if record["kind"] == "asm" or record["object_hash"] != captures[name]["reference"]:
                yield name, record["object_hash"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="arch")
    parser.add_argument("--tree", default="blood")
    parser.add_argument("--variant", action="store_true")
    parser.add_argument("--port", type=Path)
    parser.add_argument("--out", type=Path, default=BUILD / "reports")
    parser.add_argument("--jobs", "-j", type=int, default=2)
    parser.add_argument("units", nargs="*")
    options = parser.parse_args()
    options.port = (options.port or (BUILD / "extra" / options.ref if options.variant else BUILD / "port")).resolve()
    options.out.mkdir(parents=True, exist_ok=True)
    captures = {rec["obj"]: rec for rec in records(options.ref)}
    tasks = list(selected(options, captures))
    print(f"Checking {len(tasks)} objects against LLVM or the reference assembler output", flush=True)

    def compare(pair):
        name, expected = pair
        try:
            return (name, *investigate(captures[name], BUILD / options.ref, options.port, expected, BUILD / options.tree))
        except Exception as exc:
            return name, "failed", "", "", " ".join(str(exc).split())[:1000]

    columns = ["original", "bitcode", "disassembly"]
    counts = {k: Counter() for k in columns}
    with ThreadPoolExecutor(max_workers=options.jobs) as pool, (options.out / "differences.tsv").open("w") as stream:
        print("object", *columns, "original_section_differences", sep="\t", file=stream)
        for i, row in enumerate(pool.map(compare, tasks, buffersize=32), 1):
            print(*row, sep="\t", file=stream)
            for j, key in enumerate(columns, 1):
                counts[key][row[j]] += 1
            if row[1] == "failed" or i % 100 == 0:
                stream.flush()
                print(f"{i}/{len(tasks)}", row if row[1] == "failed" else counts["original"], flush=True)
    result = json.dumps(counts, sort_keys=True, indent=2)
    (options.out / "differences.json").write_text(result + "\n")
    print(result)
    return int(bool(counts["original"]["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
