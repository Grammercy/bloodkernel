#!/usr/bin/env python3
"""Compile one generated Blood unit to a freestanding kernel object."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from assembly import assemble, render
import inputs
import bootdata
import ksyms
import stock
from translate import BIN, BUILD, ROOT, SCRATCH, check_stock, digest, expand, run

NATIVE = {
    "lib/math/int_pow.o": "int_pow",
    "lib/math/int_sqrt.o": "int_sqrt",
    "lib/math/cordic.o": "cordic_calc_iq",
}


def native_body(ir, name):
    body = (stock.OUTPUT / (name + ".body")).read_text()
    text = ir.read_text()
    if name == "cordic_calc_iq":
        head, body = body.split("\n", 1)
        table = head.removeprefix("@arctan_table = ")
        pattern = r"(^@arctan_table = [^\n]*?constant \[18 x i32\] )\[i32 [^\]]+\]"
        text, count = re.subn(pattern, lambda m: m[1] + table, text, flags=re.M)
        if count != 1:
            raise ValueError("missing CORDIC lookup table")
    pattern = r"(^define [^\n]*?@" + name + r"\([^\n]*\{\n).*?^}"
    text, count = re.subn(pattern, lambda m: m[1] + body + "}", text, flags=re.M | re.S)
    if count != 1:
        raise ValueError(f"expected one definition for {name}")
    if "@llvm.ctlz.i64(" in body and not re.search(r"^declare .*@llvm\.ctlz\.i64\(", text, re.M):
        text += "\ndeclare i64 @llvm.ctlz.i64(i64, i1 immarg)\n"
    ir.write_text(text)


def llvm_tool(name, version):
    if version == 23:
        return ROOT / "tools/arch-bin" / (name + "-23")
    if version == 21:
        return name + "-21"
    raise ValueError(f"unsupported LLVM version {version}")


def codegen(rec, ir, dest, objtree):
    if rec["kind"] == "rust":
        run(llvm_tool("llc", rec.get("llvm", 21)), "-filetype=obj", "-O2", "-code-model=kernel", "-relocation-model=static",
            "-mcpu=x86-64", ir, "-o", dest, cwd=objtree / rec["cwd"])
        return
    args = [x for x in rec["args"] if not x.startswith(("-Wp,-MMD,", "-Wp,-MD,"))]
    args[args.index("-o") + 1] = str(dest)
    at = args.index(rec["source"])
    args[at:at + 1] = ["-x", "ir", str(ir)]
    run("clang-21", *args, "-Qunused-arguments", "-Xclang", "-disable-llvm-passes",
        cwd=objtree / rec["cwd"])


def compile_object(rec, port, dest, objtree, native=True):
    obj = Path(rec["obj"])
    if obj.is_absolute() or ".." in obj.parts:
        raise ValueError("invalid object name")
    src = port / "src" / obj.with_suffix(".blood")
    abi = port / "abi" / obj.with_suffix(".abi.zst")
    stamp = json.loads((port / "results" / obj.with_suffix(".json")).read_text())
    if stamp["kind"] != rec["kind"] or stamp["obj"] != rec["obj"]:
        raise ValueError("mismatched unit record")
    version = stamp.get("llvm", 21)
    if rec.get("llvm", version) != version:
        raise ValueError("mismatched LLVM version")
    src_hash = digest(src)
    edited = stamp["source_hash"] != src_hash
    dest.parent.mkdir(exist_ok=True, parents=True)
    override = NATIVE.get(rec["obj"]) if native else None
    if native and os.environ.get("BK_STOCK_LIB") == "1":
        import stock_calls
        if rec["obj"] in stock_calls.UNITS:
            override = "stock:" + rec["obj"]
    dependencies = []
    with tempfile.TemporaryDirectory(prefix="bk-compile-", dir=SCRATCH) as temp:
        work = Path(temp)
        if rec["kind"] == "asm":
            if ksyms.is_kallsyms(obj):
                dependencies = ksyms.render(obj, objtree, src, work / "unit.s", work)
            else:
                render(src, work / "unit.s", work)
                dependencies = bootdata.resolve_assembly(obj, work / "unit.s", objtree, rec["cwd"])
            assemble(rec, work / "unit.s", dest, objtree)
        else:
            if edited or not stamp["stock_checked"]:
                shutil.copyfile(src, work / "unit.blood")
                check_stock(work)
            if digest(abi) != stamp["abi_hash"]:
                raise ValueError(f"modified kernel ABI file {abi}")
            expand(abi, work / "unit.abi")
            ir = work / "kernel.ll"
            materialized, dependencies = inputs.resolve(obj, objtree, src, work)
            run(BIN / "lower", materialized, work / "unit.abi", ir, cwd=work)
            if edited or override:
                ir.write_text(re.sub(r"^ *uselistorder(?:_bb)? [^\n]*\n", "", ir.read_text(), flags=re.M))
            if override and override.startswith("stock:"):
                stock_calls.generate(src, work, ir, rec["obj"])
            elif override:
                if edited:
                    raise ValueError(f"{src} has a native definition. Edit native/{obj.with_suffix('.blood')}")
                native_body(ir, override)
            if edited or override:
                run(llvm_tool("opt", version), "-passes=verify", "-disable-output", ir, cwd=work)
            codegen(dict(rec, llvm=version), ir, dest, objtree)
    return dict(obj=str(obj), kind=rec["kind"], edited=edited, native=override, source_hash=src_hash,
                object_hash=digest(dest), size=dest.stat().st_size, dependencies=dependencies)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="arch")
    parser.add_argument("--port", type=Path, default=BUILD / "port")
    parser.add_argument("--out", type=Path, default=BUILD / "objects")
    parser.add_argument("--generated-only", action="store_true")
    parser.add_argument("units", nargs="+")
    config = parser.parse_args()
    for name in config.units:
        entry = BUILD / (config.tree + "-units") / (name + ".json")
        ref = json.loads(entry.read_text())
        status = compile_object(ref, config.port.resolve(), config.out.resolve() / name,
                                BUILD / config.tree, not config.generated_only)
        same = status["object_hash"] == ref["reference"]
        print(name, "exact" if same else f'{status["size"]} vs {ref["size"]}', status["native"] or "", flush=True)


if __name__ == "__main__":
    main()
