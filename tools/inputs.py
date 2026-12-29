#!/usr/bin/env python3
"""Resolve file and address inputs produced while linking the translated image."""
from pathlib import Path
from hashlib import sha256
import re
import bootdata

VDSO = re.compile(r"arch/x86/entry/vdso/vdso(?:32|64)/(vdso(?:x32|32|64))-image\.o$")
VERSION = re.compile(rb'^MODULE_INFO\(srcversion, "([0-9A-F]+)"\);$', re.M)
VDSO_SYMBOLS = (
    "__kernel_sigreturn", "__kernel_rt_sigreturn", "__kernel_vsyscall", "int80_landing_pad",
    "vdso32_sigreturn_landing_pad", "vdso32_rt_sigreturn_landing_pad",
    "__futex_list64_try_unlock_cs_start", "__futex_list64_try_unlock_cs_end",
    "__futex_list32_try_unlock_cs_start", "__futex_list32_try_unlock_cs_end",
)


def binding_key(obj):
    if obj.name.endswith(".mod.o"):
        return "modpost-1"
    if obj == bootdata.MISC:
        return "voffset-1"
    return "elf-image-2" if VDSO.fullmatch(str(obj)) else ""


def modpost(source, obj, tree, abstract):
    metadata = tree / obj.with_suffix(".c")
    content = metadata.read_bytes()
    values = VERSION.findall(content)
    if len(values) != 1:
        raise ValueError(f"expected a source version for {obj}")
    version = values[0].decode("ascii")
    key = sha256(VERSION.sub(b"", content)).hexdigest()
    value = f'"srcversion={version}\\x00"'
    marker = f'"modpost:srcversion:{key}"'
    before, after = (value, marker) if abstract else (marker, value)
    if source.count(before) != 1:
        raise ValueError(f"unexpected module metadata for {obj}")
    return source.replace(before, after), [str(metadata)]


def load_image(obj, tree):
    from elftools.elf.elffile import ELFFile

    name = VDSO.fullmatch(str(obj))[1]
    image = tree / obj.parent / (name + ".so")
    debug = image.with_suffix(".so.dbg")
    data = image.read_bytes()
    size = (len(data) + 4095) & ~4095
    with debug.open("rb") as stream:
        elf = ELFFile(stream)
        alt = elf.get_section_by_name(".altinstructions")
        ex = elf.get_section_by_name("__ex_table")
        table = elf.get_section_by_name(".symtab")
        symbols = {sym.name: sym["st_value"] for sym in table.iter_symbols()}
        fields = ['"raw_data"', size, alt["sh_offset"], alt["sh_size"]]
        fields += [ex["sh_offset"], ex["sh_size"], '"extable"'] if ex else [0, 0, 0]
        fields.extend(symbols.get(symbol, 0) for symbol in VDSO_SYMBOLS)
        types = ", ".join("str" if isinstance(value, str) else "u64" for value in fields)
        entries = {
            "raw_data": (f"file:{image.name}", f'str = "{data.rstrip(bytes(1)).hex().upper()}"'),
            name + "_image": (f"layout:{debug.name}", f'({types}) = ({", ".join(map(str, fields))})'),
        }
        if ex:
            entries["extable"] = (f"section:{debug.name}:__ex_table", f'str = "{ex.data().hex().upper()}"')
    return entries, [str(image), str(debug)]


def bind_vdso(source, obj, tree, abstract):
    entries, dependencies = load_image(obj, tree)
    for name, (location, value) in entries.items():
        constant = f"pub const init_{name}: "
        marker = f'str = "{location}"'
        if name == "raw_data":
            marker = f'(str, Fill) = ("{location}", Fill.zero)'
            value = f'(str, Fill) = ({value.removeprefix("str = ")}, Fill.zero)'
        before, after = (value, marker) if abstract else (marker, value)
        if source.count(constant + before + "\n") != 1:
            raise ValueError(f"unexpected vDSO input {name} in {obj}")
        source = source.replace(constant + before + "\n", constant + after + "\n")
    return source, dependencies


def template(obj, tree, source):
    if obj.name.endswith(".mod.o"):
        return modpost(source, obj, tree, True)[0]
    if obj == bootdata.MISC:
        return bootdata.compressed_input(source, tree, True)[0]
    if VDSO.fullmatch(str(obj)):
        return bind_vdso(source, obj, tree, True)[0]
    return source


def resolve(obj, tree, src, work):
    if obj.name.endswith(".mod.o"):
        text, deps = modpost(src.read_text(), obj, tree, False)
        concrete = work / "module.input"
        concrete.write_text(text)
        return concrete, deps
    if obj == bootdata.MISC:
        text, deps = bootdata.compressed_input(src.read_text(), tree, False)
        concrete = work / "decompress.input"
        concrete.write_text(text)
        return concrete, deps
    if VDSO.fullmatch(str(obj)):
        expanded, dependencies = bind_vdso(src.read_text(), obj, tree, False)
        payload = Path(dependencies[0]).read_bytes()
        length = len(payload.rstrip(bytes(1)))
        padded = (len(payload) + 4095) & ~4095
        abi = work / "unit.abi"
        old = abi.read_text()
        match = re.search(r"^@D\tinit_raw_data\th(\d+)\tfill$", old, re.M)
        if not match:
            raise ValueError(f"missing data layout for {obj}")
        initial = int(match[1])
        if length != initial:
            line = next(x for x in old.splitlines() if x.startswith("@G\t@raw_data = "))
            sizes = [int(x) for x in re.findall(r"\[(\d+) x i8\]", line)]
            if sizes != [initial, padded - initial] * 2:
                raise ValueError(f"vDSO page count changed for {obj}")
            parts = iter([length, padded - length] * 2)
            updated = re.sub(r"\[\d+ x i8\]", lambda _: f"[{next(parts)} x i8]", line)
            abi.write_text(old.replace(line, updated).replace(match[0], f"@D\tinit_raw_data\th{length}\tfill"))
        concrete = work / "image.input"
        concrete.write_text(expanded)
        return concrete, dependencies
    return src, []
