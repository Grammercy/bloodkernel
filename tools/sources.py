#!/usr/bin/env python3
"""Check source/ABI boundaries and index each translated function by its ELF name."""
import argparse
from collections import Counter
from compression import zstd
import json
from pathlib import Path
import re

import ksyms
from translate import BUILD

FUNCTION = re.compile(rb"^pub fn (k_\w+)\(", re.M)
SYMBOL = re.compile(rb'@("[^"]*"|[^ (]+)\(')
ANNOTATION = re.compile(rb"@I\t(?:(?: (?:nsw|nuw|exact|disjoint|samesign|nneg))*|repeat [0-9,]+)\t"
                        rb"(?:, ![.\w-]+ ![0-9]+)*")
ASM = re.compile(rb"^pub const ((?:text|module)_asm_\w+): str = ", re.M)
TARGET = re.compile(rb'@T\ttarget_features: "[a-zA-Z0-9_.,+-]*", target_cpu: "[a-zA-Z0-9_.+-]+"')
DECLARATION = re.compile(rb"^    (fn \w+\([^\n]* = \"bk_\w+\")$", re.M)
DATA = re.compile(rb"^pub (?:const|fn) (init_\w+)[:(]", re.M)
PART = re.compile(rb"priv fn part_(\d+)\(mut p: Program\) \{")
EMIT = re.compile(rb"    (label|op|assign|directive|lines|location)\(mut p, .+\)")


def inspect_assembly(source, stamp):
    statements = Counter()
    if ksyms.is_kallsyms(stamp["obj"]):
        if not source.endswith(ksyms.program().encode()):
            raise ValueError("symbol-table generator differs from its Blood source")
        statements["symbol_table"] = 1
    else:
        _, found, body = source.partition(b"\nnamespace linux_asm\n")
        parts, entry, calls = body.partition(b"priv fn assemble(mut p: Program) {\n")
        if not found or not entry:
            raise ValueError("missing assembler entry point")
        count = 0
        active = False
        for line in parts.split(b"\n"):
            if not line:
                continue
            if not active and (match := PART.fullmatch(line)) and int(match[1]) == count:
                count += 1
                active = True
            elif active and line == b"}":
                active = False
            elif active and (match := EMIT.fullmatch(line)):
                if match[1] not in {b"lines", b"location"}:
                    statements[match[1].decode()] += 1
            else:
                raise ValueError(f"unexpected assembler source {line[:100]}")
        expected = "".join(f"    part_{i}(mut p)\n" for i in range(count))
        if active or calls != (expected + "}\n").encode():
            raise ValueError("assembler entry point does not emit all parts once in order")
    if statements != stamp["statements"]:
        raise ValueError("assembler statement count differs from its receipt")
    totals = Counter({"assembler_units": 1})
    totals.update({"assembly_" + name: n for name, n in statements.items()})
    if stamp.get("frontend") == "c":
        totals["gcc_assembly_from_c"] += 1
    return totals


def positions(source):
    pos, line = 0, 1
    for match in FUNCTION.finditer(source):
        line += source.count(b"\n", pos, match.start())
        yield match[1], line
        pos = match.start()


def check_library(table, source, totals):
    rules = set()
    signatures = []
    assembly = []
    for row in table.split(b"\n")[1:]:
        if not row:
            continue
        if row.startswith(b"@S\t"):
            signatures.append(row[3:])
            continue
        if row.startswith(b"@A\t"):
            name, rule = row[3:].split(b"\t")
            if rule.count(b"\x1e") != 1 or b'"\x1e"' not in rule:
                raise ValueError("inline assembly still has a literal implementation")
            assembly.append(b"text_" + name)
        elif row.startswith(b"@C\t"):
            _, name, rule = row[3:].split(b"\t")
            totals["constant_bindings"] += 1
        else:
            name, rule = row.split(b"\t")
            if b" asm " in rule:
                raise ValueError(f"unbound assembler in {name}")
            totals["instruction_templates"] += 1
        if not rule or name in rules or re.search(rb"\bdefine |^%\d+ = |\blabel %\d+", rule):
            raise ValueError(f"invalid binding {name}")
        rules.add(name)
    declarations = DECLARATION.findall(source)
    if b'"bk_link_kernel_total_size"' in source:
        declarations = [s for s in declarations if not s.startswith(b"fn link_kernel_")]
    if signatures != declarations:
        raise ValueError("service declarations disagree")
    declared = {signature[3:].partition(b"(")[0] for signature in signatures}
    if declared - {b"jump_index"} != rules:
        raise ValueError("service implementation differs from its declarations")
    return assembly, len(signatures)


def inspect(abi, source, stamp, index):
    if not abi.startswith(b"BLOOD-KERNEL-5\n"):
        raise ValueError("unknown ABI version")
    library, sep, body = abi.partition(b"\n@IR\n")
    if not sep or body.startswith(b"module asm") or b"\nmodule asm" in body:
        raise ValueError("incomplete separation of assembly and IR")
    counts, totals = Counter(), Counter()
    names, counts["bindings"] = check_library(library, source, totals)
    counts["inline_asm"] = len(names)
    functions = iter(positions(source))
    initializers = []
    in_body = False
    symbol = None
    group_lines = None
    for row in body.split(b"\n"):
        if row.startswith(b"@L\t"):
            if group_lines is None:
                raise ValueError("assembler line without a target declaration")
            names.append(row[3:])
            counts["module_asm"] += 1
            group_lines += 1
            continue
        if group_lines == 0:
            raise ValueError("empty assembly group")
        group_lines = None
        if in_body:
            if row == b"@E":
                in_body = False
            elif row.startswith(b"@I\t") and ANNOTATION.fullmatch(row):
                counts["instructions"] += 1
            elif row.startswith(b"    #dbg_") and row.endswith(b")"):
                totals["debug_records"] += 1
            else:
                raise ValueError(f"unexpected content in function annotations {row[:140]}")
        elif row.startswith(b"define "):
            if symbol is not None or not row.endswith(b" {"):
                raise ValueError("invalid function boundary")
            symbol = SYMBOL.search(row)[1]
        elif symbol is not None:
            fields = row.split(b"\t")
            name, line = next(functions, (None, None))
            if fields[0] != b"@F" or fields[1] != name:
                raise ValueError(f"function {symbol} lacks its own Blood definition")
            counts["functions"] += 1
            counts["blocks"] += fields.count(b"label")
            path = Path(stamp["obj"]).with_suffix(".blood")
            index.write(f"{symbol.decode()}\t{path}\t{line}\t{name.decode()}\t{stamp['origin']}\n")
            in_body = True
            symbol = None
        elif TARGET.fullmatch(row):
            group_lines = 0
            totals["assembly_groups"] += 1
        elif row.startswith(b"@M\t"):
            names.append(row[3:])
            counts["module_asm"] += 1
        elif row.startswith(b"@G\t"):
            counts["globals"] += 1
            counts["fields"] += row.count(b"\x1f")
        elif row.startswith((b"@D\t", b"@R\t")):
            initializers.append(row.split(b"\t", 2)[1])
        elif row.startswith(b"@"):
            if b" = external " in row or b" = extern_weak " in row:
                continue
            if row.startswith(b"@llvm."):
                totals["llvm_globals"] += 1
            else:
                raise ValueError(f"static input outside Blood {row[:140]}")
        elif row.startswith(b"  ") and not row.startswith(b"  uselistorder "):
            raise ValueError(f"instruction outside of an annotation {row[:140]}")
    if group_lines == 0:
        raise ValueError("empty assembly group")
    if in_body or symbol is not None or next(functions, None) is not None:
        raise ValueError("unmatched function boundary")
    if names != ASM.findall(source) or initializers != DATA.findall(source):
        raise ValueError("missing or unused assembler or initializer")
    for key in ("functions", "instructions", "blocks", "globals", "fields", "bindings", "inline_asm", "module_asm"):
        if counts[key] != stamp[key]:
            raise ValueError(f"inconsistent {key} count, {counts[key]} != {stamp[key]}")
    totals.update(counts)
    return totals


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=Path, default=BUILD / "port")
    p.add_argument("--out", type=Path, default=BUILD / "reports")
    p.add_argument("units", nargs="*")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    stamps = args.port / "results"
    paths = ([stamps / Path(name).with_suffix(".json") for name in args.units]
             if args.units else sorted(stamps.rglob("*.json")))
    totals = Counter()
    problems = []
    with (args.out / "symbols.tsv").open("w") as index:
        index.write("symbol\tsource\tline\tfunction\torigin\n")
        for path in paths:
            stamp = json.loads(path.read_text())
            obj = Path(stamp["obj"])
            src = (args.port / "src" / obj.with_suffix(".blood")).read_bytes()
            totals["source_bytes"] += len(src)
            totals["source_lines"] += src.count(b"\n")
            try:
                if stamp["kind"] == "asm":
                    totals.update(inspect_assembly(src, stamp))
                else:
                    layout = args.port / "abi" / obj.with_suffix(".abi.zst")
                    totals.update(inspect(zstd.decompress(layout.read_bytes()), src, stamp, index))
                    totals["verified_units"] += 1
            except (ValueError, KeyError, TypeError) as error:
                problems.append(f"{obj}: {error}")
                if len(problems) <= 8:
                    print(problems[-1], flush=True)
    if not totals["verified_units"] + totals["assembler_units"]:
        problems.append("no translated units checked")
    report = json.dumps(dict(counts=totals, errors=len(problems)), indent=2, sort_keys=True)
    (args.out / "source-issues.log").write_text("".join(f"{x}\n" for x in problems))
    (args.out / "sources.json").write_text(report + "\n")
    print(report)
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
