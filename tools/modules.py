#!/usr/bin/env python3
"""Inspect module metadata across the release, reference, translated and packaged trees."""
import argparse
from collections import Counter, defaultdict
from compression import zstd
import io
import json
from pathlib import Path

from elftools.elf.elffile import ELFFile
from inventory import BUILD, ROOT, RELEASE
from inputs import VERSION

SIGNED = BUILD / "reference/usr/lib/modules" / RELEASE / "kernel"
TRAILER = b"~Module signature appended~\n"


def info(path, signed=False):
    if path.suffix == ".zst":
        contents = zstd.decompress(path.read_bytes())
        if signed and not contents.endswith(TRAILER):
            raise ValueError(f"missing module signature trailer in {path}")
        stream = io.BytesIO(contents)
    else:
        stream = path.open("rb")
    with stream:
        elf = ELFFile(stream)
        if elf["e_machine"] != "EM_X86_64" or elf["e_type"] != "ET_REL":
            raise ValueError(f"wrong module format {path}")
        metadata = elf.get_section_by_name(".modinfo").data()
        btf = elf.get_section_by_name(".BTF") is not None
    values = defaultdict(list)
    for item in metadata.split(b"\0"):
        if not item:
            continue
        name, sep, value = item.partition(b"=")
        if not sep:
            raise ValueError(f"invalid .modinfo entry in {path}")
        values[name.decode()].append(value.decode(errors="surrogateescape"))
    result = {key: sorted(entries) for key, entries in values.items()}
    if len(result.get("name", [])) != 1 or not result.get("vermagic", [""])[0].startswith(RELEASE + " "):
        raise ValueError(f"unexpected name or release in {path}")
    return result, btf


def compare(a, b, tally):
    changed = []
    for key in sorted(a.keys() | b.keys()):
        if a.get(key) != b.get(key):
            tally[key] += 1
            if key != "srcversion":
                changed.append(key)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="blood")
    parser.add_argument("--ref", default="arch")
    parser.add_argument("--out", type=Path, default=BUILD / "reports")
    parser.add_argument("--installed", type=Path, help="root containing compressed translated .ko.zst files")
    parser.add_argument("--signed-only", action="store_true")
    parser.add_argument("modules", nargs="*")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    names = args.modules or (ROOT / "evidence/arch.modules").read_text().splitlines()
    problems = []
    counts = Counter()
    signed_delta, delta = Counter(), Counter()
    with (out / "module-metadata.tsv").open("w") as stream:
        print("object\tname\taliases\tfirmware\tbtf\trelease_changes\ttranslation_changes", file=stream)
        for name in names:
            stock, btf = info(SIGNED / (name + ".zst"), signed=True)
            counts["release_modules"] += 1
            counts["release_btf"] += btf
            data = stock
            from_stock, from_ref = [], []
            if not args.signed_only:
                ref, ref_btf = info(BUILD / args.ref / name)
                data, btf = info(BUILD / args.tree / name)
                counts["translated_modules"] += 1
                counts["reference_btf"] += ref_btf
                counts["translated_btf"] += btf
                from_stock = compare(stock, ref, signed_delta)
                from_ref = compare(ref, data, delta)
                if from_ref or btf != ref_btf:
                    problems.append(f"{name}: metadata changed {from_ref}, BTF {ref_btf} to {btf}")
                if from_stock:
                    counts["release_metadata_differences_excluding_srcversion"] += 1
                version = VERSION.findall((BUILD / args.tree / Path(name).with_suffix(".mod.c")).read_bytes())
                if len(version) != 1 or data.get("srcversion") != [version[0].decode()]:
                    problems.append(f"{name}: module source version differs from modpost")
                else:
                    counts["current_source_versions"] += 1
                if args.installed:
                    packaged, package_btf = info(args.installed / (name + ".zst"), signed=True)
                    if packaged != data or package_btf != btf:
                        problems.append(f"{name}: metadata changed during packaging")
                    counts["package_modules"] += 1
            aliases = len(data.get("alias", []))
            firmware = len(data.get("firmware", []))
            counts["alias_records"] += aliases
            counts["firmware_records"] += firmware
            print(name, data["name"][0], aliases, firmware, int(btf), ",".join(from_stock), ",".join(from_ref),
                  sep="\t", file=stream)
    result = dict(counts=counts, release_to_reference=signed_delta, reference_to_blood=delta, errors=len(problems))
    report = json.dumps(result, sort_keys=True, indent=2)
    (out / "modules.json").write_text(report + "\n")
    (out / "module-issues.log").write_text("".join(issue + "\n" for issue in problems))
    print(report)
    if problems:
        print("\n".join(problems[:10]))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
