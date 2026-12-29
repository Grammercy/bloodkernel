#!/usr/bin/env python3
"""Select and translate additional source roots outside the Arch build."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from backend import compile_object
import assembly
from inventory import records, translation_problem
from translate import BUILD, ROOT, SCRATCH, digest, provenance, tool_id

ELF_MACHINES = {
    "alpha": {0x9026}, "arc": {93, 195}, "arm": {40}, "arm64": {183}, "csky": {252},
    "hexagon": {164}, "i386": {3}, "loongarch": {258}, "m68k": {4}, "microblaze": {189},
    "mips": {8}, "nios2": {113}, "openrisc": {92}, "parisc": {15}, "powerpc": {20, 21},
    "riscv": {243}, "s390": {22}, "sh": {42}, "sparc": {2, 18, 43}, "um": {3, 62},
    "x86_64": {62}, "xtensa": {94},
}


def target(options):
    tree = BUILD / options.tree
    config = set((tree / ".config").read_text().splitlines())
    header = (tree / "scripts/mod/empty.o").read_bytes()[:20]
    if len(header) != 20 or header[:4] != b"\x7fELF" or header[4] not in (1, 2) or header[5] not in (1, 2):
        raise ValueError(f"{options.tree} has no valid compiler probe")
    order = "little" if header[5] == 1 else "big"
    machine = int.from_bytes(header[18:20], order)
    bits = 32 * header[4]
    expected = 64 if "CONFIG_64BIT=y" in config else 32
    other = "BIG" if order == "little" else "LITTLE"
    if (machine not in ELF_MACHINES[options.arch] or bits != expected
            or f"CONFIG_CPU_{other}_ENDIAN=y" in config):
        raise ValueError(f"{options.tree} expects {expected}-bit {options.arch}, "
                         f"got ELF{bits} {order}-endian machine {machine}")
    print(f"{options.tree}: {options.arch} ELF{bits} {order}-endian machine {machine}", flush=True)


def selection(directory):
    if not (directory / "dir-.").is_file():
        raise ValueError(f"unfinished Kbuild selection in {directory}")
    result = {}
    for file in sorted(directory.glob("dir-*")):
        for name in file.read_text().split():
            path = os.path.normpath(name)
            if path.startswith(("/", "..", "-")) or not path.endswith(".o"):
                raise ValueError(name)
            source = re.sub(r"\.(?:pi|stub)\.o$", ".o", path)
            result.setdefault(source, name)
    return result


def kbuild(options, *goals, keep_going=False, **overrides):
    env = dict(os.environ, BK_TREE=options.tree, JOBS=str(options.jobs), **overrides)
    args = [ROOT / "tools/kbuild", "ARCH=" + options.arch]
    if options.arch == "um" and options.tree == "wide-um32":
        args += ["CFLAGS=-idirafter /usr/i686-linux-gnu/include"]
    target = BUILD / options.tree / "gnu-target"
    if target.exists():
        env["BK_GNU_TARGET"] = target.read_text().strip()
        if env["BK_GNU_TARGET"] == "hppa-linux-gnu":
            args.append("CROSS32CC=" + str(ROOT / "tools/clang"))
    elif options.arch not in ("i386", "x86_64"):
        args += ["OBJCOPY=llvm-objcopy-21", "CONFIG_REGULATOR_DA903X="]
        assembler = BUILD / options.tree / "external-as"
        if assembler.exists():
            args += ["LLVM_IAS=0", "CROSS_COMPILE=" + assembler.read_text().strip() + "-"]
    if keep_going:
        args.append("-k")
    return subprocess.run([*args, *goals], env=env, cwd=ROOT, check=not keep_going).returncode


def prepare(options):
    tree = BUILD / options.tree
    if options.arch == "s390":
        includes = BUILD / "linux/arch/s390/include/asm"
        local = tree / "asm"
        if not local.is_symlink():
            local.symlink_to(os.path.relpath(includes, tree), target_is_directory=True)
        if local.resolve(strict=True) != includes:
            raise ValueError("s390 assembler is using a different include directory")
    if options.tree.startswith("wide-"):
        contents = (ROOT / "profiles/wide.config").read_text()
        for prefix, name in [(options.gnu, "gnu-target"), (options.external_as, "external-as")]:
            if prefix:
                if not re.fullmatch("[a-z0-9_.+-]+", prefix):
                    raise ValueError("expected a GNU cross-compiler prefix without the final dash")
                (tree / name).write_text(prefix + "\n")
        if (tree / "gnu-target").exists() and (tree / "external-as").exists():
            raise ValueError("use a fresh profile for a different compiler")
        if (tree / "gnu-target").is_file():
            contents = contents.replace("CONFIG_DEBUG_INFO_DWARF5=y", "CONFIG_DEBUG_INFO_NONE=y")
            contents = contents.replace("CONFIG_RUST=y", "CONFIG_RUST=n")
        if options.arch in ("x86_64", "i386"):
            contents += "CONFIG_64BIT=" + ("y" if options.arch == "x86_64" else "n") + "\n"
        if options.fragment or options.assignments:
            additions = options.fragment.read_text().splitlines() if options.fragment else []
            additions.extend(options.assignments)
            if not all(re.fullmatch(r'CONFIG_[a-zA-Z0-9_]+=.+', line) for line in additions):
                raise ValueError("use one CONFIG_name=value assignment per line")
            names = {line.partition("=")[0] for line in additions}
            if len(names) != len(additions):
                raise ValueError("duplicate option in configuration fragment")
            lines = [line for line in contents.splitlines() if line.partition("=")[0] not in names]
            contents = "\n".join([*lines, *additions, ""])
        config = tree / "fragment"
        config.write_text(contents)
        kbuild(options, options.preset, KCONFIG_ALLCONFIG=str(config))
    else:
        kbuild(options, "olddefconfig")
    kbuild(options, "modules_prepare")
    target(options)


def scan(options):
    tree = BUILD / options.tree
    folder = tree / "selected"
    run = f"$(MAKE) -j{options.jobs} -f $(BK_SCAN) obj=. need-builtin=1 need-modorder=1 bk-scan"
    with tempfile.TemporaryDirectory(dir=tree) as directory:
        current = Path(directory) / "selected"
        current.mkdir()
        kbuild(options, "need-compiler=1", "KBUILD_MODULES=1", "KBUILD_BUILTIN=1", "KBUILD_RUN_COMMAND=" + run,
               "kernelrelease", "run-command", BK_LIST=str(current), BK_SCAN=str(ROOT / "compiler/kbuild/scan.mk"))
        choices = selection(current)
        if options.arch in ("i386", "x86_64"):
            bits = 32 if "CONFIG_X86_32=y" in (tree / ".config").read_text().splitlines() else 64
            if f"arch/x86/entry/entry_{bits}.o" not in choices:
                raise ValueError(f"Kbuild did not select the {bits}-bit entry path")
        if folder.exists():
            folder.rename(Path(directory) / "previous")
        current.rename(folder)
    print(f"Kbuild selected {len(choices)} distinct object paths")


def linked_inputs(tree, name, captured, visiting=()):
    if name in captured:
        return {name}
    obj = tree / name
    cmd = obj.with_name("." + obj.name + ".cmd")
    if not cmd.is_file() or not obj.is_file():
        return set()
    if name in visiting:
        raise ValueError(f"recursive object dependencies at {name}")
    with cmd.open() as stream:
        args = shlex.split(stream.readline().partition(":=")[2].partition("&&")[0].partition(";")[0])
    if not args or not (args[0] in ("ld.lld-21", "llvm-objcopy-21", "objcopy")
                        or args[0].endswith(("-ld", "-objcopy"))):
        return set()
    direct = [os.path.normpath(arg) for arg in args if arg.endswith(".o")]
    if name not in direct or len(direct) < 2:
        return set()
    direct.remove(name)
    result = set()
    for child in direct:
        if child.startswith(("/", "..", "-")):
            raise ValueError(f"unexpected link input {child}")
        leaves = linked_inputs(tree, child, captured, (*visiting, name))
        if not leaves:
            raise ValueError(f"unrecorded input {child} for {name}")
        result.update(leaves)
    return result


def plan(options):
    tree = BUILD / options.tree
    choices = selection(tree / "selected")
    captured = {rec["obj"] for rec in records(options.tree)}
    for name in captured:
        choices.setdefault(name, name)
    excluded = set()
    for name in options.exclude:
        excluded.update(selection(BUILD / name / "selected"))
    for name in options.planned:
        excluded.update(requests(BUILD / name))
    for name in ["arch", *options.covered]:
        base = BUILD / (name + "-units")
        if not base.is_dir():
            raise ValueError(f"missing capture directory {base}")
        excluded.update(str(p.relative_to(base).with_suffix("")) for p in base.rglob("*.o.json"))
    with (tree / "links.tsv").open("w") as links:
        for name in sorted(choices.keys() - excluded - captured):
            leaves = linked_inputs(tree, name, captured)
            if not leaves:
                continue
            goal = choices.pop(name)
            for child in sorted(leaves):
                choices[child] = goal
                print(name, child, sep="\t", file=links)
    targets = sorted((choices.keys() - excluded) | extra_requests(options, choices))
    if options.prefix:
        targets = [x for x in targets if x.startswith(tuple(options.prefix))]
    if options.captured_only:
        found = [x for x in targets if x in captured and captured_unit(options.tree, x)]
        with (tree / "unavailable.tsv").open("w") as out:
            for name in sorted(set(targets) - set(found)):
                print(name, choices[name], sep="\t", file=out)
        targets = found
    save_requests(tree, {name: choices[name] for name in targets})
    print(json.dumps(dict(kbuild=len(choices), new=len(targets),
                          by_directory=Counter(x.partition("/")[0] for x in targets)), indent=2))


def requests(tree):
    return dict(line.split("\t") for line in (tree / "requested.tsv").read_text().splitlines())


def split(options):
    tree = BUILD / options.tree
    pending = set((tree / "uncaptured.txt").read_text().splitlines())
    original = requests(tree)
    missing = {name: goal for name, goal in original.items() if not captured_unit(options.tree, name)}
    if not missing or missing.keys() != pending or len(missing) == len(original):
        raise ValueError("expected a partial capture and the matching uncaptured list")
    unavailable = tree / "unavailable.tsv"
    if unavailable.exists():
        raise ValueError("already recorded missing objects in this profile")
    with unavailable.open("x") as out:
        for name, goal in sorted(missing.items()):
            print(name, goal, sep="\t", file=out)
    save_requests(tree, {name: goal for name, goal in original.items() if name not in missing})
    print(f"Kept {len(original) - len(missing)} captures and listed {len(missing)} for a fallback compiler")


def save_requests(tree, selected):
    with tempfile.NamedTemporaryFile("w", dir=tree, delete=False) as out:
        for name in sorted(selected):
            print(name, selected[name], sep="\t", file=out)
    Path(out.name).replace(tree / "requested.tsv")


def extra_requests(options, choices):
    if not options.also:
        return set()
    extra = set(options.also.read_text().splitlines())
    missing = sorted(extra - choices.keys())
    if missing:
        raise ValueError(f"objects outside the Kbuild selection: {missing}")
    return extra


def extend(options):
    tree = BUILD / options.tree
    choices = selection(tree / "selected")
    added = extra_requests(options, choices)
    if not added:
        raise ValueError("provide --also with additional Kbuild object paths")
    previous = requests(tree)
    updated = {name: choices[name] for name in added} | previous
    if len(previous) != len(updated):
        save_requests(tree, updated)
    print(f"{len(previous)} previous objects, {len(updated)} after including alternate configurations")


def captured_unit(profile, name):
    obj = BUILD / profile / name
    receipt = BUILD / (profile + "-units") / (name + ".json")
    return receipt.is_file() and obj.is_file() and obj.with_name("." + obj.name + ".cmd").is_file()


def overlap_roots(tree):
    owners = set()
    for snapshot in (tree / "selected").glob("overlap-*"):
        for value in snapshot.read_text().split():
            root = os.path.normpath(value)
            if not re.fullmatch(r"[a-zA-Z0-9_+-]+(?:/[a-zA-Z0-9_+-]+)+", root):
                raise ValueError(f"unexpected nested Kbuild path {value}")
            owners.add(root)
    return owners


def direct_goals(tree):
    file = ROOT / "profiles" / (tree.name.removeprefix("wide-") + ".goals")
    owners = {}
    if file.is_file():
        for line in file.read_text().splitlines():
            owner, path = line.split("\t")
            if (not re.fullmatch(r"[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*\.o", path)
                    or ".." in Path(path).parts or not path.startswith(owner + "/")
                    or path in owners or not owner or not (BUILD / "linux" / owner / "Makefile").is_file()):
                raise ValueError(f"invalid explicit Kbuild goal {line}")
            owners[path] = owner
    return owners


def direct(options):
    tree = BUILD / options.tree
    owners = direct_goals(tree)
    if not owners:
        raise ValueError(f"missing explicit Kbuild goals for {tree.name}")
    save_requests(tree, {path: path for path in owners})
    (tree / "links.tsv").write_text("")
    print(f"Requested {len(owners)} explicit Kbuild objects across {len(set(owners.values()))} subdirectories")


def build_subtrees(options, groups):
    if not groups:
        return 0
    tree = BUILD / options.tree
    with tempfile.TemporaryDirectory(dir=tree) as tmp:
        path = Path(tmp) / "goals.mk"
        with path.open("w") as stream:
            print("subtrees :=", *sorted(groups), file=stream)
            for owner, targets in sorted(groups.items()):
                if not all(re.fullmatch(r"[a-zA-Z0-9_+./-]+", t) for t in targets):
                    raise ValueError(f"unexpected object name in {owner}")
                print(f"goals-{owner} :=", *targets, file=stream)
        cmd = "KBUILD_RUN_COMMAND=$(MAKE) -f $(BK_SUBTREES)"
        return kbuild(options, "need-compiler=1", "KBUILD_MODULES=1", "KBUILD_BUILTIN=1",
                      cmd, "kernelrelease", "run-command", keep_going=True, BK_TARGETS=str(path),
                      BK_SUBTREES=str(ROOT / "compiler/kbuild/subtrees.mk"))


def capture(options):
    target(options)
    tree = BUILD / options.tree
    targets = requests(tree)
    owners = sorted(overlap_roots(tree), key=len, reverse=True)
    direct = direct_goals(tree)
    subtrees, pending = {}, {}
    for name, goal in list(targets.items())[:options.limit]:
        if captured_unit(options.tree, name):
            continue
        owner = direct.get(goal) or next((root for root in owners if goal.startswith(root + "/")), None)
        if owner:
            subtrees.setdefault(owner, {})[goal] = None
        else:
            pending[goal] = None
    pending = list(pending)
    errors = 0
    for i in range(0, len(pending), options.batch):
        batch = pending[i:i + options.batch]
        print(f"Compiling {i+1} to {i + len(batch)} of {len(pending)} outstanding roots", flush=True)
        errors += int(kbuild(options, *batch, keep_going=True) != 0)
    errors += int(build_subtrees(options, subtrees) != 0)
    missing = sorted(k for k in targets if not captured_unit(options.tree, k))
    (tree / "uncaptured.txt").write_text("".join(x + "\n" for x in missing))
    print(f"{errors} failed Kbuild batches, {len(missing)} requested paths without direct captures")
    return bool(errors or (missing and not options.limit))


def translate(options):
    base = BUILD / (options.tree + "-units")
    targets = list(requests(BUILD / options.tree))[:options.limit]
    captured = {n for n in targets if captured_unit(options.tree, n)}
    if not captured:
        raise ValueError("no additional sources captured")
    errors = 0
    for tool, suffix in (("translate.py", ".bc.zst"), ("assembly.py", ".s.zst")):
        names = [n for n in sorted(captured) if (base / (n + suffix)).is_file()]
        for i in range(0, len(names), options.batch):
            cmd = [ROOT / "tools" / tool, "--tree", options.tree, "--out", options.out, "-j", str(options.jobs)]
            errors += int(subprocess.run([*cmd, *names[i:i + options.batch]]).returncode != 0)
    return bool(errors)


def verify(options):
    tree = BUILD / options.tree
    captures = {r["obj"]: r for r in records(options.tree)}
    names = requests(tree)
    if options.limit:
        names = list(names)[:options.limit]
    identity, asm_identity = tool_id(), assembly.tool_id()
    tool_hash = sha256(identity.encode()).hexdigest()

    def build(name):
        stamp = options.out / "results" / Path(name).with_suffix(".json")
        if name not in captures or not stamp.is_file() or not captured_unit(options.tree, name):
            return (name, "missing", "")
        rec = captures[name]
        try:
            archive = BUILD / (options.tree + "-units") / (name + (".s.zst" if rec["kind"] == "asm" else ".bc.zst"))
            problem = translation_problem(rec, json.loads(stamp.read_text()), *provenance(rec, tree),
                                          digest(archive), options.out, identity, asm_identity, tool_hash)
            if problem:
                raise ValueError(problem)
            with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
                status = compile_object(rec, options.out, Path(temp) / "test.o", tree, native=False)
            if status["edited"]:
                raise ValueError("modified source")
            state = "identical" if status["object_hash"] == rec["reference"] else "compiled"
            return name, state, status["object_hash"]
        except Exception as error:
            return name, "failed", " ".join(str(error).split())[:700]

    counts = Counter()
    label = "validation" if not options.limit else "pilot"
    with (options.out / (label + ".tsv")).open("w") as out, ThreadPoolExecutor(max_workers=options.jobs) as pool:
        print("object\tstate\tsha256_or_error", file=out)
        for row in pool.map(build, names):
            print(*row, sep="\t", file=out)
            counts[row[1]] += 1
    report = json.dumps(counts, indent=2, sort_keys=True)
    (options.out / (label + ".json")).write_text(report + "\n")
    print(report)
    return bool(counts["failed"] or counts["missing"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = (prepare, target, scan, plan, direct, extend, capture, split, translate, verify)
    parser.add_argument("tree", help="a wide-* tree or an independent Arch selection directory")
    parser.add_argument("action", choices=[f.__name__ for f in actions])
    parser.add_argument("--arch", choices=sorted(ELF_MACHINES), default="x86_64")
    toolchain = parser.add_mutually_exclusive_group()
    toolchain.add_argument("--gnu", help="prepare an assembly profile using <target>-gcc")
    toolchain.add_argument("--external-as", help="keep Clang and use <target>-as")
    parser.add_argument("--preset", choices=("allmodconfig", "allyesconfig", "allnoconfig"), default="allmodconfig")
    parser.add_argument("--fragment", type=Path)
    parser.add_argument("--set", dest="assignments", action="append", default=[], help="add CONFIG_name=value to the profile")
    parser.add_argument("--exclude", action="append", default=[], help="exclude a previous Kbuild selection")
    parser.add_argument("--planned", action="append", default=[], help="exclude the requested objects of a previous profile")
    parser.add_argument("--covered", action="append", default=[], help="exclude a previous set of captures")
    parser.add_argument("--also", type=Path, help="include listed selected objects even if another configuration built them")
    parser.add_argument("--captured-only", action="store_true",
                        help="plan the captured subset and record remaining paths for another toolchain")
    parser.add_argument("--prefix", action="append")
    parser.add_argument("--batch", type=int, default=600)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--jobs", "-j", type=int, default=2)
    options = parser.parse_args()
    if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", name) for name in
               (options.tree, options.arch, *options.exclude, *options.planned, *options.covered)):
        parser.error("invalid tree or architecture")
    if options.tree != "selection" and not options.tree.startswith("wide-"):
        parser.error("choose selection or a wide-* tree")
    if options.tree == "selection" and options.action not in ("prepare", "target", "scan"):
        parser.error("the release selection tree is reserved for identifying objects")
    if (options.gnu or options.external_as) and (options.tree == "selection" or options.action != "prepare"):
        parser.error("select a toolchain when preparing a supplemental profile")
    if options.batch < 1 or options.jobs < 1:
        parser.error("batch size and jobs must be positive")
    (BUILD / options.tree).mkdir(exist_ok=True)
    options.out = BUILD / "extra" / options.tree
    options.out.mkdir(exist_ok=True, parents=True)
    return int(bool(next(f for f in actions if f.__name__ == options.action)(options)))


if __name__ == "__main__":
    sys.exit(main())
