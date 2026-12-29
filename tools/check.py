#!/usr/bin/env python3
"""Check a Blood source distribution without a Linux tree or any captured objects."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import tempfile

import assembly
from inventory import extra_files
import ksyms
from translate import BLOOD, BUILD, ROOT, SCRATCH, check_stock, digest, run


def unit(name):
    path = Path(name)
    if path.is_absolute():
        path = path.resolve().relative_to((ROOT / "kernel").resolve())
    elif path.parts and path.parts[0] == "kernel" and (ROOT / path).is_file():
        path = path.relative_to("kernel")
    if path.suffix not in (".blood", ".o") or ".." in path.parts:
        raise ValueError(f"expected a relative .blood or .o path, got {name}")
    return path.with_suffix(".o")


def check_compiler(src, obj, kind):
    with tempfile.TemporaryDirectory(prefix="bk-check-", dir=SCRATCH) as folder:
        work = Path(folder)
        shutil.copyfile(src, work / "unit.blood")
        if kind != "asm":
            check_stock(work)
            return
        if ksyms.is_kallsyms(obj):
            shutil.copyfile(ksyms.SOURCES / "package.blood", work / "package.blood")
        else:
            (work / "package.blood").write_text(assembly.PACKAGE)
            shutil.copyfile(assembly.RUNTIME, work / "runtime.blood")
        run(BLOOD, "--no-color", "check", cwd=work)


def validate(port, obj, stock, edits, source_only=False):
    stamp = port / "results" / obj.with_suffix(".json")
    source = port / "src" / obj.with_suffix(".blood")
    data = json.loads(stamp.read_text())
    kind = data["kind"]
    if data["obj"] != str(obj) or kind not in ("asm", "c", "rust"):
        raise ValueError(f"inconsistent object record for {obj}")
    if not data.get("stock_checked"):
        raise ValueError(f"missing original Blood check for {obj}")
    if not source_only and kind != "asm" and digest(port / "abi" / obj.with_suffix(".abi.zst")) != data["abi_hash"]:
        raise ValueError(f"ABI digest mismatch for {obj}")
    changed = digest(source) != data["source_hash"]
    if changed and not edits:
        raise ValueError(f"edited {source}, use --edits to check changes")
    if stock or changed:
        check_compiler(source, obj, kind)
    return kind, changed


def release_objects(path):
    names = [unit(n) for n in path.read_text().splitlines()]
    if not names or len(set(names)) != len(names):
        raise ValueError("expected a non-empty inventory of unique objects")
    expected = {name.removesuffix(".ko") + ".mod.o" for name in
                (ROOT / "evidence/arch.modules").read_text().splitlines()}
    actual = {str(name) for name in names if name.name.endswith(".mod.o")}
    if actual != expected:
        raise ValueError(f"expected exactly {len(expected)} module records, {len(actual ^ expected)} differ")
    for name in ("init/main.o", "rust/kernel.o", "arch/x86/boot/header.o", "arch/x86/boot/compressed/piggy.o"):
        if Path(name) not in names:
            raise ValueError(f"missing release input {name}")
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=Path, default=BUILD / "port")
    parser.add_argument("--source-only", action="store_true", help="skip the optional release archives")
    parser.add_argument("--stock", action="store_true", help="rerun the installed Blood compiler")
    parser.add_argument("--edits", action="store_true", help="allow and type-check edited Blood files")
    parser.add_argument("--jobs", "-j", type=int, default=4)
    parser.add_argument("units", nargs="*", help="check only the given .o or .blood paths")
    options = parser.parse_args()
    port = options.port.resolve()
    names = [unit(name) for name in options.units] if options.units else release_objects(ROOT / "evidence/arch.objects")
    totals = Counter()
    assembly_units = set()
    changed = 0

    def one(obj):
        try:
            return validate(port, obj, options.stock, options.edits, options.source_only)
        except Exception as error:
            raise ValueError(f"{obj}: {error}") from error

    with ThreadPoolExecutor(max_workers=options.jobs) as pool:
        for i, (obj, (kind, edit)) in enumerate(zip(names, pool.map(one, names, buffersize=64), strict=True), 1):
            totals[kind] += 1
            changed += int(edit)
            if kind == "asm":
                assembly_units.add(str(obj))
            if i % 1000 == 0:
                print(f"Verified {i}/{len(names)} packages", flush=True)
    if not options.units:
        issues = []
        extra_files(port, set(map(str, names)), assembly_units, issues)
        if issues:
            raise ValueError("\n".join(issues[:20]))
    print(json.dumps(dict(packages=len(names), original_inputs=totals, edited=changed,
                          checked_abi=not options.source_only,
                          fresh_compiler_checks=len(names) if options.stock else changed), sort_keys=True))


if __name__ == "__main__":
    main()
