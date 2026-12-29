#!/usr/bin/env python3
"""Audit the compiler manifest against Kbuild and the distribution package."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import sys

import assembly
import ksyms
import translate
from translate import BUILD, ROOT, METRICS, digest, provenance

RELEASE = "7.3.11-arch1-2"
HOST = ("scripts/", "tools/", "arch/x86/tools/", "arch/x86/boot/tools/")
HOST_PROGRAMS = {"drivers/accessibility/speakup/genmap", "drivers/accessibility/speakup/makemapdata"}
LINK = {"ld.lld-21", "ld.lld", "objcopy", "llvm-objcopy-21", "ln", "cp"}
SUFFIXES = {".c", ".S", ".s", ".rs"}
COLUMNS = ["object", "kind", "origin", "stage", "native", *METRICS, "source_sha256",
           "abi_sha256", "reference_object_sha256", "rebuilt_object_sha256", "byte_match",
           "capture_sha256", "postprocess_sha256"]


def records(tree):
    base = BUILD / (tree + "-units")
    for path in sorted(base.rglob("*.o.json")):
        record = json.loads(path.read_text())
        if str(path.relative_to(base).with_suffix("")) != record["obj"] or ".." in Path(record["obj"]).parts:
            raise ValueError(f"misplaced unit record {path}")
        yield record


def copy_source(tree, name):
    target = tree / name
    cmd = target.with_name("." + target.name + ".cmd")
    if not cmd.is_file():
        return None
    with cmd.open() as stream:
        line = stream.readline().partition(":=")[2].strip()
    if name.endswith(".stub.o") and line.startswith("llvm-strip-21 "):
        line = line.rsplit("; ", 1)[-1]
    args = shlex.split(line.partition(";")[0])
    if len(args) < 3 or args[0] != "objcopy" or os.path.normpath(args[-1]) != name:
        return None
    return os.path.normpath(args[-2])


def btf_problem(path, kernel):
    from elftools.elf.elffile import ELFFile
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        sections = list(elf.iter_sections())
        if (elf["e_type"] != "ET_REL" or elf["e_machine"] != "EM_X86_64" or
                [s.name for s in sections] != ["", ".BTF", ".shstrtab"] or
                sections[1]["sh_type"] != "SHT_PROGBITS" or sections[1]["sh_flags"] != 2):
            return "expected an x86-64 data-only BTF object"
        data = sections[1].data()
    if kernel.exists():
        with kernel.open("rb") as stream:
            section = ELFFile(stream).get_section_by_name(".BTF")
            if section is None or section.data() != data:
                return "BTF payload does not match the linked kernel"
    return None


def classify(tree, targets, port=None):
    sources = set()
    prefix = str(BUILD / "linux") + "/"
    include = re.compile(r"^\s+" + re.escape(prefix) + r"([^\s]+\.(?:c|s|S|rs|h|inc))\s", re.M)
    classified = Counter()
    unexplained = {}
    for path in sorted(tree.rglob("*.o")):
        name = str(path.relative_to(tree))
        cmd = path.with_name("." + path.name + ".cmd")
        if name in targets:
            classified["compiler"] += 1
            if cmd.exists():
                text = cmd.read_text(errors="replace")
                if port is None:
                    sources.update(os.path.normpath(s) for s in include.findall(text))
                else:
                    source = port / "src" / Path(name).with_suffix(".blood")
                    args = text.partition("\n")[0].split()
                    inputs = [os.path.normpath(a) for a in args if a.endswith(".blood")]
                    if inputs != [str(source)]:
                        unexplained[name] = f"unexpected Kbuild inputs {inputs}"
            elif not ksyms.is_kallsyms(name):
                unexplained[name] = "missing Kbuild command"
            continue
        if re.fullmatch(r"\.tmp_vmlinux[0-9]+\.btf\.o", name):
            if problem := btf_problem(path, tree / "vmlinux"):
                unexplained[name] = problem
            classified["btf"] += 1
            continue
        if name.startswith(HOST):
            classified["host"] += 1
            continue
        program = name.removesuffix(".o")
        if program in HOST_PROGRAMS:
            link = path.with_name("." + path.stem + ".cmd")
            command = shlex.split(link.read_text().partition(":=")[2])
            if command[:1] == ["clang-21"] and command[-3:] == ["-o", program, name] and (tree / program).is_file():
                classified["host"] += 1
                continue
        invocation = ""
        if cmd.exists():
            with cmd.open(errors="replace") as f:
                invocation = f.readline().partition(":=")[2].strip()
        tool = invocation.split(" ", 1)[0]
        if tool == str(ROOT / "tools/target/ld.lld"):
            tool = "ld.lld-21"
        if tool == "llvm-strip-21" and copy_source(tree, name) in targets:
            tool = "objcopy"
        if tool in LINK:
            classified[tool] += 1
        else:
            unexplained[name] = invocation[:260]
    return dict(classified), unexplained, sources


def inventory_sources(out, roots, included):
    classes = Counter()
    tree = BUILD / "linux"
    with (out / "source-files.tsv").open("w") as stream:
        print("path\trole", file=stream)
        for path in sorted(tree.rglob("*")):
            if path.suffix not in SUFFIXES | {".h", ".inc"} or not path.is_file():
                continue
            key = str(path.relative_to(tree))
            if key in roots:
                role = "translation-root"
            elif key in included:
                role = "included"
            elif key.startswith((*HOST, "Documentation/", "samples/", "usr/gen_init_cpio.c")) or key.removesuffix(".c") in HOST_PROGRAMS:
                role = "support-or-example"
            elif key.endswith(".lds.S"):
                role = "link-script"
            elif key.startswith("arch/") and not key.startswith("arch/x86/"):
                role = "other-architecture"
            else:
                role = "outside-recorded-inputs"
            classes[("header:" if path.suffix in {".h", ".inc"} else "") + role] += 1
            print(f"{key}\t{role}", file=stream)
    return dict(classes)


def compare_modules(tree, out, label, issues):
    package = set((ROOT / "evidence/arch.modules").read_text().splitlines())
    installed = {str(p.relative_to(tree)) for p in tree.rglob("*.ko")}
    missing = sorted(package - installed)
    extra = sorted(installed - package)
    (out / f"{label}.module-diff").write_text("".join(f"-{x}\n" for x in missing) +
                                             "".join(f"+{x}\n" for x in extra))
    if missing or extra:
        issues.append(f"{label} differs from the signed package by {len(missing)} missing and {len(extra)} extra modules")
    return {"package": len(package), "built": len(installed), "missing": len(missing), "extra": len(extra)}


def compare_exports(ref, tree, out, label, issues=None):
    def exports(root):
        return {tuple(line.split("\t")) for line in (root / "Module.symvers").read_text().splitlines()}
    expected, actual = exports(ref), exports(tree)
    diff = ["-" + "\t".join(line) for line in sorted(expected - actual)]
    diff += ["+" + "\t".join(line) for line in sorted(actual - expected)]
    (out / f"{label}.exports.diff").write_text("".join(line + "\n" for line in diff))
    if diff and issues is not None:
        issues.append(f"{len(diff)} export differences")
    left, right = ({row[1:] for row in rs} for rs in (expected, actual))
    return {"expected": len(expected), "actual": len(actual), "differences": len(diff),
            "missing_without_crc": len(left - right), "extra_without_crc": len(right - left)}


def translation_problem(rec, result, origin, header, capture_hash, port, identity, asm_identity, tool_hash):
    obj = Path(rec["obj"])
    kind = rec["kind"]
    src = port / "src" / obj.with_suffix(".blood")
    abi = port / "abi" / obj.with_suffix(".abi.zst")
    if kind == "asm":
        key = assembly.translation_key(capture_hash, asm_identity, header, rec)
    else:
        if rec.get("llvm", 21) != result.get("llvm", 21):
            return "LLVM version mismatch"
        if rec.get("llvm", 21) != 21:
            identity = translate.tool_id(rec["llvm"])
            tool_hash = sha256(identity.encode()).hexdigest()
        key = translate.translation_key(capture_hash, identity, header, obj)
    if (result["kind"] != kind or result["obj"] != rec["obj"] or result["origin"] != origin
            or not result["stock_checked"]):
        return "unverified translation or mismatched unit identity"
    if (result["key"] != key or result.get("capture_hash") != capture_hash
            or (kind != "asm" and result.get("tools_hash") != tool_hash)):
        return "translation inputs have changed"
    if not src.is_file() or digest(src) != result["source_hash"]:
        return "missing or edited Blood source"
    if kind != "asm" and (not abi.is_file() or digest(abi) != result["abi_hash"]):
        return "missing or edited ABI"
    if kind == "asm" and result["object_hash"] != rec["reference"]:
        return "assembler object does not match"
    return None


def extra_files(port, targets, assembly_targets, issues):
    for folder, suffix in (("src", ".blood"), ("abi", ".abi.zst"), ("results", ".json")):
        root = port / folder
        expected = targets - assembly_targets if folder == "abi" else targets
        actual = {str(p.relative_to(root)).removesuffix(suffix) + ".o" for p in root.rglob("*" + suffix)}
        for name in sorted(actual - expected):
            issues.append(f"{name}: unclaimed {folder} file")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage", choices=("captured", "translated", "compiled"), default="compiled")
    ap.add_argument("--live", action="store_true", help="report an incomplete, running build")
    ap.add_argument("--port", type=Path, default=BUILD / "port")
    ap.add_argument("--ref", default="arch")
    ap.add_argument("--tree", default="blood")
    ap.add_argument("--out", type=Path, default=BUILD / "reports")
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    port = args.port.resolve()
    ref, tree = BUILD / args.ref, BUILD / args.tree
    compiled = args.stage == "compiled"
    outputs = {r["obj"]: r for r in records(args.tree)} if compiled else {}
    issues, roots, targets, asm_targets = [], set(), set(), set()
    langs, stages, totals, identical, native = Counter(), Counter(), Counter(), Counter(), []
    if args.stage != "captured":
        identity = translate.tool_id()
        tool_hash = sha256(identity.encode()).hexdigest()
        asm_identity = assembly.tool_id()
    with (out / "objects.tsv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for rec in records(args.ref):
            name, kind = rec["obj"], rec["kind"]
            obj = Path(name)
            origin, header = provenance(rec, ref)
            roots.add(origin)
            targets.add(name)
            if kind == "asm":
                asm_targets.add(name)
            langs[kind] += 1
            row = dict(object=name, kind=kind, origin=origin, stage="captured",
                       reference_object_sha256=rec["reference"])
            suffix = ".s.zst" if kind == "asm" else ".bc.zst"
            archive = BUILD / (args.ref + "-units") / (name + suffix)
            if not archive.is_file():
                issues.append(f"{name}: missing capture")
            else:
                row["capture_sha256"] = digest(archive)
            stamp = port / "results" / obj.with_suffix(".json")
            if stamp.is_file() and args.stage != "captured" and "capture_sha256" in row:
                result = json.loads(stamp.read_text())
                problem = translation_problem(rec, result, origin, header, row["capture_sha256"], port,
                                              identity, asm_identity, tool_hash)
                if problem:
                    issues.append(f"{name}: {problem}")
                else:
                    row.update(stage="translated", source_sha256=result["source_hash"],
                               abi_sha256=result.get("abi_hash", ""))
                    if kind == "asm":
                        totals.update({"assembly_" + k: v for k, v in result["statements"].items()})
                    else:
                        for field in METRICS:
                            if field in result:
                                row[field] = result[field]
                                totals[field] += result[field]
            if name in outputs:
                status = outputs[name]
                if status["kind"] != kind or status["source_hash"] != row.get("source_sha256") or status["edited"]:
                    issues.append(f"{name}: rebuilt from a different source")
                elif not (tree / obj).is_file():
                    issues.append(f"{name}: compiler output disappeared")
                else:
                    equal = rec["reference"] == status["object_hash"]
                    if equal:
                        identical[kind] += 1
                    if status.get("native"):
                        native.append(status["native"])
                    row.update(stage="compiled", rebuilt_object_sha256=status["object_hash"],
                               byte_match=int(equal), native=status.get("native") or "",
                               postprocess_sha256=digest(tree / obj))
            writer.writerow(row)
            stages[row["stage"]] += 1
    summary = dict(release=RELEASE, goal=args.stage, languages=dict(langs), stages=dict(stages),
                   totals=dict(totals), identical_objects=dict(identical), native=sorted(native))
    if not targets:
        issues.append("no target compiler records")
    if len(targets) != stages[args.stage]:
        issues.append(f"{len(targets) - stages[args.stage]} units have not reached {args.stage}")
    if compiled and outputs.keys() - targets:
        issues.append(f"unrecognized compiler outputs: {sorted(outputs.keys() - targets)}")
    if args.stage != "captured":
        extra_files(port, targets, asm_targets, issues)
    for label, base in [(args.ref, ref)] + ([(args.tree, tree)] if compiled else []):
        classified, unknown, included = classify(base, targets, port if base == tree else None)
        (out / f"{label}.unexplained.json").write_text(json.dumps(unknown, indent=2) + "\n")
        if unknown:
            issues.append(f"{label} has {len(unknown)} unexplained object files")
        if (base / "include/config/kernel.release").read_text().strip() != RELEASE:
            issues.append(f"unexpected release in {base}")
        if not (base / "arch/x86/boot/bzImage").is_file():
            issues.append(f"no boot image for {label}")
        summary[label] = dict(objects=classified, unexplained=len(unknown),
                              modules=compare_modules(base, out, label, issues))
        if base == ref:
            summary["source_files"] = inventory_sources(out, roots, included)
        signed = BUILD / "headers/usr/lib/modules" / RELEASE / "build"
        if (base / "Module.symvers").is_file():
            summary[label]["signed_exports"] = compare_exports(signed, base, out, label)
    if compiled:
        if (tree / ".config").read_bytes() != (ref / ".config").read_bytes():
            issues.append("the two build configurations differ")
        if (tree / "Module.symvers").exists() and (ref / "Module.symvers").exists():
            summary["exports"] = compare_exports(ref, tree, out, "translation", issues)
        else:
            issues.append("missing Module.symvers")
    summary["issues"] = len(issues)
    (out / "issues.log").write_text("".join(x + "\n" for x in issues))
    report = json.dumps(summary, sort_keys=True, indent=2)
    (out / "coverage.json").write_text(report + "\n")
    print(report)
    if issues:
        print("\n".join(issues[:12]), file=sys.stderr)
    return int(bool(issues) and not args.live)


if __name__ == "__main__":
    sys.exit(main())
