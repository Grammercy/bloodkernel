#!/usr/bin/env python3
"""Recompile supplemental Blood objects outside their original Kbuild directories."""
import argparse
from collections import Counter
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import csv
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from backend import compile_object
from check import validate
from inventory import extra_files, records
from translate import BUILD, SCRATCH, digest, publish

PLACEHOLDER = "$KERNEL_BUILD/"
S390 = ("cpu_mf-insn.h", "insn-common-asm.h", "fpu-insn-asm.h")


def rows(path):
    result = {}
    with path.open() as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            obj = row["object"]
            if obj in result or not obj.endswith(".o") or Path(obj).is_absolute() or ".." in Path(obj).parts:
                raise ValueError(f"invalid or repeated object in {path}: {obj}")
            result[obj] = row
    return result


def report(path):
    return json.loads(path.read_text())


def verified(port):
    checks = rows(port / "validation.tsv")
    differences = rows(port / "audit/differences.tsv")
    results = Counter(item["state"] for item in checks.values())
    if not checks or results.keys() - {"identical", "compiled"} or results != report(port / "validation.json"):
        raise ValueError(f"{port.name} has incomplete object verification")
    if differences.keys() != {obj for obj, item in checks.items() if item["state"] == "compiled"}:
        raise ValueError(f"{port.name} has missing or unexpected object comparisons")
    for name, item in differences.items():
        if (item["original"] not in ("debug", "different") or
                (item["bitcode"], item["disassembly"]) not in {
                    ("identical", "unneeded"), ("debug", "identical"), ("debug", "debug"),
                    ("different", "identical"), ("different", "debug")}):
            raise ValueError(f"{name}: failed independent compilation")
    counts = report(port / "audit/sources.json")
    totals = counts["counts"]
    if counts["errors"] or totals.get("verified_units", 0) + totals.get("assembler_units", 0) != len(checks):
        raise ValueError(f"{port.name} has an incomplete source audit")
    for name, row in checks.items():
        if not re.fullmatch("[0-9a-f]{64}", row["sha256_or_error"]):
            raise ValueError(f"missing object digest for {name}")
    return checks


def input_files(profile, record):
    if record["kind"] != "asm":
        return {}
    data = BUILD / (profile + "-units") / (record["obj"] + ".s.zst")
    lines = zstd.decompress(data.read_bytes())
    paths = {}
    tree = BUILD / profile
    for name in re.findall(rb'\.incbin\s+"([^"]+)"', lines):
        path = (tree / record["cwd"] / os.fsdecode(name)).resolve(strict=True)
        paths[str(path.relative_to(tree))] = digest(path)
    return paths


def recipe(profile, rec, port):
    def replace(text):
        return text.replace(str(BUILD) + "/", PLACEHOLDER)

    args = []
    flags = iter(rec["args"])
    for item in flags:
        if item in ("-I", "-include", "-imacros", "-isystem", "-iquote", "-idirafter"):
            next(flags)
        elif not item.startswith(("-Wp,-MD,", "-Wp,-MMD,", "-I", "-isystem", "-iquote", "-idirafter")):
            args.append(replace(item))
    if rec["kind"] == "asm" and "gnu" not in rec:
        args.append("-fdebug-compilation-dir=" + str(BUILD / profile / rec["cwd"]))
    path = port / "results" / Path(rec["obj"]).with_suffix(".json")
    extra = {key: rec[key] for key in ("gnu", "llvm") if key in rec}
    return dict(**extra, obj=rec["obj"], source=replace(rec["source"]), cwd=rec["cwd"], args=args, kind=rec["kind"],
                reference=rec["reference"], inputs=input_files(profile, rec), stamp=digest(path))


def prepare(port, checks):
    tree = BUILD / port.name
    plans = (tree / "requested.tsv").read_text().splitlines()
    if len(checks) != len(plans) or checks.keys() != {item.split("\t")[0] for item in plans}:
        raise ValueError(f"{port.name} request and validation tables differ")
    data = {r["obj"]: recipe(port.name, r, port) for r in records(port.name) if r["obj"] in checks}
    if checks.keys() != data.keys():
        raise ValueError(f"{port.name} has missing compiler commands")
    info = port / "profile"
    info.mkdir(exist_ok=True)
    for file in [".config", "fragment", "requested.tsv", "links.tsv"]:
        shutil.copyfile(tree / file, info / file)
    for file in ("gnu-target", "external-as", "unavailable.tsv"):
        if (tree / file).exists():
            shutil.copyfile(tree / file, info / file)
    if "CONFIG_S390=y" in (tree / ".config").read_text().splitlines():
        (info / "asm").mkdir(exist_ok=True)
        for header in S390:
            shutil.copyfile(tree / "asm" / header, info / "asm" / header)
    return data


def verify_files(port, data, checks):
    info = port / "profile"
    plans = (info / "requested.tsv").read_text().splitlines()
    if (len(plans) != len(data) or data.keys() != checks.keys()
            or checks.keys() != {item.split("\t")[0] for item in plans}):
        raise ValueError(f"{port.name} has a different object inventory")
    asm = set()
    issues = []
    for name, rec in data.items():
        path = Path(name)
        kind, _ = validate(port, path, stock=False, edits=False)
        if rec["obj"] != name or rec["kind"] != kind:
            raise ValueError(f"recipe does not match the Blood unit for {name}")
        same = checks[name]["sha256_or_error"] == rec["reference"]
        if same != (checks[name]["state"] == "identical") or (kind == "asm" and not same):
            raise ValueError(f"original hash disagrees with the comparison for {name}")
        if digest(port / "results" / path.with_suffix(".json")) != rec["stamp"]:
            raise ValueError(f"translation changed since replay for {name}")
        if kind == "asm":
            asm.add(name)
    extra_files(port, data.keys(), asm, issues)
    if issues:
        raise ValueError(issues[0])


def rebuild(port, rec, inputs, dest, expected):
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        base = Path(folder)
        tree = base / port.name
        cwd = (tree / rec["cwd"]).resolve()
        if not cwd.is_relative_to(tree):
            raise ValueError("working directory outside profile")
        cwd.mkdir(parents=True)
        include = port / "profile/asm"
        if include.is_dir():
            (tree / "asm").symlink_to(include)
        for path, input_hash in rec["inputs"].items():
            file = tree / path
            if not file.resolve().is_relative_to(tree) or digest(inputs / path) != input_hash:
                raise ValueError(f"expected matching link input {path}")
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inputs / path, file)

        def locate(value):
            return value.replace(PLACEHOLDER, str(base) + "/")

        cmd = dict(rec, args=list(map(locate, rec["args"])), source=locate(rec["source"]))
        output = base / "unit.o"
        status = compile_object(cmd, port, output, tree, native=False)
        if status["object_hash"] != expected:
            raise ValueError("relocated object hash differs")
        if dest:
            publish(output, dest / rec["obj"])


def read_recipes(port):
    return json.loads(zstd.decompress((port / "profile/recipes.json.zst").read_bytes()))


def inspect(port):
    checks = verified(port)
    data = read_recipes(port)
    verify_files(port, data, checks)
    validation = report(port / "audit/replay.json")
    if validation["objects"] != len(checks) or validation["recipes"] != digest(port / "profile/recipes.json.zst"):
        raise ValueError("unverified compiler recipes")
    needed = {name: rec["inputs"] for name, rec in data.items() if rec["inputs"]}
    if needed != validation["requires_link_inputs"]:
        raise ValueError("link inputs and replay inventory disagree")
    if needed:
        from relink import read_spec
        spec = read_spec(port)
        if spec["outputs"] != {path: sha for deps in needed.values() for path, sha in deps.items()}:
            raise ValueError("unverified link recipes")
    return validation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("objects", nargs="*", help="write selected objects into build/replay/<profile>/")
    parser.add_argument("--prepare", action="store_true", help="create and verify recipes using the capture directory")
    parser.add_argument("--inputs", type=Path, help="directory containing required linked images, if any")
    parser.add_argument("-j", "--jobs", type=int, default=2)
    opts = parser.parse_args()
    if not re.fullmatch(r"wide-[A-Za-z0-9_-]+", opts.profile) or (opts.objects and opts.prepare):
        parser.error("use a wide-* profile and prepare all objects together")
    port = BUILD / "extra" / opts.profile
    checks = verified(port)
    data = prepare(port, checks) if opts.prepare else read_recipes(port)
    verify_files(port, data, checks)
    inputs = opts.inputs or BUILD / opts.profile
    dest = BUILD / "replay" / opts.profile if opts.objects else None
    names = opts.objects or list(checks)
    if len(names) != len(set(names)) or set(names) - data.keys():
        parser.error("choose distinct object paths from the profile's requested.tsv")
    def compare(name):
        try:
            rebuild(port, data[name], inputs, dest, checks[name]["sha256_or_error"])
        except Exception as exc:
            return f"{name}: {exc}"

    errors = 0
    with ExitStack() as contexts:
        if not opts.prepare and not opts.inputs and any(data[n]["inputs"] for n in names):
            from relink import materialize, read_spec
            inputs = Path(contexts.enter_context(tempfile.TemporaryDirectory(dir=SCRATCH)))
            materialize(port, data, checks, inputs, read_spec(port))
            print(f"Relinked {len({path for r in data.values() for path in r['inputs']})} embedded inputs from Blood", flush=True)
        missing = {path for name in names for path in data[name]["inputs"] if not (inputs / path).is_file()}
        if missing:
            parser.error(f"missing linked files {sorted(missing)}")
        pool = contexts.enter_context(ThreadPoolExecutor(max_workers=opts.jobs))
        for i, issue in enumerate(pool.map(compare, names, buffersize=32), 1):
            if issue:
                errors += 1
                print(issue[:1000], flush=True)
            if i % 200 == 0:
                print(f"Recompiled {i}/{len(names)} objects, {errors} failures", flush=True)
    if errors:
        raise SystemExit(f"{errors} object replay failures")
    summary = dict(objects=len(names), requires_link_inputs={n: data[n]["inputs"] for n in names if data[n]["inputs"]})
    if opts.prepare:
        archive = port / "profile/recipes.json.zst"
        tmp = archive.with_suffix(".part")
        tmp.write_bytes(zstd.compress(json.dumps(data, sort_keys=True).encode(), level=8))
        tmp.replace(archive)
        summary["recipes"] = digest(archive)
        (port / "audit/replay.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
