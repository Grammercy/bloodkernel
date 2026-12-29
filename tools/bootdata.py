"""Bind x86 boot records to the image that Kbuild actually linked."""
from pathlib import Path
import re

BOOT = Path("arch/x86/boot")
HEADER = BOOT / "header.o"
MISC = BOOT / "compressed/misc.o"
PIGGY = BOOT / "compressed/piggy.o"
VO_PAIRS = {
    "kernel_text_size": ("VO___start_rodata", "VO__text"),
    "kernel_inittext_offset": ("VO__sinittext", "VO__text"),
    "kernel_inittext_size": ("VO___inittext_end", "VO__sinittext"),
    "kernel_total_size": ("VO__end", "VO__text"),
    "kernel_bss_offset": ("VO___bss_start", "VO__text"),
}


def offsets(file):
    matches = re.findall(r"^#define ((?:VO|ZO)_\w+)\s+(?:_AC\()?(0x[0-9A-Fa-f]+)", file.read_text(), re.M)
    if not matches:
        raise ValueError(f"no kernel offset definitions in {file}")
    return {name: int(value, 16) for name, value in matches}


def init_size(vo, zo):
    extra = (zo["ZO_z_output_len"] >> 8) + 131072
    extraction = extra + max(0, zo["ZO_z_output_len"] - zo["ZO_z_input_len"])
    shift = (max(extraction, zo["ZO__ehead"] - zo["ZO_startup_32"]) + 4095) & ~4095
    return max(zo["ZO__end"] - zo["ZO_startup_32"] + shift, vo["VO__end"] - vo["VO__text"])


def header_template(data, source):
    original = source.read_text().splitlines()
    output = []
    markers = 0
    index = None
    for line in data.splitlines():
        if match := re.fullmatch(r'# (\d+) "([^"]+)".*', line):
            index = int(match[1]) - 1 if match[2].endswith("/arch/x86/boot/header.S") else None
        elif index is not None:
            if 0 <= index < len(original):
                statement = original[index].partition("#")[0].strip()
                if line.strip() and re.search(r"\b(?:ZO_\w+|INIT_SIZE)\b", statement):
                    line = statement
                    markers += 1
            index += 1
        output.append(line)
    text = "\n".join(output) + "\n"
    if markers < 10 or "ZO_z_input_len" not in text or "INIT_SIZE" not in text:
        raise ValueError("incomplete image offset mapping")
    return text


def piggy_template(text):
    for name in ("input", "output"):
        marker = "BK_" + name.upper() + "_LENGTH"
        text, definitions = re.subn(rf"(?m)^z_{name}_len\s*=\s*\d+$", f"z_{name}_len = {marker}", text)
        text, copies = re.subn(rf"(?m)^({name}_len:\s*\.long\s+)\d+$", rf"\g<1>{marker}", text)
        if definitions != 1 or copies != 1:
            raise ValueError(f"missing compressed image {name} length")
    return text


def assembly_template(obj, text, source):
    if obj == HEADER:
        return header_template(text, source)
    if obj == PIGGY:
        return piggy_template(text)
    return text


def resolve_assembly(obj, path, tree, cwd="."):
    text = path.read_text()
    deps = [(tree / cwd / p).resolve() for p in re.findall(r'\.incbin\s+"([^"]+)"', text)]
    if obj == PIGGY:
        if len(deps) != 1:
            raise ValueError("expected one compressed payload")
        with deps[0].open("rb") as stream:
            stream.seek(-4, 2)
            output_length = int.from_bytes(stream.read(4), "little")
        lengths = {"BK_INPUT_LENGTH": deps[0].stat().st_size, "BK_OUTPUT_LENGTH": output_length}
        for name, value in lengths.items():
            if text.count(name) != 2:
                raise ValueError(f"missing boot length {name}")
            text = text.replace(name, str(value))
        path.write_text(text)
    if obj == HEADER:
        voff, zoff = tree / BOOT / "voffset.h", tree / BOOT / "zoffset.h"
        deps.extend([voff, zoff])
        vo, zo = offsets(voff), offsets(zoff)
        values = dict(zo, INIT_SIZE=init_size(vo, zo))
        text = re.sub(r"\b(?:ZO_\w+|INIT_SIZE)\b", lambda m: hex(values[m[0]]), text)
        path.write_text(text)
    return [str(x) for x in deps]


def compressed_input(source, tree, abstract):
    header = tree / BOOT / "voffset.h"
    vo = offsets(header)
    declarations = ""
    for name, (a, b) in VO_PAIRS.items():
        delta = vo[a] - vo[b]
        fn = f"link_{name}"
        declarations += f'    fn {fn}() -> u64 = "bk_{fn}"\n'
        call = f"Kernel.{fn}()"
        if name != "kernel_bss_offset":
            constant = f"pub const init_{name}: u64 = {delta}"
            binding = f"pub fn init_{name}() -> u64 needs {{ Kernel }} {{ {call} }}"
            before, after = (constant, binding) if abstract else (binding, constant)
            if source.count(before + "\n") != 1:
                raise ValueError(f"missing compressed image size {name}")
            source = source.replace(before + "\n", after + "\n")
        if name in ("kernel_bss_offset", "kernel_total_size"):
            width = 64 if name == "kernel_bss_offset" else 32
            literal = f"{delta}u{width}"
            inline = call if width == 64 else call + ".to_u32()"
            if abstract:
                source, count = re.subn(rf"\b{literal}\b", lambda _: inline, source)
            else:
                count = source.count(inline)
                source = source.replace(inline, literal)
            if count != 1:
                raise ValueError(f"expected one inline use of {name}, found {count}")
    if abstract:
        source = source.replace("extern service Kernel {\n", "extern service Kernel {\n" + declarations, 1)
    else:
        if declarations not in source:
            raise ValueError("missing link service definitions")
        source = source.replace(declarations, "", 1)
    return source, [str(header)]
