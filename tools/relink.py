#!/usr/bin/env python3
"""Recreate the linked inputs of assembly wrappers from supplemental Blood units."""
import argparse
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

from replay import BUILD, SCRATCH, digest, read_recipes, rebuild, verified, verify_files
from variants import requests, save_requests


def relative(text):
    if not re.fullmatch(r"[a-zA-Z0-9_+.-]+(?:/[a-zA-Z0-9_+.-]+)*", text) or ".." in Path(text).parts:
        raise ValueError(f"unexpected link path {text}")
    return text


def command(tree, name):
    target = tree / relative(name)
    with target.with_name("." + target.name + ".cmd").open() as stream:
        line = stream.readline()
    body = line.partition(":=")[2].strip()
    programs = []
    for step in re.split(r"\s*;\s*|\s+&&\s+", body):
        parts = shlex.split(step)
        if not parts or parts[0] in ("rm", "if"):
            break
        tool = Path(parts.pop(0)).name
        if tool == "clang":
            prefix = tree / "gnu-target"
            tool = prefix.read_text().strip() + "-gcc" if prefix.is_file() else "clang-21"
        if tool == "clang-21" or tool.endswith("-gcc"):
            flags = []
            for arg in parts:
                if arg.endswith("/libgcc.a"):
                    flags.append("-lgcc")
                elif arg.startswith(("-m", "-Wl,", "-fuse-ld=", "--target=")) or arg in (
                        "-nostdlib", "-nostartfiles", "-no-pie", "-shared", "-s", "-static", "-fPIC",
                        "-fno-PIE", "-o", "-z", "noexecstack", "-T", "-fno-pie") or arg.startswith("arch/"):
                    flags.append(arg)
            parts = flags
        if not re.fullmatch(r"(?:clang-21|ld\.lld-21|llvm-objcopy-21|[\w-]+-linux(?:-gnu\w*)?-(?:gcc|objcopy|ld)|vdsomunge)", tool):
            raise ValueError(f"unexpected tool {tool} when linking {name}")
        programs.append([tool, *parts])
    if not programs:
        raise ValueError(f"empty link command for {name}")
    return programs


def graph(port, data):
    tree = BUILD / port.name
    outputs, objects, scripts, jobs = {}, {}, {}, {}
    seen = set()

    def add(name, owner):
        relative(name)
        if name in jobs or name in scripts:
            return
        if name in seen:
            raise ValueError(f"circular link graph at {name}")
        if name.endswith(".o"):
            objects.setdefault(name, owner)
            return
        if name.endswith((".lds", ".dtbo")):
            scripts[name] = digest(tree / name)
            return
        seen.add(name)
        commands = command(tree, name)
        for program in commands:
            for arg in program[1:]:
                for item in arg.split(","):
                    if (item.startswith(("arch/", "drivers/", "lib/")) and item != name
                            and not item.endswith((".tmp", ".d"))):
                        add(item, owner)
        jobs[name] = commands

    for owner, rec in data.items():
        for name, sha in rec["inputs"].items():
            if outputs.setdefault(name, sha) != sha:
                raise ValueError(f"conflicting image digests for {name}")
            add(name, owner)
    return dict(outputs=outputs, objects=objects, files=scripts, jobs=jobs)


def collect(port, spec):
    tree = BUILD / port.name
    pending = requests(tree)
    extra = spec["objects"].keys() - pending.keys()
    for name in sorted(extra):
        receipt = BUILD / (port.name + "-units") / (name + ".json")
        if not receipt.exists():
            raise ValueError(f"missing compiler capture for link dependency {name}")
        pending[name] = pending[spec["objects"][name]]
    if extra:
        save_requests(tree, pending)
    print(f"{port.name} added {len(extra)} indirect objects")


def arm_vdso(source, output):
    image = bytearray(source.read_bytes())
    order = {1: "little", 2: "big"}.get(image[5])
    if (not order or image[:5] != b"\x7fELF\x01" or int.from_bytes(image[16:18], order) != 3
            or int.from_bytes(image[18:20], order) != 40):
        raise ValueError("expected an ARM ELF32 shared object")
    flags = int.from_bytes(image[36:40], order)
    if flags >> 24 != 5 or flags & 0x400:
        raise ValueError("expected ARM EABI5 without hard-float calling convention")
    image[36:40] = (flags & ~0x200).to_bytes(4, order)
    output.write_bytes(image)


def support(port, spec, prepare):
    root = port / "profile/link-data"
    for path, sha in spec["files"].items():
        file = root / relative(path)
        if prepare:
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BUILD / port.name / path, file)
        if sha != digest(file):
            raise ValueError(f"changed link input {path}")
        if path.endswith(".dtbo"):
            if file.read_bytes()[:4] != b"\xd0\x0d\xfe\xed":
                raise ValueError(f"expected device tree overlay {path}")
        elif not path.endswith(".lds") or "\0" in file.read_text():
            raise ValueError(f"expected a text linker script {path}")


def materialize(port, data, checks, tree, spec):
    required = {path: sha for rec in data.values() for path, sha in rec["inputs"].items()}
    if spec["outputs"] != required:
        raise ValueError("the set of linked inputs changed")
    support(port, spec, False)
    for path in spec["files"]:
        target = tree / relative(path)
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(port / "profile/link-data" / path, target)
    for name in spec["objects"]:
        rec = data[relative(name)]
        if rec["inputs"]:
            raise ValueError(f"nested image dependency {name}")
        rebuild(port, rec, tree, tree, checks[name]["sha256_or_error"])
    for name, steps in spec["jobs"].items():
        path = tree / relative(name)
        path.parent.mkdir(exist_ok=True, parents=True)
        for tool, *args in steps:
            if tool == "vdsomunge":
                src, dst = map(relative, args)
                arm_vdso(tree / src, tree / dst)
            else:
                subprocess.run([tool, *args], cwd=tree, check=True, timeout=180)
        if not path.is_file():
            raise ValueError(f"link recipe did not produce {name}")
    for name, sha in required.items():
        path = tree / relative(name)
        if digest(path) != sha:
            raise ValueError(f"link output changed {name}: {digest(path)} != {sha}")


def validate(port, data, checks, spec, tree):
    materialize(port, data, checks, tree, spec)
    total = 0
    for name, rec in data.items():
        if rec["inputs"]:
            rebuild(port, rec, tree, None, checks[name]["sha256_or_error"])
            total += 1
    return dict(objects=len(spec["objects"]), images=len(spec["outputs"]), wrappers=total,
                support=len(spec["files"]), recipes=digest(port / "profile/recipes.json.zst"))


def read_spec(port):
    path = port / "profile/link-steps.json"
    audit = json.loads((port / "audit/linked.json").read_text())
    if audit["plan"] != digest(path) or audit["recipes"] != digest(port / "profile/recipes.json.zst"):
        raise ValueError(f"link recipes changed for {port.name}")
    spec = json.loads(path.read_text())
    support(port, spec, False)
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", nargs="+")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--collect", action="store_true")
    opts = parser.parse_args()
    for name in opts.profile:
        if not re.fullmatch(r"wide-[A-Za-z0-9_-]+", name):
            parser.error("use a wide-* profile")
        port = BUILD / "extra" / name
        data = read_recipes(port)
        if opts.collect:
            collect(port, graph(port, data))
            continue
        checks = verified(port)
        verify_files(port, data, checks)
        if opts.prepare:
            spec = graph(port, data)
            missing = spec["objects"].keys() - data.keys()
            if missing:
                raise ValueError(f"collect and translate the remaining objects first: {sorted(missing)}")
            support(port, spec, True)
        else:
            spec = read_spec(port)
        with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
            audit = validate(port, data, checks, spec, Path(folder))
        if opts.prepare:
            path = port / "profile/link-steps.json"
            path.write_text(json.dumps(spec, indent=2) + "\n")
            audit["plan"] = digest(path)
            (port / "audit/linked.json").write_text(json.dumps(audit, indent=2) + "\n")
        print(name, json.dumps(audit), flush=True)


if __name__ == "__main__":
    main()
