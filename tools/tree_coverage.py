#!/usr/bin/env python3
"""Map kernel source paths to the Kbuild inputs that actually read them."""
import argparse
from collections import Counter, defaultdict
import csv
import json
import os
from pathlib import Path
import re

from inventory import BUILD, HOST, HOST_PROGRAMS, SUFFIXES, records
from translate import digest

SOURCE = BUILD / "linux"
HEADERS = {".h", ".inc"}
DEPENDENCY = re.compile(r"^\s+" + re.escape(str(SOURCE)) + r"/(\S+\.(?:c|S|s|rs|inc|h))\s", re.M)


def verified(port, name, origin):
    obj = Path(name)
    stamp = port / "results" / obj.with_suffix(".json")
    result = json.loads(stamp.read_text())
    if not result["stock_checked"] or result["obj"] != name or result["origin"] != origin:
        raise ValueError(f"unverified unit {stamp}")
    if digest(port / "src" / obj.with_suffix(".blood")) != result["source_hash"]:
        raise ValueError(f"edited source for {stamp}")
    if result["kind"] != "asm" and digest(port / "abi" / obj.with_suffix(".abi.zst")) != result["abi_hash"]:
        raise ValueError(f"edited ABI for {stamp}")


def inputs(profile, captured):
    tree = BUILD / profile
    port = BUILD / "port" if profile == "arch" else BUILD / "extra" / profile
    chosen = None
    if profile != "arch":
        chosen = {line.split("\t")[0] for line in (tree / "requested.tsv").read_text().splitlines()}
        if not captured:
            with (port / "validation.tsv").open() as stream:
                built = {r["object"] for r in csv.DictReader(stream, delimiter="\t")
                         if r["state"] in {"identical", "compiled"}}
            if chosen != built:
                raise ValueError(f"{profile} has {len(chosen ^ built)} unverified or unexpected objects")
    seen, roots, included = set(), set(), set()
    for rec in records(profile):
        name = rec["obj"]
        if chosen is not None and name not in chosen:
            continue
        seen.add(name)
        path = (tree / rec["cwd"] / rec["source"]).resolve()
        if path.is_relative_to(SOURCE):
            origin = str(path.relative_to(SOURCE))
            if not captured:
                verified(port, name, origin)
            roots.add(origin)
        obj = tree / name
        cmd = obj.with_name("." + obj.name + ".cmd")
        if cmd.is_file():
            text = cmd.read_text(errors="replace")
            included.update(os.path.normpath(item) for item in DEPENDENCY.findall(text))
        elif not name.endswith(".kallsyms.o") and not captured:
            raise ValueError(f"missing dependency list for {name}")
    if not captured:
        if chosen is None:
            chosen = set((BUILD.parent / "evidence/arch.objects").read_text().splitlines())
        if chosen != seen:
            raise ValueError(f"missing or unexpected captures for {profile}: {len(chosen ^ seen)}")
    return seen, roots, included - roots


def outside(name):
    if name.startswith((*HOST, "Documentation/", "samples/", "usr/gen_init_cpio.c")) or name.removesuffix(".c") in HOST_PROGRAMS:
        return "support-or-example"
    if name.endswith(".lds.S"):
        return "link-script"
    if name.startswith("arch/") and not name.startswith("arch/x86/"):
        return "other-architecture"
    return "outside-recorded-inputs"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variants", nargs="*")
    parser.add_argument("--captured", action="store_true", help="plan further work without asserting translations")
    parser.add_argument("--out", type=Path, default=BUILD / "source-coverage")
    opts = parser.parse_args()
    if any(not re.fullmatch(r"wide-[a-zA-Z0-9_-]+", v) for v in opts.variants):
        parser.error("expected a wide-* profile")
    opts.out.mkdir(exist_ok=True, parents=True)
    readers = defaultdict(list)
    summary = {}
    for profile in ["arch", *opts.variants]:
        seen, roots, included = inputs(profile, opts.captured)
        summary[profile] = dict(objects=len(seen), roots=len(roots), included=len(included))
        for role, files in (("root", roots), ("included", included)):
            for name in files:
                readers[name].append((profile, role))
    counts = {"source": Counter(), "header": Counter()}
    missing = []
    with (opts.out / "paths.tsv").open("w") as table:
        print("path\trole\tprofiles", file=table)
        for path in sorted(SOURCE.rglob("*")):
            if path.suffix not in SUFFIXES | HEADERS or not path.is_file():
                continue
            name = str(path.relative_to(SOURCE))
            kind = "header" if path.suffix in HEADERS else "source"
            first = readers.get(name)
            if first:
                tree, how = first[0]
                role = ("arch-" if tree == "arch" else "extra-") + how
            else:
                role = outside(name)
                if kind == "source" and role in ("outside-recorded-inputs", "other-architecture"):
                    missing.append(name)
            counts[kind][role] += 1
            fields = ",".join(p + "/" + r for p, r in first or [])
            print(name, role, fields, sep="\t", file=table)
    (opts.out / "unassigned.txt").write_text("".join(n + "\n" for n in missing))
    report = dict(mode="capture" if opts.captured else "verified", profiles=summary, counts=counts,
                  unassigned=Counter("/".join(n.split("/")[:2]) for n in missing))
    (opts.out / "coverage.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(counts, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
