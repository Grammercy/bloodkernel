#!/usr/bin/env python3
"""Build target assembler programs with the stock Blood compiler."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile

import bootdata
import ksyms
from translate import BLOOD, BUILD, ROOT, SCRATCH, digest, provenance, publish, run

RUNTIME = ROOT / "compiler/asm/runtime.blood"
PACKAGE = 'Package { name: "linux_asm", entry: "linux_asm.main" }\n'
LOCATION = re.compile(r'^#\s+(\d+)\s+"(.*)"((?:\s+\d+)*)\s*$')
LABEL = re.compile(r'^(?![a-zA-Z]+\d+:\d|}:)([^\s,:;=]+):\s*(.*)$')
ASSIGN = re.compile(r'^([a-zA-Z_.$][\w.$]*)\s*=\s*(.+)$')
SEPARATORS = {"arc-linux-gnu": "`", "hppa-linux-gnu": "!", "hppa64-linux-gnu": "!"}


def quote(text):
    return json.dumps(text, ensure_ascii=False).replace("$", "$$")


def separate(text, delimiter, hash_comments):
    quoted = escaped = False
    depth = start = 0
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif ch == "#" and hash_comments:
            text = text[:i]
            break
        elif ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif ch == delimiter and (depth == 0 or ch == ";"):
            yield text[start:i].strip()
            start = i + 1
    yield text[start:].strip()


def statement(text, hash_comments):
    while match := LABEL.fullmatch(text):
        name, text = match.groups()
        yield f"label(mut p, {quote(name)})"
    if not text:
        return
    if match := ASSIGN.fullmatch(text):
        yield f"assign(mut p, {quote(match[1])}, {quote(match[2])})"
        return
    name, *tail = text.split(None, 1)
    operands = ", ".join(map(quote, separate(tail[0], ",", hash_comments))) if tail else ""
    kind = "directive" if name.startswith(".") else "op"
    yield f'{kind}(mut p, {quote(name.removeprefix("."))}, [{operands}])'


def generate(source, header, hash_comments=True, separator=";"):
    code = []
    gap = 0
    counts = Counter()
    for raw in source.splitlines():
        row = raw.strip()
        if not row:
            gap += 1
            continue
        if gap:
            code.append(f"lines(mut p, {gap})")
            gap = 0
        if match := LOCATION.fullmatch(row):
            line, path, flags = match.groups()
            code.append(f"location(mut p, {line}, {quote(path)}, {quote(flags)})")
            continue
        if separator != ";":
            row = next(separate(row, ";", False))
        pending = False
        for piece in separate(row, separator, hash_comments):
            for stmt in statement(piece, hash_comments):
                if separator != ";" and pending:
                    code.append("lines(mut p, 1)")
                pending = True
                counts[stmt.split("(", 1)[0]] += 1
                code.append(stmt)
        gap += 1
    if gap:
        code.append(f"lines(mut p, {gap})")
    text = [header, "namespace linux_asm\n"]
    calls = []
    for i in range(0, len(code), 100):
        name = f"part_{i // 100}"
        calls.append(f"    {name}(mut p)")
        text.append(f"priv fn {name}(mut p: Program) {{")
        text.extend("    " + item for item in code[i:i+100])
        text.append("}\n")
    text += ["priv fn assemble(mut p: Program) {", *calls, "}", ""]
    return "\n".join(text), counts


def render(src, dest, work):
    project = work / "project"
    project.mkdir()
    (project / "package.blood").write_text(PACKAGE)
    shutil.copyfile(RUNTIME, project / "runtime.blood")
    shutil.copyfile(src, project / "unit.blood")
    exe = work / "assemble"
    run(BLOOD, "--no-color", "check", cwd=project)
    run(BLOOD, "--no-color", "build", "linux_asm.main", "--dev", "-o", exe, cwd=project)
    with dest.open("wb") as stream:
        run(exe, cwd=work, stdout=stream)


def assemble(rec, src, dest, objtree):
    args = rec["args"].copy()
    args[args.index(rec["source"])] = str(src)
    args[args.index("-o") + 1] = str(dest)
    args = [x for x in args if not x.startswith(("-Wp,-MMD,", "-Wp,-MD,"))]
    if "gnu" in rec:
        if not re.fullmatch("[a-z0-9_.+-]+", rec["gnu"]):
            raise ValueError("invalid GNU target")
        run(rec["gnu"] + "-gcc", "-x", "assembler", *args, cwd=objtree / rec["cwd"])
        return
    run("clang-21", "-Qunused-arguments", "-x", "assembler", *args, cwd=objtree / rec["cwd"])


def tool_id():
    return digest(BLOOD) + digest(RUNTIME) + digest(Path(__file__)) + digest(Path(bootdata.__file__)) + PACKAGE


def translation_key(capture_hash, tools, header, rec):
    extra = ""
    if ksyms.is_kallsyms(rec["obj"]):
        extra = ksyms.program() + digest(Path(ksyms.__file__))
    return hashlib.sha256((capture_hash + tools + header + rec["reference"] + extra).encode()).hexdigest()


def convert(path, config, tools):
    rec = json.loads(path.read_text())
    obj = Path(rec["obj"])
    if rec["kind"] != "asm" or obj.is_absolute() or ".." in obj.parts:
        raise ValueError("expected a relative assembly object path")
    src = config.out / "src" / obj.with_suffix(".blood")
    stamp = config.out / "results" / obj.with_suffix(".json")
    original = path.with_suffix(".s.zst")
    origin, header = provenance(rec, BUILD / config.tree)
    link = ksyms.is_kallsyms(obj)
    capture_hash = digest(original)
    key = translation_key(capture_hash, tools, header, rec)
    if stamp.is_file() and src.is_file():
        old = json.loads(stamp.read_text())
        if digest(src) != old["source_hash"] and not config.replace_edited:
            raise ValueError(f"preserved edited {src}")
        if old["key"] == key and old["source_hash"] == digest(src):
            return dict(old, state="cached")
    with tempfile.TemporaryDirectory(prefix="bk-asm-", dir=SCRATCH) as tmp:
        work = Path(tmp)
        source = BUILD / config.tree / rec["cwd"] / rec["source"]
        if link:
            counts = {"symbol_table": 1}
            (work / "source.blood").write_text(header + ksyms.program())
            ksyms.render(obj, BUILD / config.tree, work / "source.blood", work / "unit.s", work)
        else:
            text = bootdata.assembly_template(obj, run("zstd", "-qdc", original), source)
            target = next((x.split("=", 1)[1] for x in rec["args"] if x.startswith("--target=")), "")
            immediate = "gnu" in rec or target.startswith(("aarch64", "arm", "m68k", "sparc", "hexagon"))
            separator = SEPARATORS.get(rec.get("gnu"), ";")
            code, counts = generate(text, header, hash_comments=not immediate, separator=separator)
            (work / "source.blood").write_text(code)
            render(work / "source.blood", work / "unit.s", work)
            bootdata.resolve_assembly(obj, work / "unit.s", BUILD / config.tree, rec["cwd"])
        assemble(rec, work / "unit.s", work / "unit.o", BUILD / config.tree)
        actual = digest(work / "unit.o")
        if actual != rec["reference"]:
            fail = config.out / "asm-diffs" / obj
            publish(work / "unit.s", fail.with_suffix(".s"))
            publish(work / "unit.o", fail)
            raise ValueError(f"object hash differs, saved {fail}")
        result = dict(key=key, obj=str(obj), kind="asm", origin=origin, stock_checked=True,
                      capture_hash=capture_hash,
                      source_hash=digest(work / "source.blood"), object_hash=actual, statements=counts)
        if "gnu" in rec:
            result.update(gnu=rec["gnu"], frontend=rec["frontend"])
        (work / "result.json").write_text(json.dumps(result, sort_keys=True) + "\n")
        publish(work / "source.blood", src)
        publish(work / "result.json", stamp)
        return dict(result, state="verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="arch")
    parser.add_argument("--out", type=Path, default=BUILD / "port")
    parser.add_argument("--replace-edited", action="store_true")
    parser.add_argument("-j", "--jobs", type=int, default=2)
    parser.add_argument("units", nargs="*")
    config = parser.parse_args()
    config.out = config.out.resolve()
    config.out.mkdir(parents=True, exist_ok=True)
    units = BUILD / (config.tree + "-units")
    paths = [units / (x + ".json") for x in config.units]
    if not paths:
        paths = [x.with_suffix("").with_suffix(".json") for x in sorted(units.rglob("*.o.s.zst"))]
    tools = tool_id()
    counts, totals, failures = Counter(), Counter(), {}
    with ThreadPoolExecutor(max_workers=config.jobs) as pool:
        futures = {pool.submit(convert, x, config, tools): x for x in paths}
        for i, f in enumerate(as_completed(futures), 1):
            try:
                result = f.result()
                counts[result["state"]] += 1
                totals.update(result["statements"])
            except Exception as exc:
                obj = str(futures[f].relative_to(units).with_suffix(""))
                failures[obj] = str(exc)
                counts["failed"] += 1
                print(f"FAIL {obj} {str(exc)[:440]}", flush=True)
            if i == len(paths) or i % 10 == 0:
                print(f"{i}/{len(paths)} {dict(counts)} {dict(totals)}", flush=True)
    (config.out / "asm-failures.json").write_text(json.dumps(failures, indent=2) + "\n")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
