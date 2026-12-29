#!/usr/bin/env python3
"""Translate and check each configured compilation unit independently."""
import argparse
from filecmp import cmp
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import inputs

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BIN = Path(os.environ.get("BK_COMPILER", BUILD)).resolve()
BLOOD = Path(os.environ.get("BLOOD", Path.home() / ".blood/bin/blood")).resolve()
SCRATCH = os.environ.get("BK_SCRATCH", "/dev/shm")
RUST_SRC = Path(os.environ.get("RUST_LIB_SRC", "/usr/lib/rustlib/src/rust/library")).resolve()
CACHE = Path(os.environ.get("KERNEL_CACHE", Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "bloodkernel"))
ARCH_TOOLS = Path(os.environ.get("BK_ARCH_TOOLS", CACHE / "arch-tools/release-23"))
ARCH_RUST_SRC = ARCH_TOOLS.resolve() / "usr/lib/rustlib/src/rust/library"
PACKAGE = 'Package { name: "linux_unit", ffi: Ffi { symbols: ["bk_*"] } }\n'
FIELDS = ["functions", "blocks", "instructions", "intrinsics", "bindings", "globals", "fields"]
METRICS = [*FIELDS, "inline_asm", "module_asm"]
HEAD_COMMENTS = re.compile(r"\s*(/\*.*?\*/|(?:(?:[ \t]*//[^\n]*)(?:\n|$))+|(?:[ \t]*\#[ \t]+[^\n]*\n)+)", re.S)
NOTICE = re.compile(r"copyright|SPDX-License-Identifier|permission is|redistribution|all rights reserved|warranty|licen[cs]e", re.I)


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def run(*args, cwd=None, stdout=subprocess.PIPE, timeout=600):
    env = dict(os.environ, BLOOD_JOBS="1", BLOOD_DAEMON="0")
    proc = subprocess.run(args, cwd=cwd, env=env, stdout=stdout, stderr=subprocess.PIPE, timeout=timeout)
    if proc.returncode:
        msg = ((proc.stdout or b"") + proc.stderr).decode(errors="replace")
        raise RuntimeError(f"{Path(args[0]).name} exited {proc.returncode}\n{msg[:5000]}")
    return (proc.stdout or b"").decode()


def expand(source, path):
    with path.open("wb") as stream:
        run("zstd", "-qdc", source, stdout=stream)


def provenance(record, objtree):
    path = (objtree / record["cwd"] / record["source"]).resolve()
    src = BUILD / "linux"
    if path.is_relative_to(src):
        key = str(path.relative_to(src))
    elif path.is_relative_to(objtree):
        key = "generated/" + str(path.relative_to(objtree))
    elif record["kind"] == "rust" and path.is_relative_to(RUST_SRC):
        key = "rust-src/" + str(path.relative_to(RUST_SRC))
    elif record["kind"] == "rust" and path.is_relative_to(ARCH_RUST_SRC):
        key = "rust-src/" + str(path.relative_to(ARCH_RUST_SRC))
    else:
        raise ValueError(f"source outside kernel tree: {path}")
    notices = []
    if path.is_file():
        with path.open("rb") as stream:
            heading = stream.read(65536).decode("utf-8", "replace")
        start = 0
        while block := HEAD_COMMENTS.match(heading, start):
            start = block.end()
            body = block[1].strip()
            if NOTICE.search(body):
                if body.startswith("/*"):
                    body = body[2:-2].strip()
                notices.extend(re.sub(r"^\s*(?:\*|//|#) ?", "", line).rstrip()
                               for line in body.splitlines())
    return key, "".join(("// " + line).rstrip() + "\n" for line in [*notices, key]) + "\n"


def publish(source, dest):
    if dest.is_file() and cmp(source, dest, shallow=False):
        return
    dest.parent.mkdir(exist_ok=True, parents=True)
    staged = dest.with_name(dest.name + ".part")
    shutil.copyfile(source, staged)
    os.replace(staged, dest)


def check_stock(path):
    (path / "package.blood").write_text(PACKAGE)
    run(BLOOD, "--no-color", "check", cwd=path)


def compiler(version):
    if version == 21:
        return BIN
    if version == 23:
        return BIN / "llvm23"
    raise ValueError(f"unsupported LLVM version {version}")


def tool_id(version=21):
    tools = compiler(version)
    return digest(tools / "lift") + digest(BIN / "lower") + digest(tools / "verify") + digest(BLOOD) + PACKAGE


def translation_key(capture_hash, tools, header, obj):
    return sha256((capture_hash + tools + header + inputs.binding_key(obj)).encode()).hexdigest()


def translate(entry, config, identity):
    rec = json.loads(entry.read_text())
    if rec["kind"] == "asm":
        return {"state": "assembly", "obj": rec["obj"]}
    obj = Path(rec["obj"])
    if obj.is_absolute() or ".." in obj.parts:
        raise ValueError("invalid object path")
    src, header = provenance(rec, BUILD / config.tree)
    srcfile = config.out / "src" / obj.with_suffix(".blood")
    abi = config.out / "abi" / obj.with_suffix(".abi.zst")
    stamp = config.out / "results" / obj.with_suffix(".json")
    archive = entry.with_suffix(".bc.zst")
    capture_hash = digest(archive)
    version = rec.get("llvm", 21)
    tools = compiler(version)
    if version != 21:
        identity = tool_id(version)
    key = translation_key(capture_hash, identity, header, obj)
    if stamp.is_file():
        old = json.loads(stamp.read_text())
        if (old["key"] == key and srcfile.is_file() and abi.is_file()
                and old["source_hash"] == digest(srcfile) and old["abi_hash"] == digest(abi)
                and (old["stock_checked"] or config.skip_stock)):
            return dict(old, state="cached")
        if srcfile.is_file() and digest(srcfile) != old["source_hash"] and not config.replace_edited:
            raise ValueError(f"preserved edited {srcfile}, use --replace-edited to regenerate")
    with tempfile.TemporaryDirectory(prefix="bk-lift-", dir=SCRATCH) as d:
        w = Path(d)
        expand(archive, w / "input.bc")
        counts = run(tools / "lift", "input.bc", "unit.blood", "unit.abi", str(obj),
                     "canonical.ll", cwd=w)
        metrics = dict(zip(FIELDS, map(int, counts.split()), strict=True))
        unit = w / "unit.blood"
        data = unit.read_bytes()
        metrics["inline_asm"] = data.count(b"\npub const text_asm_")
        metrics["module_asm"] = data.count(b"\npub const module_asm_")
        if inputs.binding_key(obj):
            data = inputs.template(obj, BUILD / config.tree, data.decode()).encode()
        unit.write_bytes(header.encode() + data)
        del data
        (w / "input.bc").unlink()
        source, _ = inputs.resolve(obj, BUILD / config.tree, unit, w)
        run(BIN / "lower", source, "unit.abi", "kernel.ll", cwd=w)
        run(tools / "verify", "canonical.ll", "kernel.ll", cwd=w)
        if not config.skip_stock:
            check_stock(w)
        run("zstd", "-q", "--single-thread", "-4", "unit.abi", "-o", "unit.abi.zst", cwd=w)
        result = dict(key=key, obj=str(obj), origin=src, kind=rec["kind"], **metrics,
                      capture_hash=capture_hash, tools_hash=sha256(identity.encode()).hexdigest(),
                      source_hash=digest(w / "unit.blood"), abi_hash=digest(w / "unit.abi.zst"),
                      stock_checked=not config.skip_stock, canonical=digest(w / "canonical.ll"))
        if rec["kind"] == "rust":
            result["llvm"] = version
        (w / "result.json").write_text(json.dumps(result, sort_keys=True) + "\n")
        publish(w / "unit.blood", srcfile)
        publish(w / "unit.abi.zst", abi)
        publish(w / "result.json", stamp)
        return dict(result, state="verified")


def select(config):
    units = BUILD / (config.tree + "-units")
    entries = sorted(units.rglob("*.o.json"))
    if config.units:
        entries = [units / (name + ".json") for name in dict.fromkeys(config.units)]
    if config.sample:
        entries = [x for x in entries if x.with_suffix(".bc.zst").exists()]
        entries.sort(key=lambda path: -path.with_suffix(".bc.zst").stat().st_size)
        n = min(len(entries), config.sample)
        head = n // 5
        entries = entries[:head] + random.Random(7311).sample(entries[head:], n - head)
    if not entries:
        raise ValueError(f"no target units in {units}")
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="arch")
    parser.add_argument("--out", type=Path, default=BUILD / "port")
    parser.add_argument("--failures", type=Path, help="separate failure log for a partial run")
    parser.add_argument("--jobs", "-j", type=int, default=2)
    parser.add_argument("--sample", type=int)
    parser.add_argument("--skip-stock", action="store_true", help="test the LLVM round trip only")
    parser.add_argument("--replace-edited", action="store_true")
    parser.add_argument("units", nargs="*", help="Kbuild output paths ending in .o")
    config = parser.parse_args()
    config.out = config.out.resolve()
    config.out.mkdir(exist_ok=True, parents=True)
    identity = tool_id()
    entries = select(config)
    print(f"Checking {len(entries)} units in {config.tree}, output in {config.out}", flush=True)
    counts = Counter()
    totals = Counter()
    failures = {}
    last = time.monotonic()
    with ThreadPoolExecutor(max_workers=config.jobs) as pool:
        futures = {pool.submit(translate, x, config, identity): x for x in entries}
        for index, future in enumerate(as_completed(futures), 1):
            try:
                result = future.result()
                counts[result["state"]] += 1
                totals.update({name: result.get(name, 0) for name in METRICS})
            except Exception as exc:
                obj = str(futures[future].relative_to(BUILD / (config.tree + "-units")).with_suffix(""))
                counts["failed"] += 1
                failures[obj] = str(exc)
                print(f"FAIL {obj} {str(exc)[:600]}", flush=True)
            if index == len(entries) or time.monotonic() > last + 30:
                last = time.monotonic()
                print(f"{index}/{len(entries)} {dict(counts)} {dict(totals)}", flush=True)
    (config.failures or config.out / "failures.json").write_text(json.dumps(failures, sort_keys=True, indent=2) + "\n")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
