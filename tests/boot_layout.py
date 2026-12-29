#!/usr/bin/env python3
"""Relink the same Blood programs to different x86 boot image layouts."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from assembly import generate, render
from bootdata import BOOT, HEADER, MISC, PIGGY, assembly_template, compressed_input, resolve_assembly
from translate import BIN, BUILD, SCRATCH, check_stock, digest, run

SRC = BUILD / "linux"
ARCH = BUILD / "arch"
HEADER_SOURCE = SRC / "arch/x86/boot/header.S"
COMPRESSED = SRC / "arch/x86/boot/compressed"
MAP = BUILD / "headers/usr/lib/modules/7.3.11-arch1-2/build/System.map"
FLAGS = """
    -m64 -O2 -std=gnu11 -fms-extensions -Wno-microsoft-anon-tag
    -fno-strict-aliasing -fPIE -fno-jump-tables -Wundef -DDISABLE_BRANCH_PROFILING
    -mcmodel=small -mno-red-zone -mno-mmx -mno-sse -ffreestanding -fshort-wchar
    -fno-stack-protector -Wno-address-of-packed-member -Wno-pointer-sign
    -fno-asynchronous-unwind-tables -D__DISABLE_EXPORTS -Wa,-mrelax-relocations=no
""".split()


def write_layout(work, delta):
    boot = work / BOOT
    (boot / "compressed").mkdir(parents=True, exist_ok=True)
    symbols = re.findall(r"^(\w+) . (_text|__start_rodata|_sinittext|__inittext_end|__bss_start|_end)$",
                         MAP.read_text(), re.M)
    if len(symbols) != 6:
        raise ValueError("expected six kernel boundaries")
    (boot / "voffset.h").write_text("".join(
        f"#define VO_{name} _AC(0x{int(address, 16) + n * delta:016x},UL)\n"
        for n, (address, name) in enumerate(symbols)))
    zo = dict(startup_32=0, efi64_stub_entry=0x400, efi32_stub_entry=0x200,
              efi_pe_entry=0x450, efi32_pe_entry=0x570, input_data=0x3100,
              kernel_info=0x2800, _end=0x1180000 + delta, _ehead=0x1600, _text=0x3100,
              _data=0x1110000, _edata=0x1120000, _sbat=0x1030000, _esbat=0x1030040,
              z_input_len=0x10C25FC + delta, z_output_len=(0x5780641 if delta else 0x3780641))
    (boot / "zoffset.h").write_text("".join(f"#define ZO_{k} 0x{v:016x}\n" for k, v in zo.items()))


def offset_includes():
    rec = json.loads((BUILD / "arch-units/arch/x86/kernel/head_64.o.json").read_text())
    args = rec["args"]
    return args[1:args.index("-D__KERNEL__") + 1]


def generate_assembly(work, obj, original, saved):
    template = assembly_template(obj, original, HEADER_SOURCE)
    if obj not in saved:
        folder = work / obj.stem
        folder.mkdir()
        src = folder / "input.blood"
        src.write_text(generate(template, "")[0])
        render(src, folder / "result.s", folder)
        saved[obj] = (template, (folder / "result.s").read_text())
    if template != saved[obj][0]:
        raise ValueError(f"source still depends on link addresses in {obj}")
    emitted = work / "actual.s"
    emitted.write_text(saved[obj][1])
    resolve_assembly(obj, emitted, work)
    (work / "reference.s").write_text(original)
    for side in ["reference", "actual"]:
        run("clang-21", "-c", "-m32" if obj == HEADER else "-m64", "-x", "assembler",
            side + ".s", "-o", side + ".o", cwd=work)
    if (work / "reference.o").read_bytes() != (work / "actual.o").read_bytes():
        raise ValueError(f"{obj} does not match the independently assembled reference")
    print("PASS", obj, digest(work / "actual.o"), flush=True)


def decompress(work, saved):
    run("clang-21", "-I" + str(work / BOOT / "compressed"), *offset_includes(),
        "-include", SRC / "include/linux/compiler_types.h", *FLAGS, "-include", SRC / "include/linux/hidden.h",
        '-DKBUILD_MODNAME="misc"', '-DKBUILD_MODFILE="misc"', "-D__KBUILD_MODNAME=misc",
        "-c", "-emit-llvm", COMPRESSED / "misc.c", "-o", work / "misc.bc", cwd=ARCH)
    run(BIN / "lift", "misc.bc", "original.blood", "misc.abi", str(MISC), "reference.ll", cwd=work)
    symbolic = compressed_input((work / "original.blood").read_text(), work, True)[0]
    if MISC not in saved:
        saved[MISC] = symbolic
        package = work / "misc"
        package.mkdir()
        (package / "input.blood").write_text(symbolic)
        check_stock(package)
    if saved[MISC] != symbolic:
        raise ValueError("the decompressor retained a stale address")
    concrete = compressed_input(saved[MISC], work, False)[0]
    (work / "relinked.blood").write_text(concrete)
    run(BIN / "lower", "relinked.blood", "misc.abi", "actual.ll", cwd=work)
    run(BIN / "verify", "reference.ll", "actual.ll", cwd=work)
    print("PASS", MISC, digest(work / "reference.ll"), flush=True)


def test(work):
    run("cc", "-I" + str(SRC / "tools/include"), COMPRESSED / "mkpiggy.c", "-o", work / "mkpiggy")
    saved = {}
    for delta in (0, 4096):
        print(f"Perturbation of kernel boundaries by {delta} bytes per boundary", flush=True)
        write_layout(work, delta)
        header = run("clang-21", *offset_includes(), "-x", "assembler-with-cpp", "-m32",
                     "-D__ASSEMBLY__", "-D_SETUP", "-I" + str(work / BOOT), "-E", HEADER_SOURCE, cwd=ARCH)
        generate_assembly(work, HEADER, header, saved)
        payload = bytes(range(256)) * (1024 + delta // 16)
        image = subprocess.check_output(["zstd", "-q", "-c"], input=payload)
        (work / "payload.zst").write_bytes(image + len(payload).to_bytes(4, "little"))
        piggy = run(work / "mkpiggy", "payload.zst", cwd=work)
        generate_assembly(work, PIGGY, piggy, saved)
        decompress(work, saved)
    print("PASS identical Blood inputs worked at both layouts")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bk-boot-", dir=SCRATCH) as tmp:
        test(Path(tmp))
