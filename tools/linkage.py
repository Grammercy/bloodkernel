#!/usr/bin/env python3
"""Trace linked code back to target compiler receipts and compare module membership."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import subprocess

from inventory import BUILD, RELEASE, ROOT, copy_source, records

BOOT = ("arch/x86/boot/setup.elf", "arch/x86/boot/compressed/vmlinux")
PREPARATION = {"scripts/mod/empty.o", "rust/build_error.o"}
BTF = ".tmp_vmlinux1.btf.o"


def read_traces(tree):
    base = tree / ".links"
    traces = {}
    for file in sorted(base.rglob("*.json")):
        rec = json.loads(file.read_text())
        if str(file.relative_to(base).with_suffix("")) != rec["target"]:
            raise ValueError(f"misplaced linker trace {file}")
        traces[rec["target"]] = rec["inputs"]
    return traces


def archive(tree):
    names = subprocess.check_output(["llvm-ar-21", "t", "vmlinux.a"], cwd=tree, text=True)
    return [os.path.normpath(s) for s in names.splitlines()]


def manifest(tree, name):
    return [os.path.normpath(x) for x in (tree / name).with_suffix(".mod").read_text().splitlines()]


def compare_module(tree, ref, name, links, problems):
    stem = name.removesuffix(".ko")
    objects = [stem + ".o", stem + ".mod.o", ".module-common.o"]
    if links.get(name) != objects:
        problems.append(f"{name}: expected {objects}, got {links.get(name)}")
    members = manifest(tree, name)
    if members != manifest(ref, name):
        problems.append(f"{name}: different .mod membership or order")
    if members != links.get(objects[0], [objects[0]]):
        problems.append(f"{name}: LLD read inputs other than those in .mod")
    return len(members)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ref", default="arch")
    p.add_argument("--tree", default="blood")
    p.add_argument("--out", type=Path, default=BUILD / "reports")
    p.add_argument("modules", nargs="*", help="check only these modules for a partial build")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    tree = BUILD / args.tree
    ref = BUILD / args.ref
    links = read_traces(tree)
    receipts = {r["obj"]: r for r in records(args.tree)}
    names = args.modules or (ROOT / "evidence/arch.modules").read_text().splitlines()
    problems, counts = [], Counter()
    consumers = defaultdict(set)
    edges = set()
    reached = set()

    def visit(node, owner):
        if (node, owner) in reached:
            return
        reached.add((node, owner))
        if node in receipts:
            consumers[node].add(owner)
            return
        if node == BTF:
            return
        if node in links:
            children = links[node]
            kind = "link"
        else:
            src = copy_source(tree, node)
            children = [src] if src else []
            kind = "objcopy"
        if not children:
            problems.append(f"{node}: no link, compiler receipt or objcopy input for {owner}")
        for child in children:
            edges.add((node, kind, child))
            visit(child, owner)

    for name in names:
        counts["module_members"] += compare_module(tree, ref, name, links, problems)
        counts["modules"] += 1
        visit(name, name)

    if not args.modules:
        actual = archive(tree)
        counts["built_in_members"] = len(actual)
        if actual != archive(ref) or actual != links.get("vmlinux.o"):
            problems.append("vmlinux.a and LLD input order do not match the reference")
        for goal in ("vmlinux", *BOOT):
            visit(goal, goal)
        for name in links:
            if re.fullmatch(r"\.tmp_vmlinux[1-3]", name):
                visit(name, "symbol-table-link")
            elif name.endswith((".so.dbg", "/realmode.elf", "/purgatory.ro")):
                visit(name, name)
            elif name.endswith(".ko") and name not in consumers and (name, name) not in reached:
                problems.append(f"extra linked module {name}")
        for name in sorted(receipts.keys() - consumers.keys()):
            if name in PREPARATION:
                consumers[name].add("build-preparation")
            else:
                problems.append(f"compiled but unaccounted for: {name}")
        for name in sorted(links.keys() - {x[0] for x in reached}):
            problems.append(f"link not checked: {name}")
        signed = BUILD / "reference/usr/lib/modules" / RELEASE
        for file in ("modules.builtin", "modules.order"):
            order = (tree / file).read_text().splitlines()
            if order != (ref / file).read_text().splitlines():
                problems.append(f"different {file} than the reference")
            expected = (signed / file).read_text().splitlines()
            if file == "modules.order":
                order = ["kernel/" + s.removesuffix(".o") + ".ko" for s in order]
            counts[file] = len(order)
            counts[file + "_signed_index_differences"] = sum(a != b for a, b in zip(order, expected)) + abs(len(order) - len(expected))
            if set(order) != set(expected):
                problems.append(f"different {file} membership than signed package")
    counts["linker_traces"] = len(links)
    counts["unique_compiler_inputs"] = len(consumers)
    counts["edges"] = len(edges)
    with (args.out / "link-edges.tsv").open("w") as stream:
        print("output\tstep\tinput", file=stream)
        for edge in sorted(edges):
            print(*edge, sep="\t", file=stream)
    with (args.out / "link-owners.tsv").open("w") as stream:
        print("object\tconsumer", file=stream)
        for name, users in sorted(consumers.items()):
            for user in sorted(users):
                print(name, user, sep="\t", file=stream)
    report = json.dumps(dict(counts=counts, errors=len(problems)), indent=2, sort_keys=True)
    (args.out / "linkage.json").write_text(report + "\n")
    (args.out / "link-issues.log").write_text("".join(issue + "\n" for issue in problems))
    print(report)
    if problems:
        print("\n".join(problems[:10]))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
