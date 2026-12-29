#!/usr/bin/env python3
"""Compare the bytes, relocation targets and global symbols a module loader reads."""
import argparse
from collections import Counter, defaultdict
from compression import zstd
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from struct import Struct

from elftools.elf.constants import SH_FLAGS
from elftools.elf.elffile import ELFFile
from inventory import BUILD, ROOT

SYMBOL = Struct("<IBBHQQ")
RELA = Struct("<QQq")
METADATA = {".note.gnu.build-id", ".modinfo"}


@dataclass(frozen=True)
class Section:
    layout: tuple
    data: bytes
    executable: bool


@dataclass
class Module:
    sections: dict
    references: dict
    globals: set
    btf: dict


def load(stream):
    elf = ELFFile(stream)
    if (elf.elfclass, elf.little_endian, elf["e_machine"], elf["e_type"]) != (64, True, "EM_X86_64", "ET_REL"):
        raise ValueError("expected a relocatable x86-64 module")
    table = list(elf.iter_sections())
    counts = Counter()
    keys = []
    for section in table:
        keys.append((section.name, counts[section.name]))
        counts[section.name] += 1

    def key(index):
        if index == 0xffff:
            raise ValueError("extended symbol section indexes are unsupported")
        return keys[index] if 0 < index < 0xff00 else index

    parts, refs, public, btf = {}, defaultdict(list), set(), {}
    for name, section in zip(keys, table, strict=True):
        flags = section["sh_flags"]
        if section.name in (".BTF", ".BTF.ext", ".BTF.base"):
            btf[name] = sha256(section.data()).digest()
        if flags & SH_FLAGS.SHF_ALLOC:
            layout = (section["sh_type"], flags, section["sh_size"], section["sh_addralign"],
                      section["sh_entsize"], key(section["sh_link"]) if flags & SH_FLAGS.SHF_LINK_ORDER else None)
            raw = b"" if section["sh_type"] == "SHT_NOBITS" else section.data()
            parts[name] = Section(layout, sha256(raw).digest(), bool(flags & SH_FLAGS.SHF_EXECINSTR))
    if not parts:
        raise ValueError("no allocated sections")
    symtab, = [i for i, part in enumerate(table) if part["sh_type"] == "SHT_SYMTAB"]
    if table[symtab]["sh_entsize"] != SYMBOL.size:
        raise ValueError("unexpected symbol size")
    strings = table[table[symtab]["sh_link"]].data()
    symbols = []
    for offset, info, other, index, value, size in SYMBOL.iter_unpack(table[symtab].data()):
        name = strings[offset:strings.index(b"\0", offset)]
        symbol = (name, info, other, key(index), value, size)
        symbols.append(symbol)
        if info >> 4:
            public.add(symbol)
    for section in table:
        if section["sh_type"] not in ("SHT_REL", "SHT_RELA"):
            continue
        target = keys[section["sh_info"]]
        if target not in parts:
            continue
        if section["sh_type"] != "SHT_RELA" or section["sh_entsize"] != RELA.size or section["sh_link"] != symtab:
            raise ValueError(f"unexpected relocations in {section.name}")
        for offset, info, addend in RELA.iter_unpack(section.data()):
            refs[target].append((offset, info & 0xffffffff, symbols[info >> 32], addend))
    return Module(parts, dict(refs), public, btf)


def read(path):
    if path.suffix == ".zst":
        return load(BytesIO(zstd.decompress(path.read_bytes())))
    with path.open("rb") as stream:
        return load(stream)


def differences(a, b):
    changed = defaultdict(list)
    for key in sorted(a.sections.keys() | b.sections.keys()):
        old, new = a.sections.get(key), b.sections.get(key)
        name = key[0] if not key[1] else f"{key[0]}[{key[1]}]"
        category = "code" if any(s and s.executable for s in (old, new)) else "data"
        if old != new:
            changed["metadata" if key[0] in METADATA and category == "data" else category].append(name)
        if a.references.get(key) != b.references.get(key):
            changed[category + "_relocations"].append(name)
    if a.globals != b.globals:
        changed["symbols"] = sorted({s[0].decode(errors="replace") for s in a.globals ^ b.globals})
    if a.btf != b.btf:
        changed["btf"] = ["different"]
    return dict(changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="blood")
    parser.add_argument("--ref", default="arch")
    parser.add_argument("--installed", type=Path, help="compare the installed modules with their unstripped build")
    parser.add_argument("--out", type=Path, default=BUILD / "reports")
    parser.add_argument("--expect", action="append", default=[], help="expected changes outside metadata and BTF")
    parser.add_argument("modules", nargs="*")
    args = parser.parse_args()
    modules = args.modules or (ROOT / "evidence/arch.modules").read_text().splitlines()
    if not modules or len(set(modules)) != len(modules):
        raise ValueError("missing or duplicate module input")
    tag = "installed-sections" if args.installed else "sections"
    args.out.mkdir(exist_ok=True, parents=True)
    changes, counts, differing = Counter(), Counter(), set()
    columns = ("code", "code_relocations", "data", "data_relocations", "symbols", "metadata", "btf")
    with (args.out / (tag + ".tsv")).open("w") as stream:
        print("module", *columns, sep="\t", file=stream)
        for i, name in enumerate(modules, 1):
            if args.installed:
                old = read(BUILD / args.tree / name)
                new = read(args.installed / (name + ".zst"))
            else:
                old = read(BUILD / args.ref / name)
                new = read(BUILD / args.tree / name)
            diff = differences(old, new)
            changes.update(diff.keys())
            counts["modules"] += 1
            counts["executable_bytes"] += sum(s.layout[2] for s in new.sections.values() if s.executable)
            counts["allocated_sections"] += len(new.sections)
            counts["relocations"] += sum(map(len, new.references.values()))
            if diff.keys() - {"metadata", "btf"} or (args.installed and diff):
                differing.add(name)
            print(name, *(",".join(diff.get(col, ())) for col in columns), sep="\t", file=stream)
            if i % 500 == 0:
                stream.flush()
                print(f"Compared {i}/{len(modules)} modules, {len(differing)} payload differences", flush=True)
    unexpected = differing ^ set(args.expect)
    summary = dict(counts=counts, changed_modules=changes, payload_differences=sorted(differing),
                   unexpected=sorted(unexpected))
    data = json.dumps(summary, indent=2, sort_keys=True)
    (args.out / (tag + ".json")).write_text(data + "\n")
    print(data[:2000])
    return int(bool(unexpected))


if __name__ == "__main__":
    raise SystemExit(main())
