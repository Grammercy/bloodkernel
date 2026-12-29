#!/usr/bin/env python3
"""Bundle a verified source tree or stage a guest kernel and its signed modules."""
import argparse
from hashlib import file_digest
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from inventory import BUILD, ROOT, RELEASE
import replay

VERSION = "7.3.11.arch1-2"
PREFIX = "bloodkernel-" + VERSION
DIST = ROOT / "dist"
STAMP = "1798140207"
PROJECT = ["Makefile", "README.md", "COPYING", "LICENSES", "Documentation", "assets", "compiler", "docs", "evidence", "decisions.tsv",
           "kernel", "native", "profiles", "tests", "tools"]
SOURCE = ["build/arch.config", "build/arch-rust", "build/support", "build/port/src", "build/port/abi",
          "build/port/results"]


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def atomic_copy(src, dst):
    temp = dst.with_name(dst.name + ".part")
    shutil.copyfile(src, temp)
    temp.replace(dst)


def require_tree(path):
    if path.is_symlink() or not path.is_dir() or path.parent != BUILD:
        raise ValueError(f"expected a build directory, got {path}")
    if (path / "include/config/kernel.release").read_text().strip() != RELEASE:
        raise ValueError("wrong kernel release")


def check_modules(directory):
    expected = set((ROOT / "evidence/arch.modules").read_text().splitlines())
    actual = {str(p.relative_to(directory)).removesuffix(".zst") for p in directory.rglob("*.ko.zst")}
    if not expected or expected != actual:
        raise ValueError(f"package differs from Arch by {len(actual ^ expected)} module paths")
    info = directory.parent
    for name in ["modules.alias", "modules.builtin", "modules.dep.bin", "modules.dep", "modules.order",
                 "modules.symbols", "modules.builtin.modinfo", "vmlinuz"]:
        if not (info / name).stat().st_size:
            raise ValueError(f"empty module installation file {name}")
    deps = {x.partition(":")[0].removeprefix("kernel/").removesuffix(".zst")
            for x in (info / "modules.dep").read_text().splitlines()}
    if deps != expected:
        raise ValueError("depmod did not index exactly the expected module paths")
    return len(expected)


def stage(tree):
    obj = BUILD / tree
    require_tree(obj)
    if not (BUILD / (tree + "-units") / "init/main.o.json").is_file():
        raise ValueError("missing translated kernel receipt")
    with tempfile.TemporaryDirectory(dir=obj, prefix=".modules-") as folder:
        staging = Path(folder) / "staging"
        lib = staging / "usr/lib"
        lib.mkdir(parents=True)
        (staging / "lib").symlink_to("usr/lib")
        directory = lib / "modules" / RELEASE
        env = dict(os.environ, BK_TREE=tree)
        subprocess.run([ROOT / "tools/isolated", "modules_install", "INSTALL_MOD_STRIP=1",
                        f"INSTALL_MOD_PATH={staging}"], cwd=ROOT, env=env, check=True)
        link = directory / "build"
        if link.is_symlink():
            link.unlink()
        shutil.copyfile(obj / "arch/x86/boot/bzImage", directory / "vmlinuz")
        shutil.copyfile(obj / ".config", directory / "config")
        shutil.copyfile(obj / "System.map", directory / "System.map")
        shutil.copyfile(obj / "certs/signing_key.x509", directory / "signing_key.x509")
        (directory / "pkgbase").write_text("bloodkernel\n")
        if any(p.is_symlink() for p in directory.rglob("*")):
            raise ValueError("unresolved symlink in staged module tree")
        count = check_modules(directory / "kernel")
        output = obj / "staging"
        if output.exists():
            if output.is_symlink() or not (output / "usr/lib/modules" / RELEASE / "pkgbase").is_file():
                raise ValueError("refusing to overwrite an unknown staging directory")
            output.rename(Path(folder) / "previous")
        staging.rename(output)
    print(f"Staged {count} compressed modules and the kernel in {output}")


def bundle(root, members, label):
    name = f"{PREFIX}-{label}"
    archive = DIST / (name + ".tar.zst")
    with tempfile.TemporaryDirectory(dir=DIST, prefix=".tar-") as folder:
        path = Path(folder) / archive.name
        args = ["tar", "--sort=name", "--format=posix", "--pax-option=delete=atime,delete=ctime",
                "--numeric-owner", "--owner=0", "--group=0", "--mtime=@" + STAMP,
                "--mode=u+rwX,go+rX,go-w", "--exclude=.blood", "--exclude=__pycache__", "--exclude=*.pyc",
                "--exclude=*.part", "--exclude=signing_key.pem", "--exclude=*.key", "--exclude=.git",
                "--transform", f"flags=r;s,^,{name}/,", "-I", "zstd -q -T2 -5", "-cf", path, "--", *members]
        subprocess.run(args, check=True, cwd=root)
        subprocess.run(["zstd", "-qt", path], check=True)
        path.replace(archive)
    print(f"{archive} ({archive.stat().st_size} bytes)")


def source():
    required = {"src": ".blood", "results": ".json", "abi": ".abi.zst"}
    for key, suffix in required.items():
        directory = BUILD / "port" / key
        if not directory.is_dir() or not any(directory.rglob("*" + suffix)):
            raise ValueError(f"missing {key}")
    if (ROOT / "kernel").resolve(strict=True) != (BUILD / "port/src").resolve(strict=True):
        raise ValueError("unexpected source link")
    subprocess.run([ROOT / "tools/check.py"], cwd=ROOT, check=True)
    subprocess.run([ROOT / "tools/support.py", "--audit"], cwd=ROOT, check=True)
    bundle(ROOT, [*PROJECT, *SOURCE], "source")


def binary(tree):
    obj = BUILD / tree
    require_tree(obj)
    staging = obj / "staging"
    directory = staging / "usr/lib/modules" / RELEASE
    check_modules(directory / "kernel")
    if checksum(directory / "vmlinuz") != checksum(obj / "arch/x86/boot/bzImage"):
        raise ValueError("staged kernel is stale")
    subprocess.run([ROOT / "tools/signatures.py", "--tree", tree], check=True, cwd=ROOT)
    bundle(staging, ["lib", "usr"], "x86_64")
    for name in ["vmlinuz", "config", "System.map", "signing_key.x509"]:
        atomic_copy(directory / name, DIST / ("bzImage" if name == "vmlinuz" else name))


def extras():
    members = []
    for path in sorted((BUILD / "extra").glob("wide-*")):
        summary = replay.inspect(path)
        print(path.name, summary["objects"], "objects,", len(summary["requires_link_inputs"]), "use linked images")
        for part in ("src", "results", "abi", "profile", "audit", "validation.tsv", "validation.json"):
            if (path / part).exists():
                members.append(str((path / part).relative_to(ROOT)))
    if not members:
        raise ValueError("no verified variants")
    common = [item for item in PROJECT if item != "kernel"]
    bundle(ROOT, [*common, *members], "extra")


def checksums():
    payloads = sorted(p for p in DIST.iterdir() if p.is_file() and p.name != "SHA256SUMS" and not p.name.startswith("."))
    if not payloads:
        raise ValueError("no distribution files")
    with (DIST / "SHA256SUMS").open("w") as stream:
        for path in payloads:
            print(f"{checksum(path)}  {path.name}", file=stream)
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=DIST, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["stage", "source", "binary", "extra", "checksums"])
    parser.add_argument("--tree", default="blood")
    config = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", config.tree):
        parser.error("invalid tree name")
    DIST.mkdir(exist_ok=True)
    if config.action == "stage":
        stage(config.tree)
    elif config.action == "binary":
        binary(config.tree)
    elif config.action == "source":
        source()
    elif config.action == "extra":
        extras()
    else:
        checksums()


if __name__ == "__main__":
    main()
