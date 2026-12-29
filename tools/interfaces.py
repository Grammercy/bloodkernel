#!/usr/bin/env python3
"""Compare export records, named BTF layouts and exported vmlinux prototypes."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from elftools.elf.elffile import ELFFile
from inventory import BUILD, RELEASE

SIGNED = BUILD / "headers/usr/lib/modules" / RELEASE / "build"
UNWRAP = {"TYPEDEF", "CONST", "VOLATILE", "RESTRICT", "TYPE_TAG"}
RECORDS = {"STRUCT", "UNION"}
KEY_TYPES = ("task_struct", "mm_struct", "vm_area_struct", "page", "file", "inode",
             "dentry", "super_block", "module", "block_device", "pt_regs", "sk_buff",
             "net_device", "sock", "bpf_attr", "cred", "sched_entity", "bio", "xarray")


def fingerprint(shape):
    return sha256(json.dumps(shape, separators=(",", ":")).encode()).hexdigest()


def shape(types, index, stack=()):
    if not index:
        return "void"
    if index in stack:
        return "recursive"
    stack = (*stack, index)
    entry = types[index]
    kind, name = entry["kind"], entry["name"]
    if kind in UNWRAP:
        return shape(types, entry["type_id"], stack)
    if kind == "PTR":
        return kind, shape(types, entry["type_id"], stack)
    if kind == "INT":
        return kind, entry["size"], entry["nr_bits"], entry["encoding"]
    if kind == "ARRAY":
        return kind, entry["nr_elems"], shape(types, entry["type_id"], stack)
    if kind == "FUNC_PROTO":
        return (kind, shape(types, entry["ret_type_id"], stack),
                tuple(shape(types, x["type_id"], stack) for x in entry["params"]))
    if kind in RECORDS and name == "(anon)":
        return layout(types, entry, stack)
    if kind in RECORDS or kind in ("FLOAT", "ENUM", "ENUM64"):
        return kind, name, entry["size"]
    if kind == "FWD":
        return kind, name, entry.get("fwd_kind")
    raise ValueError(f"unknown type shape {kind}")


def layout(types, record, stack):
    members = []
    for member in record["members"]:
        members.append((member["name"], member["bits_offset"], member.get("bitfield_size", 0),
                        shape(types, member["type_id"], stack)))
    return record["kind"], record["size"], members


@dataclass
class Interface:
    counts: dict
    exports: dict
    layouts: dict
    prototypes: dict
    sizes: dict


def inspect(directory):
    exports = {}
    for line in (directory / "Module.symvers").read_text().splitlines():
        crc, symbol, owner, kind, ns = line.split("\t")
        if symbol in exports:
            raise ValueError(f"duplicate export {symbol} in {directory}")
        exports[symbol] = (owner, kind, ns, crc)
    image = directory / "vmlinux"
    with image.open("rb") as stream:
        elf = ELFFile(stream)
        if elf["e_machine"] != "EM_X86_64" or elf.elfclass != 64:
            raise ValueError(f"unexpected kernel target in {image}")
        btf_hash = sha256(elf.get_section_by_name(".BTF").data()).hexdigest()
    raw = json.loads(subprocess.check_output(["bpftool", "-j", "btf", "dump", "file", image, "format", "raw"]))
    types = {item["id"]: item for item in raw["types"]}
    sizes, records, prototypes = defaultdict(set), defaultdict(set), defaultdict(set)
    for index, entry in types.items():
        kind, name = entry["kind"], entry["name"]
        if kind in RECORDS and name != "(anon)":
            key = kind + " " + name
            records[key].add(fingerprint(layout(types, entry, (index,))))
            if name in KEY_TYPES:
                sizes[key].add(entry["size"])
        if kind == "FUNC" and name in exports and exports[name][0] == "vmlinux":
            prototypes[name].add(fingerprint(shape(types, entry["type_id"])))
    if not prototypes or not records:
        raise ValueError(f"no BTF interface data for {image}")
    sizes = {k: sorted(v) for k, v in sizes.items()}
    counts = dict(exports=len(exports), vmlinux_exports=sum(v[0] == "vmlinux" for v in exports.values()),
                  btf_records=len(types), btf_hash=btf_hash, btf_kinds=Counter(t["kind"] for t in types.values()),
                  named_layouts=len(records), export_names_with_prototypes=len(prototypes),
                  ambiguous_prototypes=sum(len(entries) > 1 for entries in prototypes.values()), sizes=sizes)
    return Interface(counts, exports, records, prototypes, sizes)


def compare(reference, other, out, label):
    summary = {}
    for name in ("exports", "layouts", "prototypes", "sizes"):
        a, b = getattr(reference, name), getattr(other, name)
        missing = sorted(a.keys() - b.keys())
        added = sorted(b.keys() - a.keys())
        shared = a.keys() & b.keys()
        mismatched = sorted(key for key in shared if a[key] != b[key])
        summary[name] = dict(equal=len(shared) - len(mismatched), changed=len(mismatched),
                             missing=len(missing), added=len(added))
        with (out / f"{label}-{name}.tsv").open("w") as stream:
            print("key\treference\tother", file=stream)
            for key in missing + added + mismatched:
                def row(data):
                    value = data.get(key)
                    return json.dumps(sorted(value) if isinstance(value, set) else value)
                print(key, row(a), row(b), sep="\t", file=stream)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="blood")
    parser.add_argument("--ref", default="arch")
    parser.add_argument("--out", type=Path, default=BUILD / "reports")
    parser.add_argument("--signed-only", action="store_true")
    parser.add_argument("--native-only", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    release = inspect(SIGNED)
    summary = {"signed": release.counts}
    ok = True
    if not args.signed_only:
        ref = inspect(BUILD / args.ref)
        summary["reference"] = ref.counts
        summary["signed_to_reference"] = compare(release, ref, out, "signed-to-reference")
        if not args.native_only:
            port = inspect(BUILD / args.tree)
            summary["translated"] = port.counts
            check = compare(ref, port, out, "reference-to-blood")
            summary["reference_to_blood"] = check
            summary["signed_to_blood"] = compare(release, port, out, "signed-to-blood")
            ok = all(d["changed"] == d["added"] == d["missing"] == 0 for d in check.values())
    result = json.dumps(summary, sort_keys=True, indent=2)
    (out / "interfaces.json").write_text(result + "\n")
    print(result)
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
